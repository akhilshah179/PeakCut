"""Local secret store for the AI key and OAuth tokens.

On Windows the file is encrypted with DPAPI (CryptProtectData), so it can only be
decrypted by the same Windows user on the same PC. Elsewhere it falls back to a file
readable only by the current user.
"""
import json
import os
import sys
import threading

from . import config

_lock = threading.Lock()


def _path():
    return config.SECRETS_DIR / "secrets.bin"


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _crypt(data: bytes, protect: bool) -> bytes:
        buf = ctypes.create_string_buffer(data, len(data))
        blob_in = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = _Blob()
        fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
        if not fn(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)):
            raise OSError("Windows could not decrypt the secret store.")
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
else:
    def _crypt(data: bytes, protect: bool) -> bytes:
        return data


def _load():
    p = _path()
    if not p.exists():
        return {}
    try:
        return json.loads(_crypt(p.read_bytes(), False).decode("utf-8"))
    except Exception:
        return {}


def _save(data):
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_bytes(_crypt(json.dumps(data).encode("utf-8"), True))
    if sys.platform != "win32":
        os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def get(name, default=None):
    with _lock:
        return _load().get(name, default)


def put(name, value):
    with _lock:
        data = _load()
        if value is None:
            data.pop(name, None)
        else:
            data[name] = value
        _save(data)
