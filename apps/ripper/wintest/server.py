"""As much of ImmaScan as the window needs: takes the code ABCD2345, then the key. Prints paths."""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer

KEY = "test-key-that-must-never-be-logged"  # leak-scan: allow


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        status, answer = 200, {"want": [], "poll_s": 1, "gone": []}
        if self.path.endswith("/pair"):
            answer = {"key": KEY, "name": "Living room PC"}
            if body["code"] != "ABCD2345":
                status, answer = 403, {"type": "about:blank", "detail": "pairing_code_invalid"}
        elif self.headers["Authorization"] != f"Bearer {KEY}":
            status, answer = 401, {"type": "about:blank", "detail": "agent_unknown"}
        data = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        print(self.path, status, flush=True)

    def log_message(self, *_: object) -> None:
        pass


HTTPServer(("127.0.0.1", 8470), Handler).serve_forever()
