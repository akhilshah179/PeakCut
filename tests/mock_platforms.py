"""Fake YouTube / Instagram / TikTok endpoints for tests. Records what it receives in SERVER.log."""
import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {"uploads": {}, "yt_bytes": 0, "ig_bytes": 0, "tt_bytes": 0, "log": [], "fail_upload": False}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def send(self, code, obj=None, headers=None):
        b = json.dumps(obj if obj is not None else {}).encode()
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def auth_ok(self, form=None):
        a = self.headers.get("Authorization", "")
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        q.update(form or {})
        tok = a.split(" ", 1)[-1] if a else (q.get("access_token") or [""])[0]
        return tok and tok != "expired-token"

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        p, q = u.path, urllib.parse.parse_qs(u.query)
        STATE["log"].append(("GET", p))
        if not self.auth_ok():
            return self.send(401, {"error": {"message": "Invalid Credentials"}})
        if p == "/yt/channels":
            return self.send(200, {"items": [{"id": "UCtest", "snippet": {"title": "Test Channel", "thumbnails": {"default": {"url": "http://x/a.jpg"}}}}]})
        if p == "/yt/videos":
            ids = q["id"][0].split(",")
            return self.send(200, {"items": [{"id": i, "statistics": {"viewCount": "1500"}} for i in ids]})
        if p == "/tt/user/info/":
            return self.send(200, {"data": {"user": {"display_name": "TT User", "open_id": "tt-open"}}})
        if p == "/ig/access_token":
            return self.send(200, {"access_token": "ig-long", "expires_in": 5184000})
        if p == "/ig/v21.0/me":
            return self.send(200, {"user_id": "17841", "username": "testgram", "profile_picture_url": "http://x/p.jpg"})
        m = re.match(r"^/ig/v21.0/(\w+)$", p)
        if m:
            if "status_code" in q.get("fields", [""])[0]:
                return self.send(200, {"status_code": "FINISHED"})
            return self.send(200, {"permalink": f"https://www.instagram.com/reel/{m.group(1)}/"})
        self.send(404, {"error": {"message": "nope " + p}})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        p = u.path
        body = self._body()
        STATE["log"].append(("POST", p))
        form = urllib.parse.parse_qs(body.decode("utf-8", "replace")) if b"=" in body and not body.startswith(b"{") else {}
        if p == "/google/token":
            if form.get("grant_type") == ["refresh_token"]:
                return self.send(200, {"access_token": "yt-refreshed", "expires_in": 3600})
            return self.send(200, {"access_token": "yt-access", "refresh_token": "yt-refresh", "expires_in": 3600})
        if p == "/ig_token":
            return self.send(200, {"access_token": "ig-short", "user_id": 17841})
        if p == "/tt/oauth/token/":
            return self.send(200, {"access_token": "tt-access", "refresh_token": "tt-refresh", "expires_in": 86400, "open_id": "tt-open"})
        if not self.auth_ok(form):
            return self.send(401, {"error": {"message": "Invalid Credentials"}})
        if p == "/yt/upload":
            uid = str(len(STATE["uploads"]) + 1)
            STATE["uploads"][uid] = {"size": int(self.headers["X-Upload-Content-Length"]), "got": 0, "meta": json.loads(body)}
            return self.send(200, {}, {"Location": f"http://127.0.0.1:{self.server.server_port}/yt/session/{uid}"})
        if re.match(r"^/ig/v21.0/\w+/media$", p):
            return self.send(200, {"id": "container1", "uri": "x"})
        if p.startswith("/rupload/"):
            STATE["ig_bytes"] += len(body)
            return self.send(200, {"success": True})
        if re.match(r"^/ig/v21.0/\w+/media_publish$", p):
            return self.send(200, {"id": "media99"})
        if p == "/tt/post/publish/creator_info/query/":
            return self.send(200, {"data": {"privacy_level_options": ["SELF_ONLY"]}})
        if p == "/tt/post/publish/video/init/":
            return self.send(200, {"data": {"publish_id": "pub1", "upload_url": f"http://127.0.0.1:{self.server.server_port}/tt/upload/pub1"}})
        if p == "/tt/post/publish/status/fetch/":
            return self.send(200, {"data": {"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [7300000001]}})
        self.send(404, {"error": {"message": "nope " + p}})

    def do_PUT(self):
        p = urllib.parse.urlparse(self.path).path
        body = self._body()
        STATE["log"].append(("PUT", p))
        m = re.match(r"^/yt/session/(\w+)$", p)
        if m:
            if STATE["fail_upload"]:
                return self.send(403, {"error": {"message": "The request cannot be completed because you have exceeded your quota."}})
            up = STATE["uploads"][m.group(1)]
            up["got"] += len(body)
            STATE["yt_bytes"] += len(body)
            if up["got"] >= up["size"]:
                return self.send(201, {"id": f"ytvid{m.group(1)}"})
            return self.send(308, {}, {"Range": f"bytes=0-{up['got'] - 1}"})
        if p.startswith("/tt/upload/"):
            STATE["tt_bytes"] += len(body)
            return self.send(201, {})
        self.send(404, {})


def start():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def endpoints(port):
    b = f"http://127.0.0.1:{port}"
    return {"google_auth": b + "/google/auth", "google_token": b + "/google/token", "yt_api": b + "/yt",
            "yt_upload": b + "/yt/upload", "ig_auth": b + "/ig/auth", "ig_token": b + "/ig_token",
            "ig_graph": b + "/ig", "ig_rupload": b + "/rupload", "tt_auth": b + "/tt/auth", "tt_api": b + "/tt"}
