"""A fake Responses model server and a turn runner for tests that drive the installed Codex (#1301). Codex is only ever
pointed at this server: its environment keeps no CODEX or OPENAI name of the host, and its CODEX_HOME is private."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
from collections.abc import Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


class Listener:
    """A TCP listener on 127.0.0.1 that counts the connections it accepts."""

    def __init__(self) -> None:
        self.hits = 0
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._socket.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                connection, _ = self._socket.accept()
            except OSError:
                return
            self.hits += 1
            connection.close()

    def close(self) -> None:
        self._socket.close()


class FakeModel:
    """Answers each request with the next planned output item, then with a final "done" message."""

    def __init__(self) -> None:
        self.plan: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _send(self, payload: bytes, content_type: str) -> None:
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self) -> None:
                self._send(b'{"models":[],"data":[]}', "application/json")

            def do_POST(self) -> None:
                model.requests.append(json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}"))
                self._send(model.reply().encode(), "text/event-stream")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def reply(self) -> str:
        number = len(self.requests)
        item = self.plan.pop(0) if self.plan else {"type": "message", "role": "assistant", "id": f"m{number}",
                                                   "content": [{"type": "output_text", "text": "done"}]}
        usage = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2, "input_tokens_details": None,
                 "output_tokens_details": None}
        events = [{"type": "response.created", "response": {"id": f"r{number}"}},
                  {"type": "response.output_item.done", "output_index": 0, "item": item},
                  {"type": "response.completed", "response": {"id": f"r{number}", "usage": usage}}]
        return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)

    @property
    def provider_args(self) -> list[str]:
        """Test-only `-c` values that send Codex here instead of to its provider."""
        url = f"http://127.0.0.1:{self._server.server_address[1]}/v1"
        return ["-c", "model_provider='fake'", "-c",
                f"model_providers.fake={{name='fake',base_url='{url}',wire_api='responses',"
                "request_max_retries=0,stream_max_retries=0}"]

    def call_tools(self, call_id: str, script: str) -> None:
        """Plan one call of Codex's `functions.exec` tool with this JavaScript."""
        self.plan.append({"type": "custom_tool_call", "id": call_id, "call_id": call_id, "name": "exec",
                          "namespace": "functions", "input": script})

    def tool_output(self, call_id: str) -> str:
        """The text Codex sent back for that call, or "" when it sent none."""
        for body in self.requests:
            for item in body.get("input", []):
                if item.get("call_id") == call_id and "output" in item:
                    output = item["output"]
                    return output if isinstance(output, str) else "\n".join(part.get("text", "") for part in output)
        return ""

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def codex_env(home: Path, temp: Path, base: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {name: value for name, value in (os.environ if base is None else base).items()
           if not name.upper().startswith(("CODEX", "OPENAI"))}
    env.update(CODEX_HOME=str(home), TEMP=str(temp), TMP=str(temp))
    return env


def run_turn(argv: Sequence[str], *, cwd: Path, env: Mapping[str, str], timeout_s: float = 60) -> str:
    """Run one Codex turn to the end and return its stdout. Uncontained, so that a late `notify` command still runs; a
    turn that does not end has its process tree killed."""
    process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)
    try:
        out, err = process.communicate(b"go", timeout=timeout_s)
    finally:
        if process.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
            process.communicate(timeout=10)
    assert process.returncode == 0, f"codex exited {process.returncode}: {err.decode('utf-8', 'replace')[-2000:]}"
    return out.decode("utf-8", "replace")
