"""Engine worker: runs the AIClipper pipeline in its own process.

    python -m app.engine   < spec.json

Reads one JSON job spec on stdin and writes events as JSON lines starting with "@@" on stdout.
Running in a separate process means a job can be cancelled by killing it, and Whisper's
memory is freed when it ends.
"""
import hashlib
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import clipper  # noqa: E402  (the original engine)
from app import ai, pipeline  # noqa: E402
from app import profiling  # noqa: E402
from app.profiling import span  # noqa: E402

REAL_OUT = sys.stdout
CAPTION_COLOURS = {"yellow": "&H00FFFF&", "green": "&H00FF00&", "orange": "&H0080FF&", "white": "&HFFFFFF&"}


_emit_lock = threading.Lock()


def emit(t, **kw):
    line = "@@" + json.dumps({"t": t, **kw}, ensure_ascii=False) + "\n"
    with _emit_lock:   # render threads emit progress too
        REAL_OUT.write(line)
        REAL_OUT.flush()


_stage_start = {}


def stage(name, pct=None, detail=""):
    """Progress event. Adds a live ETA for the stage (from its progress rate) unless one is given."""
    now = time.time()
    t0 = _stage_start.setdefault(name, now)
    if pct is not None and 2 <= pct < 100 and "ETA" not in (detail or "") and now - t0 > 1.5:
        eta = (now - t0) * (100 - pct) / pct
        detail = (detail + " · " if detail else "") + f"ETA {int(eta // 60)}:{int(eta % 60):02d}"
    emit("stage", stage=name, pct=pct, detail=detail)


class ProgressParser:
    """Turns clipper's console output (progress bars with \\r) into events."""

    def __init__(self):
        self.buf = ""
        self.detail = ""     # shown next to the transcription progress (e.g. the method used)

    def write(self, s):
        self.buf += s
        parts = re.split(r"[\r\n]", self.buf)
        self.buf = parts.pop()
        for p in parts:
            self.line(p)
        return len(s)

    def flush(self):
        pass

    def line(self, text):
        text = text.strip()
        if not text:
            return
        m = re.search(r"Transcribing:\s+([\d.]+)%", text)
        if m:
            return stage("Transcribing", float(m.group(1)), self.detail)
        m = re.search(r"\[(\d+)/(\d+)\] rendering\.\.\.\s+([\d.]+)%", text)
        if m:
            i, n, p = int(m.group(1)), int(m.group(2)), float(m.group(3))
            return stage("Rendering", ((i - 1) + p / 100) / n * 100, f"{i}/{n}")
        if text.startswith("[!]"):
            return emit("note", text=text[3:].strip())
        if "Transcribing on" in text:
            self.detail += " on GPU" if "GPU" in text else " on CPU"
            return stage("Transcribing", 0, self.detail)


def thumbnail(video, out, at, width):
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0, at):.2f}",
                    "-i", str(video), "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4", str(out)],
                   capture_output=True)
    return out.name if out.exists() else None


def make_cfg(spec):
    o = spec.get("options") or {}
    a = spec.get("ai") or {}
    return {
        "provider": a.get("provider") or "gemini", "key": a.get("key") or "", "model": a.get("model") or "",
        "whisper_model": spec.get("whisper_model") or "base",
        "language": (o.get("language") or "").strip().lower(),
        "clips": int(o.get("clips", 6)), "min": int(o.get("min", 20)), "max": int(o.get("max", 60)),
        "layout": o.get("layout") or "blur", "captions": bool(o.get("captions", True)),
        "hook": bool(o.get("hook", True)), "font": o.get("font") or "Arial Black",
        "caption_style": o.get("caption_style") or "yellow",
    }


def install_patches(cfg, spec):
    """Route clipper's AI calls through app.ai (more providers, token logging, fallback models)
    and recolour the caption highlight."""
    aicfg = dict(spec.get("ai") or {})

    def call_ai(_cfg, system, user):
        try:
            return ai.call(aicfg, system, user, kind=spec.get("ai_kind", "pick_clips"),
                           log=lambda rec: emit("ai", record=rec))
        except ai.AIError as e:
            msg = str(e)
            if msg.startswith("Invalid AI key"):
                msg = "rejected: " + msg   # clipper stops retrying other chunks on "rejected"
            raise clipper.AIError(msg)

    clipper.call_ai = call_ai
    if aicfg.get("provider"):
        cfg["model"] = ai.models_of(aicfg)[0]

    colour = CAPTION_COLOURS.get(cfg["caption_style"], CAPTION_COLOURS["yellow"])
    orig_write_ass = clipper.write_ass

    def write_ass(path, *a, **kw):
        orig_write_ass(path, *a, **kw)
        if colour != CAPTION_COLOURS["yellow"]:
            path.write_text(path.read_text(encoding="utf-8").replace("\\c&H00FFFF&", "\\c" + colour),
                            encoding="utf-8")

    clipper.write_ass = write_ass


def edited_words(words, a, b, text):
    """Replace the caption words between a and b with user-edited text, keeping the timing."""
    inside = [w for w in words if w["start"] >= a - 0.05 and w["end"] <= b + 0.3]
    tokens = text.split()
    if not tokens:
        return [w for w in words if w not in inside]
    if len(inside) == len(tokens):
        new = [dict(w, word=" " + t) for w, t in zip(inside, tokens)]
    else:
        s0 = inside[0]["start"] if inside else a
        e0 = inside[-1]["end"] if inside else b
        step_ = (e0 - s0) / len(tokens)
        new = [{"start": round(s0 + i * step_, 2), "end": round(s0 + (i + 1) * step_ - 0.02, 2),
                "word": " " + t} for i, t in enumerate(tokens)]
    rest = [w for w in words if w not in inside]
    return sorted(rest + new, key=lambda w: w["start"])


def finish_clip(out, clip, folder, cfg, name, **extra):
    """One fast frame grab from the rendered clip (no separate render)."""
    with span("thumbnails", f"thumb {name[:20]}"):
        thumb = thumbnail(out, folder / (out.stem + ".jpg"), min(1.5, (clip["end"] - clip["start"]) / 3), 360)
    return dict(clip, file=name, thumb=thumb, layout=cfg["layout"], **extra)


def get_transcript(spec, cfg, work, audio_src, duration, subs, has_audio=True):
    """subs = YouTube captions already fetched (or None) -> Groq -> local faster-whisper.
    Returns (transcript, loudness, method)."""
    if not has_audio:
        raise clipper.Friendly("This video has no sound, so there's nothing to transcribe or measure.")
    wav = work / "audio.wav"
    need_whisper = subs is None
    stage("Transcribing", 0, "reading the audio")
    with span("transcript", "audio decode + loudness"):
        # loudness only needs 4 kHz; Whisper/Groq need 16 kHz
        clipper.extract_audio(audio_src, wav, rate=16000 if need_whisper else 4000)
        ratio = clipper.compute_loudness(wav)
    words = lang = method = None
    try:
        if subs:
            words, lang, method = subs
        if words is None and spec.get("groq_key"):
            try:
                with span("transcript", "groq whisper"):
                    words, lang = pipeline.groq_transcribe(
                        wav, spec["groq_key"], cfg["language"], work,
                        lambda pct, d: stage("Transcribing", pct, d))
                method = f"Groq Whisper ({pipeline.GROQ_MODEL})"
                if not words:
                    words, method = None, None
            except pipeline.GroqError as e:
                emit("note", text=f"Groq transcription failed ({e}); using the local model instead.")
                words = None
        if words is None:
            sys.stdout.detail = f"faster-whisper {cfg['whisper_model']}"
            stage("Transcribing", 0, sys.stdout.detail)
            with span("transcript", "local whisper"):
                t = clipper.transcribe(wav, None, cfg, duration, "")
            words, lang = t["words"], t.get("language")
            method = f"faster-whisper {cfg['whisper_model']} ({'GPU' if t.get('device') == 'cuda' else 'CPU'})"
    finally:
        wav.unlink(missing_ok=True)
    return {"language": lang, "duration": duration, "words": words, "method": method}, ratio, method


def picks_key(key, cfg, spec, words):
    a = spec.get("ai") or {}
    sig = json.dumps([cfg["clips"], cfg["min"], cfg["max"], cfg["language"], a.get("provider"), a.get("model"),
                      a.get("base_url"), len(words)])
    return f"{key}-picks-{hashlib.sha1(sig.encode()).hexdigest()[:12]}"


def pick_clips(spec, cfg, title, duration, lines, words, ratio, language, cache_dir, key):
    """AI picks (cached per video + clip settings), else loudness. Returns (clips, used_ai, note, cached)."""
    pk = picks_key(key, cfg, spec, words)
    hit = pipeline.json_cache_get(cache_dir, pk)
    if hit:
        return hit["clips"], True, "", True
    clips, used_ai, ai_note = [], False, ""
    aicfg = spec.get("ai") or {}
    if aicfg.get("provider") and (aicfg.get("key") or not ai.PROVIDERS.get(aicfg["provider"], {}).get("needs_key")):
        try:
            with span("AI"):
                picked = clipper.ai_pick_clips(cfg, title, duration, lines, language)
            clips = clipper.tidy_clips(picked, words, duration, cfg)
            used_ai = bool(clips)
            if not clips:
                ai_note = "The AI didn't return any usable clips, so clips were picked by loudness only."
        except clipper.AIError as e:
            err = str(e).removeprefix("rejected: ")
            emit("ai_failed", error=err)
            ai_note = f"The AI was unavailable, so clips were picked by loudness only. ({err})"
    else:
        ai_note = "No AI key is set, so clips were picked by loudness only."
    if used_ai:
        pipeline.json_cache_put(cache_dir, pk, {"clips": clips})
    if not clips:
        with span("AI", "loudness picks"):
            clips = clipper.tidy_clips(clipper.loudness_clips(ratio, duration, cfg), words, duration, cfg)
    return clips, used_ai, ai_note, False


def breakdown(total):
    """The job card's time breakdown (wall-clock busy time per stage; parallel work counted once)."""
    b = profiling.busy
    out = {"Read link": b("read link"), "Download audio": b("download audio"), "Transcript": b("transcript"),
           "AI": b("AI"), "Download clips": b("download clips"), "Render": b("render"),
           "Thumbnails": b("thumbnails")}
    out = {k: v for k, v in out.items() if v}
    out["Total"] = round(total, 1)
    return out


def run_make(spec):
    cfg = make_cfg(spec)
    install_patches(cfg, spec)
    folder = Path(spec["folder"])
    work = folder / spec.get("work_name", "_work")
    work.mkdir(parents=True, exist_ok=True)
    clipper.check_tools()
    cache_dir = spec.get("cache_dir")
    t_start = time.time()
    pool = ThreadPoolExecutor(max_workers=4)

    # ---- 1. source. Links: audio only, with the captions fetched at the same time ----
    source = spec["source"]
    title, channel = spec.get("title") or "", spec.get("channel") or ""
    is_url = bool(spec.get("is_url"))
    link = audio = src = info = subs = None
    if is_url:
        stage("Downloading", None, "reading the link")
        with span("read link"):
            link = pipeline.Link(source, work / "audio")
        yt = link.info
        if yt.get("is_live"):
            raise clipper.Friendly("This is a live stream that's still running. Add the channel as a creator "
                                   "and use auto-record to clip live streams.")
        title = title or yt.get("title") or "Video"
        channel = yt.get("channel") or yt.get("uploader") or channel
        duration = float(yt.get("duration") or 0)
        key = pipeline.cache_key_for_info(yt)
        thumb_f = pool.submit(pipeline.save_thumbnail, yt, folder / "thumb.jpg", 480, link)
        cached = pipeline.cache_get(cache_dir, key)
        audio = pipeline.cached_audio(cache_dir, key)
        caps_f = None
        if not cached:
            def captions():
                with span("transcript", "youtube captions"):
                    return pipeline.youtube_subtitles(link, cfg["language"])
            caps_f = pool.submit(captions)
        if audio is None:
            def get_audio():
                with span("download audio"):
                    a = link.download_audio(lambda pct, d: stage("Downloading", pct, d))
                return pipeline.keep_audio(cache_dir, key, a)
            audio = get_audio()
        else:
            stage("Downloading", 100, "audio already downloaded (cached)")
        subs = caps_f.result() if caps_f else None
        duration = duration or pipeline.media_duration(audio)
        thumb = thumb_f.result()
        source_path = None
    else:
        src = Path(source)
        if not src.exists():
            raise clipper.Friendly(f"File not found: {src}")
        title = title or src.stem
        info = clipper.probe(src)
        duration = info["duration"]
        thumb_f = pool.submit(thumbnail, src, folder / "thumb.jpg", duration * 0.1, 480)
        with span("read link", "hash file"):
            key = pipeline.file_hash(src)
        cached = pipeline.cache_get(cache_dir, key)
        thumb = thumb_f.result()
        source_path = str(src)
    if duration <= 0:
        raise clipper.Friendly("Couldn't work out how long this video is.")
    emit("meta", title=title, channel=channel, duration=duration, source_path=source_path, thumb=thumb)

    # ---- 2. transcript (cached by video ID / file hash) ----
    if cached:
        transcript, ratio = cached, cached["loudness"]
        method = (cached.get("method") or "saved transcript") + ", cached"
        stage("Transcribing", 100, method)
    else:
        transcript, ratio, method = get_transcript(spec, cfg, work, audio or src, duration, subs,
                                                   has_audio=info["has_audio"] if info else True)
        pipeline.cache_put(cache_dir, key, dict(transcript, loudness=ratio, key=key))
    (work / "transcript.json").write_text(json.dumps(
        {"source": key, "language": transcript.get("language"), "duration": duration,
         "words": transcript["words"], "method": method}, ensure_ascii=False), encoding="utf-8")
    emit("transcript", method=method, words=len(transcript["words"]))
    words = transcript["words"]
    lines = clipper.build_lines(words, ratio)

    # ---- 3. AI picks (one request up to 2 h; cached per video + settings) ----
    stage("AI picking", None)
    clips, used_ai, ai_note, picks_cached = pick_clips(spec, cfg, title, duration, lines, words, ratio,
                                                       transcript.get("language"), cache_dir, key)
    if not clips:
        raise clipper.Friendly("Couldn't find any clips in this video - it may be too short or silent.")
    emit("picked", count=len(clips), picked_by_ai=used_ai, ai_note=ai_note)
    if shutil.disk_usage(folder).free < 500 * 1024 * 1024:
        raise clipper.Friendly(clipper.DISK_FULL_MSG)
    n = len(clips)

    # ---- 4+5. download clip ranges 4 at once; each clip renders as soon as its own part is in ----
    encoder = pipeline.pick_encoder(cache_dir)
    enc_label = pipeline.ENCODER_LABELS[encoder]
    hwaccel = pipeline.HWACCEL.get(encoder)
    workers = min(n, pipeline.render_workers(encoder))
    prefix = spec.get("file_prefix", "")
    lock = threading.Lock()
    st = {"dl": 0, "dl_bytes": 0, "rendered": 0, "started": 0, "t0": time.time()}
    progress = [0.0] * n
    probes = {}

    def show():
        if st["started"] == 0 and is_url:
            el = time.time() - st["t0"]
            sp = st["dl_bytes"] / el if el > 0 else 0
            stage("Downloading clips", st["dl"] / n * 100,
                  f"{st['dl']}/{n} clips · {st['dl_bytes'] / 1e6:.1f} MB" + (f" · {pipeline.fmt_speed(sp)}" if sp else ""))
        else:
            extra = f" · {st['dl']}/{n} downloaded" if is_url and st["dl"] < n else ""
            stage("Rendering", sum(progress) / n,
                  f"{st['rendered']}/{n} done · {enc_label} · {workers} at once{extra}")

    def report(i, pct):
        with lock:
            progress[i] = pct
            show()

    def render(i, c, piece, offset):
        with lock:
            st["started"] += 1
        k = str(piece)
        if k not in probes:
            probes[k] = info if not is_url else clipper.probe(piece)
        name = f"{prefix}{i + 1:02d}_{clipper.slugify(c['title'])}.mp4"
        out = folder / name
        with span("render", f"render clip {i + 1:02d}"):
            clipper.render_clip(piece, probes[k], c, i + 1, n, out, work, words, cfg, offset=offset,
                                encoder_args=pipeline.ENCODERS[encoder], on_progress=lambda p: report(i, p),
                                hwaccel=hwaccel)
        extra = {"piece": str(piece), "offset": offset} if is_url else {}
        clip = finish_clip(out, c, folder, cfg, name, **extra)
        with lock:
            st["rendered"] += 1
            show()
        emit("clip", clip=clip)

    rpool = ThreadPoolExecutor(max_workers=workers)
    dlpool = ThreadPoolExecutor(max_workers=pipeline.RANGE_WORKERS)   # 2 clip ranges at a time
    renders = []
    try:
        if is_url:
            ranges = [(max(0.0, c["start"] - pipeline.PAD), min(duration, c["end"] + pipeline.PAD)) for c in clips]
            show()
            dl = {dlpool.submit(pipeline.fetch_piece, link, link.url, i, a, b, work / "pieces", audio): i
                  for i, (a, b) in enumerate(ranges)}
            for f in as_completed(dl):
                i = dl[f]
                piece, offset, nbytes = f.result()
                with lock:
                    st["dl"] += 1
                    st["dl_bytes"] += nbytes
                    show()
                renders.append(rpool.submit(render, i, clips[i], piece, offset))
        else:
            renders = [rpool.submit(render, i, c, src, 0.0) for i, c in enumerate(clips)]
        for f in renders:
            f.result()
    finally:
        dlpool.shutdown(wait=True, cancel_futures=True)
        rpool.shutdown(wait=True, cancel_futures=True)
        pool.shutdown(wait=False, cancel_futures=True)
        if link:
            link.close()

    total = time.time() - t_start
    emit("profile", spans=profiling.spans(), report=profiling.report(total))
    emit("timings", timings=breakdown(total), transcript_method=method, encoder=enc_label,
         render_workers=workers, picks_cached=picks_cached)
    emit("done", picked_by_ai=used_ai)


def run_rerender(spec):
    cfg = make_cfg(spec)
    install_patches(cfg, spec)
    folder = Path(spec["folder"])
    work = folder / spec.get("work_name", "_work")
    work.mkdir(parents=True, exist_ok=True)
    clip = spec["clip"]
    start, end = max(0.0, float(clip["start"])), float(clip["end"])
    piece = spec.get("piece") or {}
    cache_dir = spec.get("cache_dir")
    src, offset = None, 0.0
    if "offset" in piece:   # a downloaded range of a linked video
        p, off = Path(piece["source"]), float(piece["offset"])
        if p.exists() and off - 0.05 <= start and end <= off + pipeline.media_duration(p) + 0.05:
            src, offset = p, off
        elif spec.get("source_url"):
            stage("Downloading", None, "downloading the new time range")
            dur = float(spec.get("duration") or end + pipeline.PAD)
            end = min(end, dur)
            link = pipeline.Link(spec["source_url"], work / "audio")
            try:
                key = pipeline.cache_key_for_info(link.info)
                audio = pipeline.cached_audio(cache_dir, key)
                src, offset, _ = pipeline.fetch_piece(link, link.url, 99, max(0.0, start - pipeline.PAD),
                                                      min(dur, end + pipeline.PAD), work / "pieces", audio)
            finally:
                link.close()
            emit("piece", source=str(src), offset=offset)
        else:
            raise clipper.Friendly("The downloaded part of this video is missing, so it can't be re-rendered.")
        info = clipper.probe(src)
        if spec.get("duration"):
            end = min(end, float(spec["duration"]))
    else:
        src = Path(spec["source_path"])
        if not src.exists():
            raise clipper.Friendly("The source video for this clip has been deleted, so it can't be re-rendered.")
        info = clipper.probe(src)
        end = min(info["duration"], end)
    clip["start"], clip["end"] = start, end
    if clip["end"] - clip["start"] < 1:
        raise clipper.Friendly("The clip must be at least 1 second long.")
    words = []
    tf = work / "transcript.json"
    if tf.exists():
        words = json.loads(tf.read_text(encoding="utf-8")).get("words", [])
    if spec.get("caption_text") is not None:
        words = edited_words(words, clip["start"], clip["end"], spec["caption_text"])
    stage("Rendering", 0, "1/1")
    encoder = pipeline.pick_encoder(cache_dir)
    out = folder / spec["out_file"]
    clipper.render_clip(src, info, clip, 1, 1, out, work, words, cfg, offset=offset,
                        encoder_args=pipeline.ENCODERS[encoder], hwaccel=pipeline.HWACCEL.get(encoder),
                        on_progress=lambda p: stage("Rendering", p, f"1/1 · {pipeline.ENCODER_LABELS[encoder]}"))
    emit("clip", clip=finish_clip(out, clip, folder, cfg, spec["out_file"]))
    emit("done")


def main():
    spec = json.loads(sys.stdin.read())
    sys.stdout = ProgressParser()   # clipper's prints become progress events
    try:
        if spec.get("mode") == "rerender":
            run_rerender(spec)
        else:
            run_make(spec)
        return 0
    except pipeline.BotCheck as e:   # the app pauses YouTube work; never retried here
        emit("error", message=str(e), code="bot_check")
    except clipper.Friendly as e:
        emit("error", message=str(e))
    except Exception as e:  # unexpected: plain message + traceback for the log
        import traceback
        emit("error", message=f"Something went wrong: {e}", trace=traceback.format_exc()[-3000:])
    return 1


if __name__ == "__main__":
    sys.exit(main())
