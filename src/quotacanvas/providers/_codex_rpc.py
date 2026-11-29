"""The stdio transport used by the Codex account probe."""

import json
import os
import selectors
import time

from ._base import READ_CHUNK, READ_LIMIT


class CodexRPCError(Exception):
    """A safe diagnostic that never includes the RPC payload."""


class CodexRPC:
    def __init__(self, stdin, stdout, selector):
        self._stdin = stdin
        os.set_blocking(stdin.fileno(), False)
        self._stdout = stdout
        self._selector = selector
        self._selector.register(stdout, selectors.EVENT_READ)
        self._buffer = bytearray()
        self._next_id = 1

    def notify(self, method):
        self._send({"method": method})

    def request(self, method, timeout, params=None):
        request_id = self._next_id
        self._next_id += 1
        deadline = time.monotonic() + timeout
        message = {"id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        self._send(message)
        while True:
            try:
                reply = json.loads(self._read_line(deadline))
            except (ValueError, RecursionError):
                raise CodexRPCError("Codex app-server sent invalid JSON") from None
            if not isinstance(reply, dict):
                raise CodexRPCError("Codex app-server sent an invalid message")
            if "method" in reply:
                if type(reply.get("id")) in (int, str):
                    self._send({"id": reply["id"], "error": {
                        "code": -32601, "message": "Method not found",
                    }})
                continue
            if type(reply.get("id")) is not int or reply["id"] != request_id:
                continue
            if "error" in reply:
                raise CodexRPCError(f"Codex app-server rejected {method}")
            result = reply.get("result")
            if not isinstance(result, dict):
                raise CodexRPCError(f"Codex app-server sent an invalid {method} result")
            return result

    def _send(self, message):
        payload = json.dumps(message).encode("utf-8") + b"\n"
        if self._stdin.write(payload) != len(payload):
            raise CodexRPCError("Codex app-server did not read its input")

    def _read_line(self, deadline):
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CodexRPCError("Codex app-server timed out")
            end = self._buffer.find(b"\n")
            if end >= 0:
                line = bytes(self._buffer[:end])
                del self._buffer[:end + 1]
                if line.strip():
                    return line
                continue
            if not self._selector.select(remaining):
                raise CodexRPCError("Codex app-server timed out")
            chunk = os.read(self._stdout.fileno(), READ_CHUNK)
            if not chunk:
                raise CodexRPCError("Codex app-server closed stdout")
            self._buffer.extend(chunk)
            if len(self._buffer) > READ_LIMIT:
                raise CodexRPCError("Codex app-server response exceeded the size limit")
