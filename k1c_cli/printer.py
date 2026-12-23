"""Talk to the printer: read its state, list and upload files, start, pause, resume and stop.

Three rules hold everywhere here. A command is called done only after the printer's state was read back.
Once something has been sent, every failure is NotConfirmed, never Unreachable. And what makes the machine
do more (start, resume) wants a clear state, error code 0, readable temperatures and filament at the
sensor; a stop goes out.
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
CONFIRM_SECONDS = {"start": 40, "pause": 120, "resume": 120, "stop": 90}
# Seen on a K1C: a cancel during self-test took 45 s; pausing took 30 s and resuming 45 s with a hot nozzle.
CONFIRM_POLL = 2
HTTP_TIMEOUT = 120
UPLOAD_POLLS = 5
UPLOAD_POLL = 2
WATCH_INTERVAL = 5
START_GRACE = 60          # watch: a start just pressed on the screen may take this long to show
NO_CONTACT_REPEAT = 300   # watch: how often the lost contact is said again
NOZZLE_ALARM_C = gcode.MAX_NOZZLE_C + 10
PLATE_ALARM_C = gcode.MAX_PLATE_C + 10

# 0,1,2,4,5 were read on a K1C or in captures from one on firmware 1.3.5.22; 7 and 9 only in those captures.
# 6 and 8 were read on a K1C on 1.3.5.22 in one job, when a person paused and resumed on the screen.
# Their names are our reading of the order of states, not a documented meaning.
STATES = {0: "idle", 1: "printing", 2: "finished", 3: "failed", 4: "stopped", 5: "paused", 6: "pausing",
          7: "cancelling", 8: "resuming", 9: "starting"}
ENDED = (2, 3, 4)
ACTIVE = (1, 5, 6, 7, 8, 9)  # printing, paused, pausing, cancelling, resuming, starting: there is a job
NO_JOB = (0, 2, 3, 4)
NEED = ("state", "err", "nozzleTemp", "bedTemp0", "printFileName", "materialDetector1")
CONTACT = (OSError, asyncio.TimeoutError, UnicodeError, http.client.HTTPException, WebSocketException)

# pause, resume, stop: (states that count as done, what is sent)
CONTROLS = {"pause": ((5,), {"pause": 1}), "resume": ((1,), {"pause": 0}), "stop": ((0, 4), {"stop": 1})}
# pause and resume are sent in one known state only. A stop is sent in every state except these,
# because a state this tool does not know must never stand in the way of stopping.
NEEDED = {"pause": 1, "resume": 5}
NOTHING_TO_STOP = (0, 2, 4)
FINISHED = 2
# materialDetector1 is 0 with filament and 1 without. Source: a published capture of a runout on a K1C (1.3.5.22),
# github.com/3dg1luk43/ha_creality_ws, tools/tests/fixtures/k1c_runout.jsonl at commit 58c00818.
FILAMENT_MARK = {True: "", False: " | NO FILAMENT", None: " | filament ?"}  # how a line ends
TEMPERATURES = (("nozzleTemp", "nozzle temperature"), ("bedTemp0", "plate temperature"))
LOOK = "a person must look at the printer; resume can also be pressed on its screen"


def num(d, key, default=0.0):
    try:
        value = float(d.get(key))
    except (TypeError, ValueError, OverflowError):
        return default
    return value if math.isfinite(value) else default


def reading(d, key):
    """A number the printer sent, or None when it sent none that can be read."""
    return None if isinstance(d.get(key), bool) else num(d, key, None)


def shown(d, key, per=1):
    value = reading(d, key)
    return "?" if value is None else f"{value / per:.0f}"


def filament(d):
    """True: filament at the sensor. False: none. None: the printer did not say."""
    return {0: True, 1: False}.get(whole(d.get("materialDetector1")))


def state(d):
    """The state code, or None when there is none or it is not a whole number."""
    return whole(d.get("state"))


def whole(value):
    """A whole number (also written as text), or None."""
    if isinstance(value, bool):
        return None
    number = num({"value": value}, "value", None)
    return int(number) if number is not None and number.is_integer() else None


def errcode(d):
    """The error code, or None when the printer did not say clearly."""
    e = d.get("err")
    return whole(e.get("errcode") if isinstance(e, dict) else e)


def error_text(d):
    code = errcode(d)
    if code is not None:
        return str(code)
    return f"not understood: {d['err']}" if "err" in d else "unknown"


def unclear(d):
    """Why nothing may be started or resumed, apart from the state. Empty when all is clear."""
    found = []
    if errcode(d) is None:
        found.append("the printer did not say clearly whether it has an error")
    elif errcode(d) != 0:
        found.append("the printer reports an error")
    missing = [f"no readable {label}" for key, label in TEMPERATURES if reading(d, key) is None]
    if missing:
        found.append("the printer sent " + " and ".join(missing))
    if filament(d) is False:
        found.append("the printer's sensor sees no filament")
    elif filament(d) is None:
        found.append("the printer did not say whether it has filament")
    return "; ".join(found)


def file_of(d):
    return os.path.basename(str(d.get("printFileName") or ""))


def state_name(d):
    s = state(d)
    return "state unreadable" if s is None else STATES.get(s, f"state {s}")


def line(d):
    s = state(d)
    text = state_name(d)
    if s in (1, 5, 6, 8):
        text += (f" {file_of(d) or '?'}: {shown(d, 'printProgress')}%, layer {shown(d, 'layer')}"
                 f"/{shown(d, 'TotalLayer')}, about {shown(d, 'printLeftTime', 60)} min left")
    return text + (f" | nozzle {shown(d, 'nozzleTemp')} (target {shown(d, 'targetNozzleTemp')}) C,"
                   f" plate {shown(d, 'bedTemp0')} (target {shown(d, 'targetBedTemp0')}) C | error code {error_text(d)}"
                   + FILAMENT_MARK[filament(d)])


async def _talk(host, send, until, seconds, sent, d):
    """Send messages, merge every JSON reply into d, stop once until(d) is true or time is up."""
    end = time.monotonic() + seconds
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
                try:
                    await w.send("ok")
                except CONTACT:
                    pass  # closing: read what has already arrived; a dead connection shows at the next read
            try:
                reply = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            if isinstance(reply, dict) and reply.get("ModeCode") != "heart_beat":
                d.update(reply)


def talk(host, send, until, seconds, sent=None, into=None):
    """Return what the printer replied. With `into`, the replies are also kept there when contact breaks."""
    d = {} if into is None else into
    try:
        asyncio.run(_talk(host, send, until, seconds, sent, d))
        return d
    except CONTACT as e:
        raise Unreachable(f"{type(e).__name__}: {e}") from e


ASK_STATE = [{"method": "get", "params": {"ReqPrinterPara": 1}}]


def read(host):
    d = talk(host, ASK_STATE, lambda d: all(k in d for k in NEED), READ_SECONDS)
    if "state" not in d:
        raise Refused("the printer answered, but sent no state")
    return d


def files(host):
    d = talk(host, [{"method": "get", "params": {"reqGcodeFile": 1}}], lambda d: "retGcodeFileInfo2" in d, LIST_SECONDS)
    listed = d.get("retGcodeFileInfo2")
    if not isinstance(listed, list):
        raise Refused("the printer sent no file list")
    return {f["name"]: f for f in listed if isinstance(f, dict) and isinstance(f.get("name"), str)}


def state_before_stop(host):
    """Whatever arrives up to the state. Nothing that goes wrong here may keep a stop from being sent."""
    d = {}
    try:
        talk(host, ASK_STATE, lambda d: "state" in d, READ_SECONDS, into=d)
    except Exception:
        pass
    return d


def _send(host, params, sent, tries):
    """Send a set command. A connection that fails with nothing sent is tried `tries` times."""
    for left in reversed(range(tries)):
        try:
            talk(host, [{"method": "set", "params": params}], lambda d: False, SEND_LINGER, sent)
            return
        except Unreachable:
            if sent:
                return  # it may have arrived: only reading the state back can tell
            if not left:
                raise


def _command(host, action, params, reached):
    """Send one set command, then read the state back until reached(state)."""
    sent = []
    seconds = CONFIRM_SECONDS[action]
    was_sent = f"the {action} command WAS SENT"
    try:
        _send(host, params, sent, 2 if action == "stop" else 1)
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
    why = unclear(d)
    if why:
        raise Refused(f"{why}: {line(d)}")
    try:
        config.write_log("start", who, name)
    except (OSError, ValueError) as e:
        raise Refused(f"cannot write the action log {config.log_path()} ({e}); nothing was sent")
    d = _command(host, "start", {"opGcodeFile": f"printprt:{entry['path']}", "enableSelfTest": int(self_test)},
                 lambda d: state(d) in (1, 9) and file_of(d) == name)
    return "started. A person must watch the first layers. " + line(d)


def _log_or_refuse(action, who, detail):
    try:
        config.write_log(action, who, detail)
    except Exception as e:
        raise Refused(f"cannot write the action log {config.log_path()} ({e}); nothing was sent")


def control(host, action, who):
    """pause or resume: sent in one known state only. Resume also wants everything else to be clear."""
    done, params = CONTROLS[action]
    try:
        d = read(host)
    except Refused as e:
        raise Refused(f"{e}; {LOOK}" if action == "resume" else str(e))
    if state(d) != NEEDED[action]:
        look = f"; {LOOK}" if action == "resume" and state(d) is None else ""
        raise Refused(f"nothing to {action}: {line(d)}{look}")
    why = unclear(d) if action == "resume" else ""  # an error or an unknown temperature never holds back a pause
    if why:
        raise Refused(f"not resumed: {why}: {line(d)}; {LOOK}")
    _log_or_refuse(action, who, d.get("printFileName") or "")
    d = _command(host, action, params, lambda d: state(d) in done)
    return f"{action} confirmed. " + line(d)


def stop(host, who, warn, emergency=False):
    """Stop the job. What is unknown never keeps a stop back.

    An emergency stop is sent at once. Otherwise the state is read first, and the stop is
    held back only when that state says there is nothing to stop.
    """
    done, params = CONTROLS["stop"]
    d, job_seen = {}, False
    if not emergency:
        d = state_before_stop(host)
        job_seen = state(d) in ACTIVE
        if state(d) in NOTHING_TO_STOP:
            raise Refused(f"nothing to stop: the printer is {state_name(d)}")
        if state(d) is None:
            warn("k1c: WARNING: the printer's state was unreadable; sending the stop anyway")
    try:
        config.write_log("stop", who, d.get("printFileName") or "")
    except Exception as e:
        warn(f"k1c: WARNING: cannot write the action log ({e}); sending the stop anyway")
    d = _command(host, "stop", params, lambda d: state(d) in done or state(d) == FINISHED)
    if state(d) == FINISHED:
        return "the stop was sent; the printer says the job had already finished. " + line(d)
    if not job_seen:
        return ("the stop was sent; the printer says no job is running now. "
                "A stop does not cool a printer without a job. " + line(d))
    return "stop confirmed. " + line(d)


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


def too_hot(d):
    """Which parts are too hot: far above their target, or above what the printer should ever reach."""
    target, nozzle = num(d, "targetNozzleTemp"), num(d, "nozzleTemp")
    parts = []
    if nozzle > NOZZLE_ALARM_C or (target > 170 and nozzle > target + 15):
        parts.append("nozzle")
    if num(d, "bedTemp0") > PLATE_ALARM_C:
        parts.append("plate")
    return " and ".join(parts)


def watch(host, minutes, say):
    """Print one line per milestone until the job ends. Only reads. Returns the exit code."""
    say("watching: this only reads from the printer, it sends no command")
    end = time.monotonic() + minutes * 60
    d, seen_at = None, None      # the last good reading, and the clock time of it
    last, quarter, begun = None, -1, False
    fails, told_lost = 0, None
    idle_since = None            # the first good reading that shows no job, while none has begun

    def tell(text):
        say(f"{time.strftime('%H:%M:%S')} {text}")

    def described(d):
        hot = too_hot(d)
        return (f"TOO HOT ({hot}) " if hot else "") + line(d)

    while time.monotonic() < end:
        try:
            latest = read(host)
        except (Unreachable, Refused) as e:
            fails += 1
            if fails >= 3 and (told_lost is None or time.monotonic() - told_lost >= NO_CONTACT_REPEAT):
                before = f"; last seen at {seen_at}: {described(d)}" if d else ""
                tell(f"NO CONTACT with the printer ({e}): I cannot see it now{before}")
                told_lost, last = time.monotonic(), None  # print the next good reading, changed or not
        else:
            d, seen_at, fails, told_lost = latest, time.strftime("%H:%M:%S"), 0, None
            s = state(d)
            target = num(d, "targetNozzleTemp")
            at_heat = target > 170 and num(d, "nozzleTemp") >= target - 5
            unknown = tuple(reading(d, k) is None for k, _ in TEMPERATURES)
            key = (s, error_text(d), filament(d), at_heat, too_hot(d), num(d, "layer") > 0, unknown)
            q = int(num(d, "printProgress") // 25)
            if key != last or (s == 1 and q > quarter):
                tell(described(d))
                last, quarter = key, q
            begun = begun or s in ACTIVE
            if idle_since is None and not begun and s in NO_JOB:
                idle_since = time.monotonic()
            if begun and s in ENDED + (0,):
                tell(f"JOB ENDED as {STATES.get(s)}. Ask a person whether the part is good.")
                return 0
            if not begun and s in NO_JOB and time.monotonic() - idle_since >= START_GRACE:
                tell(f"no job is running: {described(d)}")
                return 0
        time.sleep(min(WATCH_INTERVAL, max(0.0, end - time.monotonic())))
    if d is None:
        tell("WATCH TIME OVER, never reached the printer")
    elif fails:
        tell(f"WATCH TIME OVER, no contact with the printer now; last seen at {seen_at}: {described(d)}")
    elif not begun and state(d) in NO_JOB:
        tell(f"WATCH TIME OVER, no job is running: {described(d)}")
    else:
        tell("WATCH TIME OVER, the job may still be running: " + described(d))
    return 5
