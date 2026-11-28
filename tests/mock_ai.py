"""A tiny fake OpenAI-compatible AI service for tests (and manual testing).

    python tests/mock_ai.py 8799

/v1/models lists two models; /v1/chat/completions returns clip JSON with token usage.
The model "broken-model" returns 404 so fallback models can be tested.
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CLIPS = {"clips": [
    {"start": 60, "end": 92, "score": 91, "hook": "A DEER STARED AT ME", "title": "I got lost and a deer found me",
     "description": "Phone dead, no map, and then something moved in the trees.", "hashtags": ["#hiking", "#story", "#lost", "#outdoors", "#shorts"],
     "category": "story", "reason": "Strong setup and a funny payoff."},
    {"start": 20, "end": 50, "score": 84, "hook": "STOP WALKING", "title": "The #1 mistake when you're lost",
     "description": "Most rescues happen because people stayed put.", "hashtags": ["#survival", "#tips", "#hiking", "#safety", "#shorts"],
     "category": "story", "reason": "Useful, surprising advice."},
]}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.endswith("/models"):
            return self.send(200, {"data": [{"id": "mock-large"}, {"id": "mock-small"}]})
        self.send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.headers.get("Authorization") == "Bearer bad-key":
            return self.send(401, {"error": {"message": "Incorrect API key provided"}})
        if body.get("model") == "broken-model":
            return self.send(404, {"error": {"message": "The model `broken-model` does not exist"}})
        text = "OK" if "connection test" in json.dumps(body.get("messages")) else json.dumps(CLIPS)
        self.send(200, {"choices": [{"message": {"content": text}}],
                        "usage": {"prompt_tokens": 1234, "completion_tokens": 321}})


def serve(port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    return srv


if __name__ == "__main__":
    serve(int(sys.argv[1]) if len(sys.argv) > 1 else 8799).serve_forever()
