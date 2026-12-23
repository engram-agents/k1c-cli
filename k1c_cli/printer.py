"""Talk to the printer: read its state, list and upload files, start, pause, resume and stop.

Two rules hold everywhere here. A command is called done only after the printer's state was read back.
Once something has been sent, every failure is NotConfirmed, never Unreachable.
"""
import asyncio
import http.client
import json
import math
import os
import re
import time
import uuid

import websockets
from websockets.exceptions import WebSocketException  # websockets loads its parts only when asked for by name

from . import NotConfirmed, Refused, Unreachable, config, gcode

WS_PORT = 9999
HTTP_PORT = 80
READ_SECONDS = 8
LIST_SECONDS = 12
SEND_LINGER = 1.5
CONFIRM_SECONDS = {"start": 40, "pause": 60, "resume": 60, "stop": 60}
CONFIRM_POLL = 2
HTTP_TIMEOUT = 120
UPLOAD_POLLS = 5
UPLOAD_POLL = 2
WATCH_INTERVAL = 5

# 0,1,2,4,5 were read on a K1C or in captures from one on firmware 1.3.5.22; 7 and 9 only in those captures.
STATES = {0: "idle", 1: "printing", 2: "finished", 3: "failed", 4: "stopped", 5: "paused", 7: "cancelling", 9: "starting"}
ENDED = (2, 3, 4)
NEED = ("state", "err", "nozzleTemp", "bedTemp0", "printFileName")
CONTACT = (OSError, asyncio.TimeoutError, UnicodeError, http.client.HTTPException, WebSocketException)

# pause, resume, stop: (states that count as done, what is sent)
CONTROLS = {"pause": ((5,), {"pause": 1}), "resume": ((1,), {"pause": 0}), "stop": ((0, 4), {"stop": 1})}
# pause and resume are sent in one known state only. A stop is sent in every state except these,
# because a state this tool does not know must never stand in the way of stopping.
NEEDED = {"pause": 1, "resume": 5}
NOTHING_TO_STOP = (0, 2, 4)


def num(d, key, default=0.0):
    try:
        value = float(d.get(key))
    except (TypeError, ValueError, OverflowError):
        return default
    return value if math.isfinite(value) else default


def state(d):
    """The state code, or None when there is none or it is not a whole number."""
    value = None if isinstance(d.get("state"), bool) else num(d, "state", None)
    return int(value) if value is not None and value.is_integer() else None


def errcode(d):
    e = d.get("err")
    return e.get("errcode", 0) if isinstance(e, dict) else (e or 0)


def file_of(d):
    return os.path.basename(str(d.get("printFileName") or ""))


def line(d):
    s = state(d)
    text = "state unreadable" if s is None else STATES.get(s, f"state {s}")
    if s in (1, 5):
        text += (f" {file_of(d) or '?'}: {num(d, 'printProgress'):.0f}%, layer {num(d, 'layer'):.0f}"
                 f"/{num(d, 'TotalLayer'):.0f}, about {num(d, 'printLeftTime') / 60:.0f} min left")
    return text + (f" | nozzle {num(d, 'nozzleTemp'):.0f} (target {num(d, 'targetNozzleTemp'):.0f}) C,"
                   f" plate {num(d, 'bedTemp0'):.0f} (target {num(d, 'targetBedTemp0'):.0f}) C | error code {errcode(d)}")


async def _talk(host, send, until, seconds, sent):
    """Send messages, merge every JSON reply, return once until(merged) is true or time is up."""
    d, end = {}, time.monotonic() + seconds
    address = f"[{host}]" if ":" in host else host
    async with websockets.connect(f"ws://{address}:{WS_PORT}", open_timeout=6, close_timeout=1, max_size=None,
                                  proxy=None) as w:
        for message in send:
            if sent is not None:
                sent.append(message)  # noted before the send: a send that fails may still have arrived
            await w.send(json.dumps(message))
        while time.monotonic() < end and not until(d):
            try:
                raw = await asyncio.wait_for(w.recv(), max(0.1, end - time.monotonic()))
            except asyncio.TimeoutError:
                break
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", "replace")
            if "heart_beat" in raw:
                await w.send("ok")
            try:
                reply = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            if isinstance(reply, dict) and reply.get("ModeCode") != "heart_beat":
                d.update(reply)
    return d


def talk(host, send, until, seconds, sent=None):
    try:
        return asyncio.run(_talk(host, send, until, seconds, sent))
    except CONTACT as e:
        raise Unreachable(f"{type(e).__name__}: {e}") from e


def poll(host):
    """What the printer says about itself, which may be incomplete."""
    return talk(host, [{"method": "get", "params": {"ReqPrinterPara": 1}}], lambda d: all(k in d for k in NEED), READ_SECONDS)


def read(host):
    d = poll(host)
    if "state" not in d:
        raise Refused("the printer answered, but sent no state")
    return d


def files(host):
    d = talk(host, [{"method": "get", "params": {"reqGcodeFile": 1}}], lambda d: "retGcodeFileInfo2" in d, LIST_SECONDS)
    listed = d.get("retGcodeFileInfo2")
    if not isinstance(listed, list):
        raise Refused("the printer sent no file list")
    return {f["name"]: f for f in listed if isinstance(f, dict) and isinstance(f.get("name"), str)}


def _command(host, action, params, reached):
    """Send one set command, then read the state back until reached(state)."""
    sent = []
    seconds = CONFIRM_SECONDS[action]
    was_sent = f"the {action} command WAS SENT"
    try:
        try:
            talk(host, [{"method": "set", "params": params}], lambda d: False, SEND_LINGER, sent)
        except Unreachable:
            if not sent:
                raise
        end = time.monotonic() + seconds
        while True:
            lost = False
            try:
                d = read(host)
                if reached(d):
                    return d
                seen = f"Now: {line(d)}"
            except Unreachable:
                lost = True
            except Refused as e:
                seen = f"Last reply: {e}"
            if time.monotonic() >= end:
                break
            time.sleep(CONFIRM_POLL)
        if lost:
            raise NotConfirmed(f"{was_sent}, then contact with the printer was lost, so it is not confirmed. Look at the printer.")
        raise NotConfirmed(f"{was_sent}, but the printer did not confirm it in {seconds} s. {seen}. Look at the printer.")
    except (Unreachable, NotConfirmed):
        raise
    except BaseException as e:  # Ctrl-C included: after a send, never leave with a code that means "nothing sent"
        if not sent:
            raise
        raise NotConfirmed(f"{was_sent}, but it was not confirmed ({type(e).__name__}). Look at the printer.") from e


def start(host, name, who, self_test):
    entry = files(host).get(name)
    if not entry or not entry.get("path"):
        raise Refused(f"{name} is not on the printer; see: k1c files")
    d = read(host)
    if state(d) not in (0, 2, 4):
        raise Refused(f"the printer is busy: {line(d)}")
    if errcode(d):
        raise Refused(f"the printer reports an error: {line(d)}")
    try:
        config.write_log("start", who, name)
    except (OSError, ValueError) as e:
        raise Refused(f"cannot write the action log {config.log_path()} ({e}); nothing was sent")
    d = _command(host, "start", {"opGcodeFile": f"printprt:{entry['path']}", "enableSelfTest": int(self_test)},
                 lambda d: state(d) in (1, 9) and file_of(d) == name)
    return "started. A person must watch the first layers. " + line(d)


def control(host, action, who, warn):
    """pause, resume or stop. A stop goes out even when the log cannot be written."""
    done, params = CONTROLS[action]
    if action == "stop":
        d = poll(host)
        if state(d) in NOTHING_TO_STOP:
            raise Refused(f"nothing to stop: {line(d)}")
        if state(d) is None:
            warn("k1c: WARNING: the printer's state was unreadable; sending the stop anyway")
    else:
        d = read(host)
        if state(d) != NEEDED[action]:
            raise Refused(f"nothing to {action}: {line(d)}")
    try:
        config.write_log(action, who, d.get("printFileName") or "")
    except Exception as e:
        if action != "stop":
            raise Refused(f"cannot write the action log {config.log_path()} ({e}); nothing was sent")
        warn(f"k1c: WARNING: cannot write the action log ({e}); sending the stop anyway")
    d = _command(host, action, params, lambda d: state(d) in done)
    return f"{action} confirmed. " + line(d)


def _multipart(name, data):
    boundary = "k1c-" + uuid.uuid4().hex
    head = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n")
    return f"multipart/form-data; boundary={boundary}", head.encode() + data + f"\r\n--{boundary}--\r\n".encode()


def upload(host, path):
    name = os.path.basename(path)
    facts, data = gcode.check(path)
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.gcode", name):
        raise Refused("file name: letters, digits, dot, dash and underscore only, ending in .gcode")
    if name in files(host):
        raise Refused(f"{name} is already on the printer; use a new name")
    kind, body = _multipart(name, data)
    connection = http.client.HTTPConnection(host, HTTP_PORT, timeout=HTTP_TIMEOUT)
    try:
        try:
            connection.connect()
        except (OSError, UnicodeError) as e:
            raise Unreachable(f"{type(e).__name__}: {e}") from e
        try:
            return _send_and_verify(host, connection, name, kind, body, len(data), facts)
        except NotConfirmed:
            raise
        except BaseException as e:
            raise NotConfirmed(f"{name} was being sent, then this failed: {type(e).__name__}. It may or may not be on "
                               "the printer; see: k1c files") from e
    finally:
        connection.close()


def _send_and_verify(host, connection, name, kind, body, size, facts):
    connection.request("POST", f"/upload/{name}", body, {"Content-Type": kind, "Content-Length": str(len(body))})
    response = connection.getresponse()
    response.read()
    if response.status >= 400:
        raise NotConfirmed(f"{name} was sent, but the printer answered HTTP {response.status}; see: k1c files")
    seen = "the printer does not list it"
    for _ in range(UPLOAD_POLLS):
        time.sleep(UPLOAD_POLL)
        try:
            entry = files(host).get(name)
        except (Unreachable, Refused):
            seen = "contact was lost while reading the file list"
            continue
        if entry:
            if num(entry, "file_size", -1) == size:
                return f"uploaded {name} ({size} bytes, same size on the printer). NOT started. {facts}"
            seen = f"the printer lists it with {entry.get('file_size')} bytes"
    raise NotConfirmed(f"{name} was sent ({size} bytes), but it is not confirmed: {seen}")


def watch(host, minutes, say):
    """Print one line per milestone until the job ends. Only reads. Returns the exit code."""
    say("watching: this only reads from the printer, it sends no command")
    end = time.monotonic() + minutes * 60
    last, begun, d, fails, quarter = None, False, None, 0, -1

    def tell(text):
        say(f"{time.strftime('%H:%M:%S')} {text}")

    while time.monotonic() < end:
        try:
            d = read(host)
        except (Unreachable, Refused) as e:
            fails += 1
            if fails in (3, 30):
                tell(f"NO CONTACT with the printer ({e}): I cannot see it now")
        else:
            fails = 0
            s = state(d)
            target, now = num(d, "targetNozzleTemp"), num(d, "nozzleTemp")
            hot = target > 170 and now >= target - 5
            over = target > 170 and now > target + 15
            key = (s, errcode(d), d.get("materialDetector1"), hot, over, num(d, "layer") > 0)
            q = int(num(d, "printProgress") // 25)
            if key != last or (s == 1 and q > quarter):
                tell(("TOO HOT " if over else "") + line(d) + f" | runout sensor {d.get('materialDetector1')}")
                last, quarter = key, q
            begun = begun or s in (1, 5, 9)
            if begun and s in ENDED + (0,):
                tell(f"JOB ENDED as {STATES.get(s)}. Ask a person whether the part is good.")
                return 0
        time.sleep(min(WATCH_INTERVAL, max(0.0, end - time.monotonic())))
    tell("WATCH TIME OVER, the job may still be running: " + line(d) if d else "WATCH TIME OVER, never reached the printer")
    return 5
