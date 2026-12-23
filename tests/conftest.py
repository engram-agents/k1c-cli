"""Fakes on 127.0.0.1 and a guard: no test may reach anything that is not this computer."""
import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from websockets.sync.server import serve

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

LOCAL = ("127.0.0.1", "::1", "localhost")


@pytest.fixture(autouse=True)
def only_this_computer(monkeypatch):
    """Refuse every connection and name lookup that leaves this computer."""
    reached = []

    def check(host):
        if host not in LOCAL:
            reached.append(host)
            raise OSError("a test tried to reach an address that is not this computer")

    real_connect, real_connect_ex, real_lookup = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def connect(self, address):
        if isinstance(address, tuple):
            check(address[0])
        return real_connect(self, address)

    def connect_ex(self, address):
        if isinstance(address, tuple):
            check(address[0])
        return real_connect_ex(self, address)

    def lookup(host, *a, **k):
        check(host.decode() if isinstance(host, bytes) else host)
        return real_lookup(host, *a, **k)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    yield reached
    assert reached == []


@pytest.fixture(autouse=True)
def own_environment(monkeypatch, tmp_path):
    """No test reads this computer's real config or writes to its real log."""
    for name in ("K1C_HOST", "K1C_CONFIG", "K1C_LOG", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "userdir"))
    monkeypatch.setenv("K1C_LOG", str(tmp_path / "actions.jsonl"))


class Clock:
    """A clock that only moves when the tool sleeps."""

    now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def strftime(self, form):
        return time.strftime(form, time.gmtime(self.now - 1000))


class FakePrinter:
    """One printer state, served over a websocket. Every set command is recorded."""

    def __init__(self):
        self.d = {"state": 0, "err": {"errcode": 0}, "nozzleTemp": "25.0", "targetNozzleTemp": 0, "bedTemp0": "24.0",
                  "targetBedTemp0": 0, "printFileName": "", "printProgress": 0, "layer": 0, "TotalLayer": 0,
                  "printLeftTime": 0, "materialDetector1": 0}
        self.files = [{"name": "part.gcode", "path": "/store/gcodes/part.gcode", "file_size": 10, "timeCost": 60}]
        self.sets, self.gets, self.oks = [], [], 0
        self.deaf = False          # set commands are ignored
        self.dead = False          # every new message gets the connection closed
        self.die_on_set = False    # contact is lost right after a set command arrives
        self.drop_reads = 0        # this many state reads after a set command are cut off
        self.stateless = False     # replies carry no state
        self.script = []           # one state update per state read
        self.late_files = []       # (lists still to answer without it, file)
        self.on_set = None
        self.on_get = None         # called with the number of each state read, after it is answered
        self.cut_reads = []        # one entry per state read to cut off: a partial reply to send first, or None
        self.after_start = None    # the file name shown after a start, if not the one asked for
        self.held = ()             # fields sent in a second message, after the rest of a state read

    def handle(self, ws):
        try:
            ws.send(json.dumps({"ModeCode": "heart_beat"}))
            for raw in ws:
                if raw == "ok":
                    self.oks += 1
                    continue
                if self.dead:
                    return
                self.answer(ws, json.loads(raw))
        except Exception as e:  # a client that hangs up early is normal
            if "ConnectionClosed" not in type(e).__name__:
                raise

    def answer(self, ws, m):
        p = m["params"]
        if m["method"] == "set":
            self.sets.append(p)
            if self.on_set:
                self.on_set()
            if self.die_on_set:
                self.dead = True
                ws.close()
            elif not self.deaf:
                if "opGcodeFile" in p:
                    self.d.update(state=1, printFileName=self.after_start or p["opGcodeFile"].split(":", 1)[1])
                if p.get("stop"):
                    self.d["state"] = 4
                if "pause" in p:
                    self.d["state"] = 5 if p["pause"] else 1
        elif "reqGcodeFile" in p:
            self.gets.append("files")
            files = list(self.files)
            for entry in list(self.late_files):
                if entry[0] > 0:
                    entry[0] -= 1
                else:
                    files.append(entry[1])
            ws.send(json.dumps({"retGcodeFileInfo2": files}))
        else:
            self.gets.append("state")
            if self.sets and self.drop_reads:
                self.drop_reads -= 1
                ws.close()
                return
            if self.cut_reads:
                partial = self.cut_reads.pop(0)
                if partial is not None:
                    ws.send(json.dumps(partial))
                ws.close()
                return
            if self.script:
                self.d.update(self.script.pop(0))
            d = {k: v for k, v in self.d.items() if not (self.stateless and k == "state")}
            ws.send(json.dumps({k: v for k, v in d.items() if k not in self.held}))
            if self.held:
                ws.send(json.dumps({k: v for k, v in d.items() if k in self.held}))
            if self.on_get:
                self.on_get(self.gets.count("state"))


class FakeUpload:
    """The printer's upload address. Stores what arrives and lists it on the fake printer."""

    def __init__(self, printer):
        self.requests, self.status, self.size_delta, self.listed, self.late = [], 200, 0, True, 0
        self.list_even_on_error = False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                fake.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                if (fake.status < 400 or fake.list_even_on_error) and fake.listed:
                    name, data = multipart(self.headers["Content-Type"], body)[1:]
                    entry = {"name": name, "path": "/store/gcodes/" + name, "file_size": len(data) + fake.size_delta}
                    if fake.late:
                        printer.late_files.append([fake.late, entry])
                    else:
                        printer.files.append(entry)
                self.send_response(fake.status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def multipart(content_type, body):
    """Split a one-part multipart body strictly. Returns (field, filename, data)."""
    kind, _, boundary = content_type.partition("; boundary=")
    assert kind == "multipart/form-data" and boundary
    start, end = f"--{boundary}\r\n".encode(), f"\r\n--{boundary}--\r\n".encode()
    assert body.startswith(start) and body.endswith(end)
    headers, _, data = body[len(start):-len(end)].partition(b"\r\n\r\n")
    disposition = headers.split(b"\r\n")[0].decode()
    assert disposition.startswith("Content-Disposition: form-data; ")
    fields = dict(x.split("=", 1) for x in disposition.split("; ")[1:])
    return fields["name"].strip('"'), fields["filename"].strip('"'), data


@pytest.fixture
def printer(monkeypatch, tmp_path):
    from k1c_cli import printer as module

    fake = FakePrinter()
    ws = serve(fake.handle, "127.0.0.1", 0)
    upload = FakeUpload(fake)
    threading.Thread(target=ws.serve_forever, daemon=True).start()
    threading.Thread(target=upload.server.serve_forever, args=(0.02,), daemon=True).start()
    fake.upload, fake.log = upload, tmp_path / "actions.jsonl"
    monkeypatch.setattr(module, "WS_PORT", ws.socket.getsockname()[1])
    monkeypatch.setattr(module, "HTTP_PORT", upload.server.server_address[1])
    for name, value in (("SEND_LINGER", 0.1), ("CONFIRM_POLL", 0.05), ("UPLOAD_POLL", 0.05), ("WATCH_INTERVAL", 0.02),
                        ("READ_SECONDS", 0.5), ("LIST_SECONDS", 0.5)):
        monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(module, "CONFIRM_SECONDS", {k: 0.6 for k in module.CONFIRM_SECONDS})
    monkeypatch.setenv("K1C_HOST", "127.0.0.1")
    yield fake

    def close():
        ws.shutdown()
        upload.server.shutdown()
        upload.server.server_close()

    threading.Thread(target=close, daemon=True).start()  # nothing waits for it, and waiting cost 0.1 s a test


@pytest.fixture
def clock(monkeypatch):
    """The tool's time moves only when it sleeps, so a slow computer changes nothing."""
    from k1c_cli import printer as module

    fake = Clock()
    monkeypatch.setattr(module, "time", fake)
    return fake


@pytest.fixture
def run(capsys):
    """Run the tool. Returns (exit code, stdout, stderr)."""
    from k1c_cli.cli import main

    def go(*args):
        try:
            code = main(list(args))
        except SystemExit as e:
            code = e.code
        out, err = capsys.readouterr()
        return code, out, err

    return go


GCODE = ("; printer_model = Test\nSTART_PRINT EXTRUDER_TEMP=220 BED_TEMP=55\n; total layers count = 10\n"
         "; estimated printing time (normal mode) = 1h 2m\nG1 X1\n")


@pytest.fixture
def gcode(tmp_path):
    def make(text=GCODE, name="new.gcode", folder=""):
        d = tmp_path / folder
        d.mkdir(exist_ok=True)
        f = d / name
        f.write_bytes(text if isinstance(text, bytes) else text.encode())
        return str(f)

    return make
