"""Scripted stand-in for llama-server, to test the harness without a model.

Run:  uv run python tests/fake_server.py     then, in another terminal:  uv run review sample
"""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

SCRIPT = [
    ("load_skill", {"name": "code-review"}),
    ("load_skill", {"name": "python-review"}),
    ("finish", {"summary": "too early"}),
    ("read_file", {"path": "app.py"}),
    ("add_finding", {"path": "app.py", "line": 6, "severity": "medium",
                     "issue": "Mutable default argument", "fix": "Use None"}),
    ("finish", {"summary": "Scripted test run."}),
]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/tokenize":
            return self.reply({"tokens": [0] * (len(body["content"]) // 4)})
        turn = sum(m["role"] == "assistant" for m in body["messages"])
        name, args = SCRIPT[min(turn, len(SCRIPT) - 1)]
        self.reply({"id": "x", "object": "chat.completion", "created": 0, "model": "fake",
                    "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                        "role": "assistant", "content": None, "tool_calls": [{
                            "id": f"call_{turn}", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}}]}}]})

    def reply(self, data):
        payload = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    print("fake llama-server on http://127.0.0.1:8080")
    HTTPServer(("127.0.0.1", 8080), Handler).serve_forever()