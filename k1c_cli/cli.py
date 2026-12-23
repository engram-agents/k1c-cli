"""The k1c command line."""
import argparse
import contextlib
import json
import math
import os
import sys

from . import NotConfirmed, Refused, Unreachable, camera, config, gcode, printer

DESCRIPTION = """A small tool for a Creality K1C 3D printer. Not affiliated with Creality.

It has no heating command. The printer address comes from --host, then $K1C_HOST,
then "host" in the config file ($K1C_CONFIG, else ~/.config/k1c/config.json).
"""
EPILOG = """--yes-from is a declaration written to the action log, not a security control.
The printer counts motion, not plastic: "printing" and "finished" are never proof
that a part exists. Only a person looking at it is.

exit codes: 0 done, 1 refused and nothing sent, 2 wrong usage, 3 sent but NOT
confirmed, 4 printer unreachable and nothing sent, 5 watch time ran out,
130 interrupted
"""
YES = "the person who said yes; written to the log, a declaration and not a security control"


def positive(text):
    value = float(text)
    if not (math.isfinite(value) and value > 0):
        raise argparse.ArgumentTypeError("must be a number above 0")
    return value


class _Parser(argparse.ArgumentParser):
    """No option is guessed from its first letters, here or in any command."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)


def parser():
    a = _Parser(prog="k1c", description=DESCRIPTION, epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--host", help="the printer's name or address")
    s = a.add_subparsers(dest="cmd", required=True, metavar="COMMAND")
    s.add_parser("status", help="what the printer is doing now").add_argument("--json", action="store_true")
    s.add_parser("files", help="print files stored on the printer")
    s.add_parser("check", help="temperatures, time and size of a sliced file").add_argument("file", metavar="FILE")
    s.add_parser("upload", help="copy a file to the printer; never starts it").add_argument("file", metavar="FILE")
    p = s.add_parser("watch", help="one line per milestone until the job ends; only reads")
    p.add_argument("--minutes", type=positive, default=90)
    p = s.add_parser("snapshot", help="save one camera picture as a JPEG")
    p.add_argument("out", metavar="OUT.jpg")
    p.add_argument("--seconds", type=positive, default=14, help="how long to read the video (default 14)")
    p = s.add_parser("start", help="start a stored file")
    p.add_argument("name", metavar="NAME")
    p.add_argument("--yes-from", required=True, metavar="WHO", help=YES)
    p.add_argument("--self-test", action="store_true", help="let the printer run its self test first")
    for command in ("pause", "resume"):
        s.add_parser(command, help=f"{command} the job").add_argument("--yes-from", required=True, metavar="WHO", help=YES)
    g = s.add_parser("stop", help="stop the job").add_mutually_exclusive_group(required=True)
    g.add_argument("--yes-from", metavar="WHO", help=YES)
    g.add_argument("--emergency", metavar="REASON", help="stop at once, with no yes and no read first; the reason is logged")
    return a


def say(text, stream=None):
    """Print. A closed or full output must never change what the exit code says about the printer."""
    stream = stream or sys.stdout
    try:
        try:
            print(text, file=stream, flush=True)
        except UnicodeError:
            print(text.encode("ascii", "backslashreplace").decode(), file=stream, flush=True)
    except (OSError, ValueError):
        with contextlib.suppress(Exception):  # or Python fails again when it flushes at exit
            null = os.open(os.devnull, os.O_WRONLY)
            os.dup2(null, stream.fileno())
            os.close(null)


def warn(text):
    say(text, sys.stderr)


def outcome(text):
    """Print what happened to something that was sent. Ctrl-C here must not turn into "interrupted"."""
    with contextlib.suppress(KeyboardInterrupt):
        say(text)


def run(o):
    if o.cmd == "check":
        say(json.dumps(gcode.check(o.file)[0], indent=1))
        return 0
    host = config.host(o.host)
    who = getattr(o, "yes_from", None)
    if who is not None and not who.strip():
        if o.cmd != "stop":
            raise Refused("the name after --yes-from must not be empty")
        warn("k1c: WARNING: no name was given after --yes-from; sending the stop anyway")
        o.yes_from = "no name given"
    if o.cmd == "status":
        d = printer.read(host)
        say(json.dumps(d, indent=1) if o.json else printer.line(d))
    elif o.cmd == "files":
        for name, f in sorted(printer.files(host).items()):
            say(f"{name} {f.get('file_size')} bytes, {f.get('timeCost')} s")
    elif o.cmd == "upload":
        outcome(printer.upload(host, o.file))
    elif o.cmd == "watch":
        return printer.watch(host, o.minutes, say)
    elif o.cmd == "snapshot":
        say(camera.snapshot(host, o.out, o.seconds))
    elif o.cmd == "start":
        outcome(printer.start(host, o.name, o.yes_from, o.self_test))
    elif o.cmd != "stop":
        outcome(printer.control(host, o.cmd, o.yes_from))
    elif o.emergency is None:
        outcome(printer.stop(host, o.yes_from, warn))
    else:
        reason = o.emergency.strip()
        if not reason:
            warn("k1c: WARNING: no reason was given for the emergency stop; sending it anyway")
        outcome(printer.stop(host, "EMERGENCY: " + (reason or "no reason given"), warn, emergency=True))
    return 0


def main(argv=None):
    o = parser().parse_args(argv)
    try:
        return run(o)
    except Refused as e:
        warn(f"k1c: {e}")
        return 1
    except NotConfirmed as e:
        with contextlib.suppress(KeyboardInterrupt):
            warn(f"k1c: {e}")
        return 3
    except Unreachable as e:
        warn(f"k1c: cannot reach the printer ({e}). Is it switched on?")
        return 4
    except KeyboardInterrupt:
        warn("k1c: interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
