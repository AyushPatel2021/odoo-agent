"""A minimal Chrome DevTools Protocol client on the standard library (no websocket package needed): connect to one
target, send commands, collect events. Enough for browse.py: navigate, evaluate, screenshot, console errors."""
import base64
import json
import os
import socket
import struct
import urllib.parse
import urllib.request


def targets(port):
    return json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=5).read())


class Tab:
    def __init__(self, ws_url, timeout=30):
        u = urllib.parse.urlparse(ws_url)
        self.sock = socket.create_connection((u.hostname, u.port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += self.sock.recv(1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise OSError("devtools refused the websocket: " + head.split(b"\r\n", 1)[0].decode(errors="ignore"))
        self.buf, self.n, self.events = b"", 0, []

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(1 << 20)
            if not chunk:
                raise OSError("devtools closed the connection")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _frame(self):
        data = b""
        while True:
            b1, b2 = self._read(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            data += self._read(n)
            if b1 & 0x80:                             # FIN: the message is complete
                return data.decode("utf-8", "ignore")

    def _send(self, text):
        payload, mask = text.encode(), os.urandom(4)
        n = len(payload)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536
                                else bytes([0x80 | 127]) + struct.pack(">Q", n))
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def call(self, method, **params):
        """Send one command and wait for its answer; events that arrive meanwhile are kept in self.events."""
        self.n += 1
        self._send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            msg = json.loads(self._frame())
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise OSError(f"{method}: {msg['error'].get('message')}")
                return msg.get("result", {})
            if "method" in msg:
                self.events.append(msg)

    def evaluate(self, expr, timeout_ms=15000):
        r = self.call("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True, timeout=timeout_ms)
        if r.get("exceptionDetails"):
            raise OSError("page script failed: " + json.dumps(r["exceptionDetails"].get("exception", {}).get("description") or r["exceptionDetails"])[:600])
        return r.get("result", {}).get("value")

    def errors(self):
        """Console errors and uncaught exceptions seen since the last call (and clears them)."""
        out = []
        for e in self.events:
            p = e.get("params", {})
            if e["method"] == "Runtime.exceptionThrown":
                d = p.get("exceptionDetails", {})
                out.append("JS error: " + ((d.get("exception") or {}).get("description") or d.get("text") or "")[:400])
            elif e["method"] == "Runtime.consoleAPICalled" and p.get("type") == "error":
                out.append("console.error: " + " ".join(str(a.get("value", a.get("description", ""))) for a in p.get("args", []))[:400])
            elif e["method"] == "Log.entryAdded" and p.get("entry", {}).get("level") == "error":
                out.append(f"browser: {p['entry'].get('text', '')[:300]} {p['entry'].get('url', '')}".strip())
        self.events = []
        return out

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
