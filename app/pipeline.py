"""Fast pipeline pieces used by the engine worker.

- Links: audio-only download first, then only the picked time ranges of the video.
- Transcript: YouTube subtitles -> Groq Whisper API -> local faster-whisper, cached by video ID / file hash.
- Rendering: hardware H.264 encoder detection (NVIDIA / Intel / AMD) with libx264 as the fallback.
"""
import hashlib
import json
import os
import random
import re
import shutil
import struct
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import clipper
from app.profiling import span

PAD = 2.0                  # seconds of padding around each downloaded clip range
MAX_HEIGHT = 720
GROQ_MODEL = "whisper-large-v3-turbo"
GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_CHUNK_SECONDS = 600


def clean_err(e):
    return re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "").strip()


def fmt_eta(sec):
    if sec is None or sec < 0:
        return ""
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}"


def fmt_speed(bps):
    if not bps:
        return ""
    return f"{bps / 1e6:.1f} MB/s" if bps >= 1e5 else f"{bps / 1e3:.0f} KB/s"


RANGE_WORKERS = 2          # clip ranges downloaded at once (gentle with YouTube)
PACE = (2.0, 5.0)          # random pause between our own requests to YouTube, seconds


def is_youtube_url(url):
    return bool(re.search(r"(^|[/.])(youtube\.com|youtu\.be)(/|$)", url or "", re.I))


def _ydl_opts(gentle=False, **extra):
    opts = {"noplaylist": True, "windowsfilenames": True, "quiet": True, "no_warnings": True,
            "noprogress": True, "concurrent_fragment_downloads": 3}
    if gentle:   # yt-dlp's own throttles: between extraction requests and (randomly) before each download
        opts.update(sleep_interval_requests=2, sleep_interval=2, max_sleep_interval=5)
    opts.update(extra)
    return opts


class BotCheck(clipper.Friendly):
    """YouTube's "confirm you're not a bot" block. Never retried automatically."""


class Pacer:
    """At least a random 2-5 s between requests, across threads."""

    def __init__(self, lo_hi=PACE, enabled=True):
        self.lo, self.hi = lo_hi
        self.enabled = enabled
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self):
        if not self.enabled:
            return
        with self.lock:
            now = time.time()
            if now < self.next_at:
                time.sleep(self.next_at - now)
            self.next_at = time.time() + random.uniform(self.lo, self.hi)


def _friendly_download_error(e):
    msg = clean_err(e)
    if "No space left" in msg:
        return clipper.Friendly(clipper.DISK_FULL_MSG)
    if "not a bot" in msg or "Sign in to confirm" in msg:
        return BotCheck("YouTube is temporarily blocking automated downloads from this connection "
                                "(\"confirm you're not a bot\"). Wait 10-30 minutes and try again, or download "
                                "the video yourself and upload the file.")
    return clipper.Friendly(f"Download failed: {msg[:300]}. If this keeps happening, update the "
                            "downloader with: python -m pip install -U yt-dlp")


# ---- link info + audio ----------------------------------------------------------------------


AUDIO_FORMAT = "bestaudio[ext=m4a]/bestaudio/best[height<=480]/best"


class Link:
    """One yt-dlp session for a link: reads its info (title, duration, subtitles) and downloads the
    audio. YouTube ties its media URLs to the session, so the audio must come from the same one."""

    def __init__(self, url, audio_dir):
        import yt_dlp
        if not re.match(r"^https?://", url, re.I):
            url = "https://" + url
        self.audio_dir = Path(audio_dir)
        self._index = None
        self._index_lock = threading.Lock()
        self._cb = None
        self._last = 0.0
        self.gentle = is_youtube_url(url)
        self.pacer = Pacer(enabled=self.gentle)
        # ONE session for metadata, captions, thumbnail, audio and the clip byte ranges
        self.ydl = yt_dlp.YoutubeDL(_ydl_opts(gentle=self.gentle, format=AUDIO_FORMAT,
                                              outtmpl=str(self.audio_dir / "audio.%(ext)s"),
                                              progress_hooks=[self._hook]))
        try:
            info = self.ydl.extract_info(url, download=False)
            if info.get("_type") == "playlist" and info.get("entries"):
                info = next(e for e in info["entries"] if e)
        except Exception as e:
            self.close()
            raise _friendly_download_error(e)
        self.info = info
        self.url = info.get("webpage_url") or url

    def _hook(self, d):
        if not self._cb or d.get("status") != "downloading" or time.time() - self._last < 0.4:
            return
        self._last = time.time()
        done = d.get("downloaded_bytes") or 0
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        parts = [f"audio {done / 1e6:.1f}" + (f" of {total / 1e6:.1f} MB" if total else " MB")]
        if d.get("speed"):
            parts.append(fmt_speed(d["speed"]))
        if d.get("eta") is not None:
            parts.append("ETA " + fmt_eta(d["eta"]))
        self._cb(done / total * 100 if total else None, " · ".join(parts))

    def download_audio(self, on_progress):
        """Audio only (m4a preferred) for transcription and loudness. on_progress(pct, detail)."""
        self.audio_dir.mkdir(parents=True, exist_ok=True)
        self._cb = on_progress
        try:
            res = self.ydl.process_ie_result(self.info, download=True)
            for d in res.get("requested_downloads") or []:
                if d.get("filepath") and Path(d["filepath"]).exists():
                    return Path(d["filepath"])
        except Exception as e:
            raise _friendly_download_error(e)
        finally:
            self._cb = None
        found = sorted(self.audio_dir.glob("audio.*"))
        if not found:
            raise clipper.Friendly("The audio download seemed to finish but the file is missing.")
        return found[0]

    def urlopen(self, url):
        self.pacer.wait()
        return self.ydl.urlopen(url)

    # ---- DASH byte ranges: fetch only the segments that cover a clip, at full speed ----
    # YouTube throttles ffmpeg's single-connection reads to about real time (a 35 s range took ~22 s);
    # plain byte-range requests through this session run at full speed (~0.2 s for the same range).

    def _dash_format(self):
        fmts = [f for f in self.info.get("formats") or []
                if f.get("protocol") == "https" and f.get("url") and f.get("container") == "mp4_dash"
                and (f.get("vcodec") or "none") != "none" and (f.get("acodec") or "none") == "none"
                and (f.get("height") or 0) <= MAX_HEIGHT]
        if not fmts:
            return None
        return max(fmts, key=lambda f: ((f.get("vcodec") or "").startswith("avc1"), f.get("height") or 0,
                                        f.get("tbr") or 0))

    def _get(self, fmt, a, b):
        from yt_dlp.networking import Request
        headers = dict(fmt.get("http_headers") or {}, Range=f"bytes={a}-{b}")
        self.pacer.wait()
        return self.ydl.urlopen(Request(fmt["url"], headers=headers)).read()

    def dash_index(self):
        """(format, init bytes, [(byte_start, byte_end, t0, t1)]) for the video stream, or None."""
        with self._index_lock:
            if self._index is not None:
                return self._index or None
            self._index = False
            fmt = self._dash_format()
            if not fmt:
                return None
            head = self._get(fmt, 0, 131071)
            pos = 0
            while pos + 8 <= len(head):
                size, typ = struct.unpack(">I4s", head[pos:pos + 8])
                if size < 8:
                    return None
                if typ == b"sidx":
                    if pos + size > len(head):
                        head += self._get(fmt, len(head), pos + size - 1)
                    d = head[pos + 8:pos + size]
                    ts = struct.unpack(">I", d[4:8])[0]
                    if d[0] == 0:
                        ept, first = struct.unpack(">II", d[8:16])
                        o = 16
                    else:
                        ept, first = struct.unpack(">QQ", d[8:24])
                        o = 24
                    count = struct.unpack(">H", d[o + 2:o + 4])[0]
                    o += 4
                    segs, off, t = [], pos + size + first, ept / ts
                    for _ in range(count):
                        ref, dur, _sap = struct.unpack(">III", d[o:o + 12])
                        o += 12
                        if ref >> 31:      # nested index - not used by YouTube; use the slow path
                            return None
                        size_ = ref & 0x7FFFFFFF
                        segs.append((off, off + size_ - 1, t, t + dur / ts))
                        off += size_
                        t += dur / ts
                    self._index = (fmt, head[:pos], segs)
                    return self._index
                pos += size
            return None

    def fetch_piece(self, a, b, out, audio):
        """Video segments covering [a, b] + the same seconds of the (cached) audio -> out.
        Returns (out, offset) where offset = where the piece starts in the original video."""
        idx = self.dash_index()
        if not idx:
            raise RuntimeError("no DASH index")
        fmt, init, segs = idx
        need = [x for x in segs if x[3] > a and x[2] < b]
        if not need:
            raise RuntimeError("range outside the index")
        t0, t1 = need[0][2], need[-1][3]
        body = self._get(fmt, need[0][0], need[-1][1])
        frag = out.with_name(out.stem + ".v.mp4")
        frag.write_bytes(init + body)
        try:
            # video copied as-is; audio cut from the full audio at the same time. Both inputs are
            # zero-based in the output, so the piece starts exactly at t0 of the original video.
            r = clipper.run_quiet(["ffmpeg", "-y", "-hide_banner", "-nostdin", "-loglevel", "error",
                                   "-i", str(frag), "-ss", f"{t0:.3f}", "-i", str(audio), "-t", f"{t1 - t0:.3f}",
                                   "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-movflags", "+faststart",
                                   str(out)])
            if r.returncode != 0 or not out.exists():
                raise RuntimeError(f"remux failed: {r.stderr.strip()[-200:]}")
        finally:
            frag.unlink(missing_ok=True)
        return out, t0, len(body)

    def close(self):
        try:
            self.ydl.close()
        except Exception:
            pass


def cache_key_for_info(info):
    return f"{(info.get('extractor_key') or info.get('extractor') or 'web').lower()}-{info.get('id')}"


def cached_audio(cache_dir, key):
    if not cache_dir:
        return None
    found = sorted((Path(cache_dir) / "audio").glob(f"{re.sub(r'[^A-Za-z0-9_.-]', '_', key)}.*"))
    return found[0] if found else None


def keep_audio(cache_dir, key, path):
    """Move a downloaded audio file into the cache (per video ID)."""
    if not cache_dir:
        return path
    d = Path(cache_dir) / "audio"
    d.mkdir(parents=True, exist_ok=True)
    dest = d / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', key)}{Path(path).suffix}"
    shutil.move(str(path), dest)
    return dest


def fetch_piece(link, url, i, a, b, dest_dir, audio):
    """One clip's part of the video: DASH byte ranges when possible, else yt-dlp + ffmpeg (slow, throttled).
    Returns (path, offset, bytes)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / f"piece_{i + 1:02d}_{int(a)}.mp4"
    if link is not None and audio is not None:
        for attempt in range(3):
            try:
                with span("download clips", f"clip {i + 1:02d} ({b - a:.0f}s)"):
                    return link.fetch_piece(a, b, out, audio)
            except Exception as e:
                if "403" in str(e) or "429" in str(e):   # blocked: don't hammer, and don't fall back
                    raise _friendly_download_error(e)
                if attempt == 2:
                    break
                time.sleep(0.5 + attempt)
    [(path, off)] = download_ranges(url, [(a, b)], dest_dir, lambda *_: None, workers=1, first_index=i)
    return path, off, path.stat().st_size


def download_ranges(url, ranges, dest_dir, on_progress, workers=RANGE_WORKERS, first_index=0):
    """Download only the [a, b] ranges of the video (max 720p, keyframes forced at the cuts), several at
    once. Returns [(path, offset)] in order. on_progress(pct, detail) gets the overall speed and ETA."""
    import yt_dlp
    from yt_dlp.utils import download_range_func
    dest_dir.mkdir(parents=True, exist_ok=True)
    n = len(ranges)
    results = [None] * n
    done = {"n": 0}
    stop = threading.Event()

    def one(i, a, b):
        for attempt in range(3):   # ffmpeg range reads from YouTube occasionally die mid-stream
            try:
                return one_try(i, a, b)
            except Exception as e:
                if attempt == 2 or "not a bot" in str(e) or "Sign in to confirm" in str(e):
                    raise
                for f in dest_dir.glob(f"piece_{i + 1:02d}_*"):
                    f.unlink(missing_ok=True)
                time.sleep(1 + attempt)

    def one_try(i, a, b):
        name = f"piece_{i + 1:02d}_{int(a)}"
        opts = _ydl_opts(
            gentle=is_youtube_url(url),
            format=(f"bv*[height<={MAX_HEIGHT}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={MAX_HEIGHT}]+ba/"
                    f"b[height<={MAX_HEIGHT}]/b"),
            merge_output_format="mp4", outtmpl=str(dest_dir / f"{name}.%(ext)s"),
            download_ranges=download_range_func(None, [(a, b)]), force_keyframes_at_cuts=True)
        with yt_dlp.YoutubeDL(opts) as ydl, span("download clips", f"clip {i + 1:02d} ({b - a:.0f}s)"):
            res = ydl.extract_info(url, download=True)
            if res.get("_type") == "playlist" and res.get("entries"):
                res = next(e for e in res["entries"] if e)
            path = None
            for d in res.get("requested_downloads") or []:
                if d.get("filepath") and Path(d["filepath"]).exists():
                    path = Path(d["filepath"])
        if not path:
            found = [p for p in dest_dir.glob(name + ".*") if not p.name.endswith((".part", ".ytdl"))]
            path = found[0] if found else None
        if not path:
            raise clipper.Friendly(f"Clip {i + 1}'s part of the video couldn't be downloaded.")
        return path

    def watcher():   # ffmpeg range downloads have no progress hook, so measure the growing files
        t0, prev_bytes, prev_t, speed = time.time(), 0, time.time(), 0.0
        while not stop.wait(0.7):
            size = 0
            for p in dest_dir.glob("piece_*"):
                try:
                    size += p.stat().st_size
                except OSError:
                    pass
            now = time.time()
            inst = max(0, size - prev_bytes) / max(0.01, now - prev_t)
            speed = inst if not speed else speed * 0.6 + inst * 0.4
            prev_bytes, prev_t = size, now
            k = done["n"]
            eta = (now - t0) / k * (n - k) if k else None
            parts = [f"{k}/{n} clips", f"{size / 1e6:.1f} MB"]
            if speed:
                parts.append(fmt_speed(speed))
            if eta is not None:
                parts.append("ETA " + fmt_eta(eta))
            on_progress(k / n * 100, " · ".join(parts))

    w = threading.Thread(target=watcher, daemon=True)
    w.start()
    try:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, n))) as ex:
            futs = {ex.submit(one, first_index + i, a, b): i for i, (a, b) in enumerate(ranges)}
            for f in as_completed(futs):
                i = futs[f]
                try:
                    results[i] = (f.result(), ranges[i][0])
                except clipper.Friendly:
                    raise
                except Exception as e:
                    raise _friendly_download_error(e)
                done["n"] += 1
    finally:
        stop.set()
    return results


def save_thumbnail(info, out, width=480, link=None):
    url = info.get("thumbnail")
    if not url:
        return None
    src = url
    if link is not None:   # fetch through the link's session (paced), then convert locally
        try:
            raw = out.with_suffix(".src")
            raw.write_bytes(link.urlopen(url).read())
            src = str(raw)
        except Exception:
            return None
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", src, "-frames:v", "1",
                    "-vf", f"scale={width}:-2", "-q:v", "4", str(out)], capture_output=True, timeout=30)
    if src != url:
        Path(src).unlink(missing_ok=True)
    return out.name if out.exists() else None


def media_duration(path):
    r = clipper.run_quiet(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                           "-of", "default=nw=1:nk=1", str(path)])
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


# ---- transcript cache -----------------------------------------------------------------------


def file_hash(path):
    """Fast content hash: size + first and last 4 MB (hashing a multi-GB file fully is slow)."""
    p = Path(path)
    size = p.stat().st_size
    h = hashlib.sha1(str(size).encode())
    with open(p, "rb") as f:
        h.update(f.read(4 << 20))
        if size > 8 << 20:
            f.seek(-(4 << 20), os.SEEK_END)
            h.update(f.read())
    return "file-" + h.hexdigest()[:20]


def cache_get(cache_dir, key):
    if not cache_dir or not key:
        return None
    f = Path(cache_dir) / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', key)}.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if data.get("words") is not None and data.get("loudness") is not None else None
    except (OSError, ValueError):
        return None


def cache_put(cache_dir, key, data):
    if not cache_dir or not key:
        return
    d = Path(cache_dir)
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', key)}.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, f)


def json_cache_get(cache_dir, key):
    if not cache_dir:
        return None
    try:
        return json.loads((Path(cache_dir) / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', key)}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def json_cache_put(cache_dir, key, data):
    cache_put(cache_dir, key, data)


# ---- 1. YouTube subtitles -------------------------------------------------------------------

NOISE = re.compile(r"^\[[^\]]*\]$|^\([^)]*\)$|^♪+$")


def _sub_language(info, want):
    if want:
        return want
    for k in (info.get("automatic_captions") or {}):
        if k.endswith("-orig"):
            return k[:-5]
    lang = (info.get("language") or "").strip()
    return lang or None


def pick_subtitles(info, want_lang):
    """Returns (kind, lang, fmt, url) or None. Manual subs first, then auto-captions, in the video's language."""
    lang = _sub_language(info, want_lang)
    manual = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat" and v}
    auto = {k: v for k, v in (info.get("automatic_captions") or {}).items() if v}

    def best(tracks):
        for ext in ("json3", "vtt"):
            for t in tracks:
                if t.get("ext") == ext and t.get("url"):
                    return ext, t["url"]
        return None

    def match(d, keys):
        for k in keys:
            if k in d and best(d[k]):
                return k, best(d[k])
        return None

    if lang:
        base = lang.split("-")[0]
        m = match(manual, [lang, base] + [k for k in manual if k.split("-")[0] == base])
        if m:
            return ("manual", m[0]) + m[1]
        m = match(auto, [f"{lang}-orig", f"{base}-orig", lang, base])
        if m:
            return ("auto", m[0]) + m[1]
        return None
    if len(manual) == 1:   # language unknown: only trust a single manual track
        k = next(iter(manual))
        b = best(manual[k])
        if b:
            return ("manual", k) + b
    return None


def _spread(text, a, b):
    toks = [t for t in text.split() if t]
    if not toks:
        return []
    total = sum(len(t) + 1 for t in toks)
    out, t = [], a
    for tok in toks:
        d = (b - a) * (len(tok) + 1) / total
        out.append({"start": round(t, 2), "end": round(t + d - 0.02, 2), "word": " " + tok})
        t += d
    return out


def parse_json3(data):
    words = []
    for ev in data.get("events") or []:
        segs = ev.get("segs")
        if not segs or "tStartMs" not in ev:
            continue
        t0 = ev["tStartMs"] / 1000
        dur = (ev.get("dDurationMs") or 2000) / 1000
        timed = len(segs) > 1 or any("tOffsetMs" in s for s in segs)
        if not timed:
            words += _spread(segs[0].get("utf8", "").replace("\n", " "), t0, t0 + dur)
            continue
        items = [(t0 + (s.get("tOffsetMs") or 0) / 1000, s.get("utf8", "").replace("\n", " ")) for s in segs]
        for j, (st, txt) in enumerate(items):
            en = items[j + 1][0] if j + 1 < len(items) else t0 + dur
            if len(txt.split()) > 1:
                words += _spread(txt, st, max(st + 0.1, en))
            elif txt.strip():
                words.append({"start": round(st, 2), "end": round(max(st + 0.1, en) - 0.02, 2), "word": " " + txt.strip()})
    return _finish_words(words)


def _vtt_time(s):
    parts = s.strip().replace(",", ".").split(":")
    t = 0.0
    for p in parts:
        t = t * 60 + float(p)
    return t


def parse_vtt(text):
    cues = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "")):
        lines = block.strip().split("\n")
        for i, line in enumerate(lines):
            m = re.match(r"([\d:.,]+)\s*-->\s*([\d:.,]+)", line)
            if m:
                cues.append((_vtt_time(m.group(1)), _vtt_time(m.group(2)), lines[i + 1:]))
                break
    words = []
    has_tags = any(re.search(r"<\d[\d:.]*>", l) for _, _, ls in cues for l in ls)
    last_text = None
    for a, b, ls in cues:
        if has_tags:   # YouTube auto VTT: only lines with inline word timings are new words
            for l in ls:
                if not re.search(r"<\d[\d:.]*>", l):
                    continue
                pieces = re.split(r"<(\d[\d:.]*)>", l)
                items = [(a, pieces[0])] + [(_vtt_time(pieces[k]), pieces[k + 1]) for k in range(1, len(pieces) - 1, 2)]
                for j, (st, raw) in enumerate(items):
                    txt = re.sub(r"<[^>]+>", "", raw).strip()
                    en = items[j + 1][0] if j + 1 < len(items) else b
                    if txt:
                        words += _spread(txt, st, max(st + 0.1, en))
        else:
            txt = re.sub(r"<[^>]+>", "", " ".join(ls)).strip()
            if txt and txt != last_text:
                words += _spread(txt, a, b)
            last_text = txt
    return _finish_words(words)


def _finish_words(words):
    out = []
    for w in sorted(words, key=lambda w: w["start"]):
        t = w["word"].strip()
        if not t or NOISE.match(t):
            continue
        if out and out[-1]["end"] > w["start"]:
            out[-1]["end"] = max(out[-1]["start"] + 0.05, w["start"] - 0.01)
        out.append(w)
    return out


def youtube_subtitles(link, want_lang):
    """Returns (words, lang, label) or None."""
    pick = pick_subtitles(link.info, want_lang)
    if not pick:
        return None
    kind, lang, ext, url = pick
    try:
        raw = link.urlopen(url).read().decode("utf-8", "replace")
        words = parse_json3(json.loads(raw)) if ext == "json3" else parse_vtt(raw)
    except Exception:
        return None
    if len(words) < 10:
        return None
    label = "YouTube subtitles" if kind == "manual" else "YouTube auto-captions"
    return words, lang.replace("-orig", "").split("-")[0], f"{label} ({lang})"


# ---- 2. Groq Whisper API --------------------------------------------------------------------

LANG_NAMES = {"english": "en", "hindi": "hi", "spanish": "es", "french": "fr", "german": "de",
              "portuguese": "pt", "italian": "it", "japanese": "ja", "korean": "ko", "chinese": "zh",
              "russian": "ru", "arabic": "ar", "turkish": "tr", "dutch": "nl", "indonesian": "id",
              "urdu": "ur", "bengali": "bn", "tamil": "ta", "telugu": "te", "marathi": "mr"}


class GroqError(Exception):
    pass


def groq_transcribe(audio, key, language, work, on_progress, workers=4):
    import requests
    chunk_dir = Path(work) / "groq_chunks"
    shutil.rmtree(chunk_dir, ignore_errors=True)
    chunk_dir.mkdir(parents=True)
    lst = chunk_dir / "list.csv"
    r = clipper.run_quiet(["ffmpeg", "-y", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(audio),
                           "-vn", "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "32k",
                           "-f", "segment", "-segment_time", str(GROQ_CHUNK_SECONDS), "-reset_timestamps", "1",
                           "-segment_list", str(lst), "-segment_list_type", "csv", str(chunk_dir / "c%03d.ogg")])
    if r.returncode != 0 or not lst.exists():
        raise GroqError(f"couldn't compress the audio ({r.stderr.strip()[-200:]})")
    chunks = []
    for line in lst.read_text(encoding="utf-8").splitlines():
        parts = line.split(",")
        if len(parts) >= 2:
            chunks.append((chunk_dir / parts[0], float(parts[1])))
    if not chunks:
        raise GroqError("no audio chunks were produced")
    done = {"n": 0}
    lock = threading.Lock()

    def send(path, offset):
        for attempt in range(4):
            with open(path, "rb") as f:
                data = [("model", GROQ_MODEL), ("response_format", "verbose_json"), ("temperature", "0"),
                        ("timestamp_granularities[]", "word"), ("timestamp_granularities[]", "segment")]
                if language:
                    data.append(("language", language))
                try:
                    resp = requests.post(GROQ_URL, headers={"Authorization": f"Bearer {key}"},
                                         files={"file": (path.name, f, "audio/ogg")}, data=data, timeout=300)
                except requests.RequestException as e:
                    if attempt == 3:
                        raise GroqError(f"couldn't reach Groq ({e.__class__.__name__})")
                    time.sleep(2 * (attempt + 1))
                    continue
            if resp.status_code == 200:
                j = resp.json()
                with lock:
                    done["n"] += 1
                    on_progress(done["n"] / len(chunks) * 100, f"Groq Whisper · {done['n']}/{len(chunks)} parts")
                ws = [{"start": round(w["start"] + offset, 2), "end": round(w["end"] + offset, 2),
                       "word": " " + str(w.get("word", "")).strip()}
                      for w in j.get("words") or [] if str(w.get("word", "")).strip()]
                return ws, j.get("language")
            if resp.status_code in (401, 403):
                raise GroqError("the Groq key was rejected - check it in Settings")
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                ra = resp.headers.get("retry-after", "")
                time.sleep(min(30, float(ra)) if ra.replace(".", "", 1).isdigit() else 3 * (attempt + 1))
                continue
            try:
                msg = resp.json().get("error", {}).get("message", resp.text)
            except ValueError:
                msg = resp.text
            raise GroqError(f"HTTP {resp.status_code}: {str(msg)[:200]}")
        raise GroqError("Groq kept failing")

    on_progress(0, f"Groq Whisper · 0/{len(chunks)} parts")
    words, lang = [], None
    try:
        with ThreadPoolExecutor(max_workers=min(workers, len(chunks))) as ex:
            for ws, lg in ex.map(lambda c: send(*c), chunks):
                words += ws
                lang = lang or lg
    finally:
        shutil.rmtree(chunk_dir, ignore_errors=True)
    lang = (lang or language or "").lower()
    return _finish_words(words), LANG_NAMES.get(lang, lang[:2] if len(lang) > 3 else lang)


# ---- hardware encoder -----------------------------------------------------------------------

ENCODERS = {
    "h264_nvenc": ["-c:v", "h264_nvenc", "-preset", "p4", "-tune", "hq", "-rc", "vbr", "-cq", "23", "-b:v", "0",
                   "-pix_fmt", "yuv420p"],
    "h264_qsv": ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "23", "-pix_fmt", "nv12"],
    "h264_amf": ["-c:v", "h264_amf", "-quality", "speed", "-rc", "cqp", "-qp_i", "22", "-qp_p", "24", "-pix_fmt", "yuv420p"],
    "libx264": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p"],
}
ENCODER_LABELS = {"h264_nvenc": "NVIDIA NVENC", "h264_qsv": "Intel Quick Sync", "h264_amf": "AMD AMF",
                  "libx264": "CPU (libx264)"}


def _encoder_works(name):
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
           "color=c=black:s=1080x1920:r=30:d=0.2"] + ENCODERS[name] + ["-f", "null", "-"]
    try:
        return subprocess.run(cmd, capture_output=True, timeout=20).returncode == 0
    except Exception:
        return False


def pick_encoder(cache_dir=None):
    ff = shutil.which("ffmpeg") or "ffmpeg"
    try:
        sig = f"{ff}|{os.path.getsize(ff)}|{int(os.path.getmtime(ff))}"
    except OSError:
        sig = ff
    cf = Path(cache_dir) / "encoder.json" if cache_dir else None
    if cf:
        try:
            c = json.loads(cf.read_text(encoding="utf-8"))
            if c.get("sig") == sig and c.get("encoder") in ENCODERS:
                return c["encoder"]
        except (OSError, ValueError):
            pass
    listed = clipper.run_quiet(["ffmpeg", "-hide_banner", "-encoders"]).stdout
    enc = next((n for n in ("h264_nvenc", "h264_qsv", "h264_amf") if n in listed and _encoder_works(n)), "libx264")
    if cf:
        try:
            cf.parent.mkdir(parents=True, exist_ok=True)
            cf.write_text(json.dumps({"sig": sig, "encoder": enc}), encoding="utf-8")
        except OSError:
            pass
    return enc


HWACCEL = {"h264_nvenc": "cuda"}   # decode on the GPU too (render_clip falls back to CPU decoding)


def render_workers(encoder=None):
    """NVENC: 3 at once (measured: more doesn't help on a laptop GPU and stays well under the session
    limit). CPU/other encoders: 3 on 12+ cores, else 2."""
    if encoder == "h264_nvenc":
        return 3
    cores = os.cpu_count() or 4
    return 3 if cores >= 12 else 2
