"""AI providers: one call() for every service, with token usage, fallback models and clear errors."""
import time

import requests

PROVIDERS = {
    "gemini":     {"label": "Google Gemini", "model": "gemini-3.5-flash",
                   "key_url": "https://aistudio.google.com/apikey", "needs_key": True},
    "openai":     {"label": "OpenAI", "model": "gpt-4.1-mini",
                   "key_url": "https://platform.openai.com/api-keys", "needs_key": True,
                   "base": "https://api.openai.com/v1"},
    "anthropic":  {"label": "Claude (Anthropic)", "model": "claude-sonnet-5-5",
                   "key_url": "https://console.anthropic.com/settings/keys", "needs_key": True},
    "groq":       {"label": "Groq", "model": "llama-3.3-70b-versatile",
                   "key_url": "https://console.groq.com/keys", "needs_key": True,
                   "base": "https://api.groq.com/openai/v1"},
    "openrouter": {"label": "OpenRouter", "model": "google/gemini-2.5-flash",
                   "key_url": "https://openrouter.ai/keys", "needs_key": True,
                   "base": "https://openrouter.ai/api/v1"},
    "xai":        {"label": "Grok (xAI)", "model": "grok-3-mini",
                   "key_url": "https://console.x.ai", "needs_key": True,
                   "base": "https://api.x.ai/v1"},
    "ollama":     {"label": "Ollama (local)", "model": "llama3.1",
                   "key_url": "https://ollama.com/download", "needs_key": False,
                   "base": "http://127.0.0.1:11434/v1"},
    "custom":     {"label": "Custom (OpenAI-compatible)", "model": "",
                   "key_url": "", "needs_key": False},
}


class AIError(Exception):
    pass


def models_of(cfg):
    """'a, b' -> ['a', 'b']; empty -> provider default."""
    models = [m.strip() for m in (cfg.get("model") or "").split(",") if m.strip()]
    return models or [PROVIDERS.get(cfg["provider"], {}).get("model") or ""]


def _base(cfg):
    if cfg["provider"] == "custom":
        b = (cfg.get("base_url") or "").rstrip("/")
        if not b:
            raise AIError("Set the base URL for your custom AI service in Settings → AI.")
        return b
    return PROVIDERS[cfg["provider"]]["base"]


def _err_text(r):
    try:
        err = r.json()
        if isinstance(err, list) and err:
            err = err[0]
        msg = err.get("error", err) if isinstance(err, dict) else err
        msg = msg.get("message", msg) if isinstance(msg, dict) else msg
    except ValueError:
        msg = r.text
    return " ".join(str(msg).split())[:300]


def explain(status, msg, cfg, model):
    name = PROVIDERS.get(cfg["provider"], {}).get("label", cfg["provider"])
    low = msg.lower()
    if status in (401, 403) or "api key" in low or "api_key" in low or "unauthorized" in low:
        return f"Invalid AI key - {name} rejected it. ({msg})"
    if status == 429 and ("quota" in low or "exhausted" in low or "billing" in low or "credit" in low):
        return f"Quota exceeded on {name} - your plan's limit is used up. ({msg})"
    if status == 429:
        return f"Rate limited by {name} - too many requests, try again in a minute. ({msg})"
    if status == 404 or "not found" in low or "does not exist" in low:
        return "This model was retired – click Find models."
    if status == 402:
        return f"{name} says payment is required - add credit to your account. ({msg})"
    return f"{name} returned HTTP {status}: {msg}"


def _post(url, headers, body, cfg, model, timeout):
    waits = [4, 12]
    last = ""
    for attempt in range(len(waits) + 1):
        try:
            r = requests.post(url, headers=headers, json=body, timeout=timeout)
        except requests.exceptions.ConnectionError:
            if cfg["provider"] == "ollama":
                raise AIError("Couldn't reach Ollama at http://127.0.0.1:11434 - is Ollama running?")
            last = "couldn't connect - check your internet connection"
        except requests.exceptions.Timeout:
            last = "the AI took too long to answer"
        else:
            if r.status_code == 200:
                try:
                    return r.json()
                except ValueError:
                    raise AIError("The AI service sent back something that isn't JSON.")
            msg = _err_text(r)
            retryable = r.status_code in (429, 500, 502, 503, 504, 529)
            if r.status_code == 429 and ("quota" in msg.lower() or "exhausted" in msg.lower()):
                retryable = False
            if not retryable:
                raise AIError(explain(r.status_code, msg, cfg, model))
            last = explain(r.status_code, msg, cfg, model)
        if attempt < len(waits):
            time.sleep(waits[attempt])
    raise AIError(last)


def _call_one(cfg, model, system, user, json_mode, max_tokens, timeout):
    p, key = cfg["provider"], (cfg.get("key") or "").strip()
    if PROVIDERS.get(p, {}).get("needs_key") and not key:
        raise AIError("No AI key is set. Add one in Settings → AI.")
    if p == "gemini":
        gen = {"temperature": 0.4, "maxOutputTokens": max_tokens}
        if json_mode:
            gen["responseMimeType"] = "application/json"
        data = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{model.removeprefix('models/')}:generateContent",
                     {"x-goog-api-key": key, "Content-Type": "application/json"},
                     {"systemInstruction": {"parts": [{"text": system}]},
                      "contents": [{"role": "user", "parts": [{"text": user}]}],
                      "generationConfig": gen}, cfg, model, timeout)
        u = data.get("usageMetadata") or {}
        usage = (u.get("promptTokenCount", 0),
                 u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0))
        cands = data.get("candidates") or []
        if not cands:
            raise AIError(f"Gemini returned no answer ({data.get('promptFeedback', 'no reason given')}).")
        parts = (cands[0].get("content") or {}).get("parts") or []
        return "".join(x.get("text", "") for x in parts if not x.get("thought")), usage
    if p == "anthropic":
        data = _post("https://api.anthropic.com/v1/messages",
                     {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                     {"model": model, "max_tokens": max_tokens, "system": system,
                      "messages": [{"role": "user", "content": user}]}, cfg, model, timeout)
        u = data.get("usage") or {}
        usage = (u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
                 + u.get("cache_creation_input_tokens", 0), u.get("output_tokens", 0))
        return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"), usage
    # OpenAI-compatible
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if p == "openrouter":
        headers["X-Title"] = "PeakCut"
    body = {"model": model, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    data = _post(_base(cfg) + "/chat/completions", headers, body, cfg, model, timeout)
    u = data.get("usage") or {}
    usage = (u.get("prompt_tokens", 0), u.get("completion_tokens", 0))
    try:
        return data["choices"][0]["message"]["content"] or "", usage
    except (KeyError, IndexError, TypeError):
        raise AIError(f"Unexpected reply from {p}: {str(data)[:200]}")


def call(cfg, system, user, kind="other", log=None, json_mode=True, max_tokens=8000, timeout=300):
    """Send one prompt, trying each fallback model in turn. `log(record)` is called for every attempt."""
    errors = []
    for model in models_of(cfg):
        t0 = time.time()
        try:
            text, (tin, tout) = _call_one(cfg, model, system, user, json_mode, max_tokens, timeout)
        except AIError as e:
            if log:
                log({"kind": kind, "provider": cfg["provider"], "model": model, "tokens_in": 0,
                     "tokens_out": 0, "duration_ms": int((time.time() - t0) * 1000), "ok": False,
                     "error": str(e)})
            errors.append(str(e))
            if str(e).startswith(("Invalid AI key", "No AI key", "Couldn't reach Ollama", "Set the base URL")):
                break   # another model won't help
            continue
        if log:
            log({"kind": kind, "provider": cfg["provider"], "model": model, "tokens_in": int(tin or 0),
                 "tokens_out": int(tout or 0), "duration_ms": int((time.time() - t0) * 1000), "ok": True,
                 "error": None})
        return text
    raise AIError(errors[0] if len(errors) == 1 else " | ".join(errors))


def list_models(cfg, timeout=20):
    p, key = cfg["provider"], (cfg.get("key") or "").strip()
    if PROVIDERS.get(p, {}).get("needs_key") and not key:
        raise AIError("Paste your API key first")
    try:
        if p == "gemini":
            r = requests.get("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                             headers={"x-goog-api-key": key}, timeout=timeout)
            if r.status_code != 200:
                raise AIError(explain(r.status_code, _err_text(r), cfg, ""))
            return sorted(m["name"].removeprefix("models/") for m in r.json().get("models", [])
                          if "generateContent" in m.get("supportedGenerationMethods", []))
        if p == "anthropic":
            r = requests.get("https://api.anthropic.com/v1/models?limit=100",
                             headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=timeout)
            if r.status_code != 200:
                raise AIError(explain(r.status_code, _err_text(r), cfg, ""))
            return [m["id"] for m in r.json().get("data", [])]
        if p == "ollama":
            r = requests.get("http://127.0.0.1:11434/api/tags", timeout=timeout)
            return sorted(m["name"] for m in r.json().get("models", []))
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        r = requests.get(_base(cfg) + "/models", headers=headers, timeout=timeout)
        if r.status_code != 200:
            raise AIError(explain(r.status_code, _err_text(r), cfg, ""))
        return sorted(m["id"] for m in r.json().get("data", []))
    except requests.exceptions.ConnectionError:
        if p == "ollama":
            raise AIError("Couldn't reach Ollama at http://127.0.0.1:11434 - is Ollama running?")
        raise AIError("Couldn't connect - check your internet connection.")
    except requests.exceptions.Timeout:
        raise AIError("The AI service took too long to answer.")
    except requests.exceptions.RequestException as e:
        raise AIError(f"Network error: {e}")
    except Exception as e:
        if isinstance(e, AIError):
            raise
        raise AIError(str(e))


def test(cfg, log=None):
    text = call(cfg, "You are a connection test. Reply with the single word OK.", "Say OK.",
                kind="test", log=log, json_mode=False, max_tokens=1024, timeout=60)
    return text.strip()[:60] or "(empty reply)"
