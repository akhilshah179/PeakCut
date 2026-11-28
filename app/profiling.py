"""Per-job stage timings. Spans can overlap (parallel downloads/renders), so the report shows both
each span and the wall-clock time of each stage group."""
import threading
import time
from contextlib import contextmanager

_lock = threading.Lock()
_spans = []          # (group, name, start, end)
T0 = time.time()


@contextmanager
def span(group, name=None):
    a = time.time()
    try:
        yield
    finally:
        with _lock:
            _spans.append((group, name or group, a, time.time()))


def spans():
    with _lock:
        return [{"group": g, "name": n, "start": round(a - T0, 2), "end": round(b - T0, 2),
                 "secs": round(b - a, 2)} for g, n, a, b in _spans]


def busy(group):
    """Seconds during which at least one span of `group` was running (parallel spans counted once)."""
    with _lock:
        iv = sorted((a, b) for g, _, a, b in _spans if g == group)
    total, cur = 0.0, None
    for a, b in iv:
        if cur and a <= cur[1]:
            cur[1] = max(cur[1], b)
        else:
            if cur:
                total += cur[1] - cur[0]
            cur = [a, b]
    if cur:
        total += cur[1] - cur[0]
    return round(total, 1)


def groups():
    with _lock:
        order = []
        for g, *_ in sorted(_spans, key=lambda x: x[2]):
            if g not in order:
                order.append(g)
    return {g: busy(g) for g in order}


def report(total):
    lines = [f"{'stage':<22}{'busy s':>8}"]
    for g, s in groups().items():
        lines.append(f"{g:<22}{s:>8.1f}")
    lines.append(f"{'TOTAL':<22}{total:>8.1f}")
    detail = [f"  {x['group']:<16} {x['name']:<26} {x['start']:>7.1f} -> {x['end']:>7.1f}  ({x['secs']:.1f}s)"
              for x in spans() if x["name"] != x["group"]]
    return "\n".join(lines + (["", "per-item spans:"] + detail if detail else []))
