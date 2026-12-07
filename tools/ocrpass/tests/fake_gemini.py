"""A local stand-in for the Gemini Batch API, built from the wire format recorded from the official SDK.

It checks the API key header and the request shape, walks a job through PENDING -> RUNNING -> SUCCEEDED, and answers each
request line deterministically (first dictionary-candidate hint, or null). Used only by tests, over 127.0.0.1."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

KEY = "test-key-NOT-REAL-123"


class Fake:
    def __init__(self, polls_before_done=2, final_state="SUCCEEDED", redirect_download=None, leak_key_in_error=False):
        self.polls_before_done, self.final_state = polls_before_done, final_state
        self.redirect_download, self.leak = redirect_download, leak_key_in_error
        self.requests, self.files, self.jobs, self.gets = [], {}, {}, 0
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _read(self):
                n = int(self.headers.get("content-length") or 0)
                return self.rfile.read(n) if n else b""

            def _send(self, code, obj=None, headers=None, raw=None):
                data = raw if raw is not None else json.dumps(obj if obj is not None else {}).encode()
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _auth(self, need):
                if need and self.headers.get("x-goog-api-key") != KEY:
                    self._send(403, {"error": {"message": f"bad key {self.headers.get('x-goog-api-key')}" if fake.leak else "bad key"}})
                    return False
                return True

            def do_POST(self):
                body = self._read()
                fake.requests.append(("POST", self.path, dict(self.headers), body))
                if self.path.startswith("/upload/v1beta/files"):
                    if not self._auth(True):
                        return
                    assert self.headers["x-goog-upload-protocol"] == "resumable" and self.headers["x-goog-upload-command"] == "start"
                    self._send(200, {}, {"x-goog-upload-url": f"http://127.0.0.1:{self.server.server_port}/upload/session/1", "x-goog-upload-status": "active"})
                elif self.path.startswith("/upload/session/1"):
                    assert self.headers["x-goog-upload-command"] == "upload, finalize" and self.headers["x-goog-upload-offset"] == "0"
                    fake.files["files/in1"] = body
                    self._send(200, {"file": {"name": "files/in1", "state": "ACTIVE"}}, {"x-goog-upload-status": "final"})
                elif re.fullmatch(r"/v1beta/models/[a-z0-9.\-]+:batchGenerateContent", self.path):
                    if not self._auth(True):
                        return
                    j = json.loads(body)["batch"]
                    assert set(j) == {"displayName", "inputConfig"} and j["inputConfig"]["fileName"] in fake.files
                    fake.jobs["batches/job1"] = dict(file=j["inputConfig"]["fileName"], model=self.path.split("/")[3].split(":")[0], display=j["displayName"])
                    self._send(200, {"name": "batches/job1", "metadata": {"state": "BATCH_STATE_PENDING", "model": "models/x", "displayName": j["displayName"]}})
                else:
                    self._send(404)

            def do_GET(self):
                fake.requests.append(("GET", self.path, dict(self.headers), b""))
                if self.path.startswith("/v1beta/batches/job1"):
                    if not self._auth(True):
                        return
                    fake.gets += 1
                    if fake.gets <= fake.polls_before_done:
                        st, out = ("BATCH_STATE_RUNNING" if fake.gets > 1 else "BATCH_STATE_PENDING"), None
                    else:
                        st, out = "BATCH_STATE_" + fake.final_state, ({"responsesFile": "files/out1"} if fake.final_state == "SUCCEEDED" else None)
                    md = {"state": st, "batchStats": {"requestCount": "1"}}
                    if out:
                        md["output"] = out
                    self._send(200, {"name": "batches/job1", "metadata": md, "done": st.endswith(("SUCCEEDED", "FAILED"))})
                elif self.path.startswith("/v1beta/files/out1:download"):
                    if not self._auth(True):
                        return
                    if fake.redirect_download:
                        self._send(302, headers={"Location": fake.redirect_download})
                    else:
                        self._send(200, raw=fake.results())
                else:
                    self._send(404)

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def results(self):
        """One response line per request line, in order, exactly like the Batch API output file."""
        out = []
        for line in self.files["files/in1"].decode().splitlines():
            req = json.loads(line)
            text = req["request"]["contents"][0]["parts"][0]["text"]
            answers = []
            for m in re.finditer(r"id=(\S+) text='([^']*)'(?: \(dictionary candidates: ([^)]*)\))?", text):
                cid, orig, cands = m.groups()
                answers.append({"id": cid, "replacement": cands.split(", ")[0] if cands else None, "category": "misread_letter",
                                "rationale": "fake", "confidence": 0.9})
            out.append(json.dumps({"key": req["key"], "response": {"candidates": [{"content": {"parts": [{"text": json.dumps(answers)}]}}]}}))
        return ("\n".join(out) + "\n").encode()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()
