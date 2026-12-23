# k1c-cli

A small command-line tool for a Creality K1C 3D printer, over your own network.

This project is NOT affiliated with Creality. It is not supported by them.

Tested on: K1C, stock firmware 1.3.5.22. Other models and versions are untried.

## What was really tried on a printer

Tried once each on a K1C, with this package (2026-12-23): `status`, `files`, `check`,
`upload` and `snapshot`. An earlier prototype of `watch` followed one short print.

`status`, `check`, `watch` and `snapshot` have changed since those runs. `status` in its current form was
read once on a real K1C and showed the filament field. The new code of `check`, `watch` and `snapshot`
is untried on a printer. That includes the short list of `go2rtc` modules that `snapshot` now loads:
it is untried on a real camera.

NOT yet tried on a printer: `start`, `pause`, `resume`, `stop`, and this package's `watch`.
This tool has never sent `start`, `pause`, `resume` or `stop` to a real printer.
They are tested only against a fake printer. Try them first with a person at the printer.

The one camera picture was dark and blurry, and the plate could not be seen in it.
Look at your own picture before you rely on it.

## Safety

- Keep a person at the printer. Never print unattended on the strength of this tool.
- The printer counts motion, not plastic. "printing", "finished" and "material used"
  do not prove that a part exists. Only a person looking at it can.
- The printer's ports have no login. Anyone on the same network can control it.
  Keep it on a network you trust. Do not open it to the internet.
- `--yes-from` is a declaration written to a log. It is not a security control.
  The tool cannot check that the person said yes.
- `check` looks only at the temperatures on the `START_PRINT` lines
  (nozzle up to 300 C, plate up to 100 C). Every such line is checked. A commented line
  does not count. It does not check the other lines of the file.
- There is no heating command and no way to send a raw command.
- A stop command is not a fire alarm and not an off switch. With smoke, a smell or
  anything burning, people leave first and call for help.

## Install

You need Python 3.10 or newer.

```
pip install .              # status, files, check, upload, watch, start, pause, resume, stop
pip install '.[camera]'    # also snapshot
```

`snapshot` also needs the [go2rtc](https://github.com/AlexxIT/go2rtc) program.
Put it on your `PATH`, or name it in the config file.
You need `go2rtc` 1.9.12 or newer. `snapshot` asks it for its version and refuses an older one,
because older versions would leave the whole of its control API open while it runs. See "Camera" below.

## Config

The printer address is taken from the first of these:

1. `--host NAME` (before the command: `k1c --host 192.0.2.10 status`)
2. the `K1C_HOST` environment variable
3. `"host"` in the config file

The config file is `$K1C_CONFIG`. If that is not set, it is
`$XDG_CONFIG_HOME/k1c/config.json`, or `~/.config/k1c/config.json`.

```
{
  "host": "192.0.2.10",
  "go2rtc": "/path/to/go2rtc"
}
```

`go2rtc` is optional. See `config.example.json`. Replace the address with your printer's.
A host is a name, an IPv4 address or an IPv6 address, with no port.

## The action log

`start`, `pause`, `resume` and `stop` write one line to a log before they send anything.
An emergency stop without a reason is logged as "no reason given", and a stop with a blank
name as "no name given".
It records the time, your user name, the action, who said yes, and the file.

The log is `$K1C_LOG`. If that is not set, it is `$XDG_STATE_HOME/k1c/actions.jsonl`,
or `~/.local/state/k1c/actions.jsonl`.

If the log cannot be written, nothing is sent. The one exception is `stop`:
it is still sent, with a warning. `upload` is not logged.

## Commands

| Command | What it does | Example |
|---|---|---|
| `status` | What the printer is doing now | `k1c status --json` |
| `files` | Files stored on the printer | `k1c files` |
| `check` | Temperatures, time and size of a sliced file. Needs no printer | `k1c check part.gcode` |
| `upload` | Copy a file to the printer. Never starts it | `k1c upload part.gcode` |
| `watch` | One line per milestone until the job ends. Only reads | `k1c watch --minutes 120` |
| `snapshot` | Save one camera picture as a JPEG | `k1c snapshot now.jpg` |
| `start` | Start a stored file | `k1c start part.gcode --yes-from Alex` |
| `pause` | Pause the job | `k1c pause --yes-from Alex` |
| `resume` | Resume the job | `k1c resume --yes-from Alex` |
| `stop` | Stop the job | `k1c stop --yes-from Alex` or `k1c stop --emergency "nozzle far too hot"` |

Notes:

- `upload` refuses a name that is already on the printer. Names may use letters,
  digits, dot, dash and underscore, and must end in `.gcode`.
- `start` refuses if the printer is busy, reports an error, does not say clearly whether it
  has one, sends no readable temperature, or does not say that filament is at the sensor.
  `--self-test` asks the printer to run its self test first.
- A number that the printer did not send, or that cannot be read, is shown as `?`.
  It is unknown, not zero.
- "started" and "confirmed" are printed only after the printer's state was read back.
- Options must be written in full. `--yes` is not accepted for `--yes-from`.

### Stopping

One rule: `start` and `resume` make the machine do more. Each is sent only when the read
before it says clearly all four of these: the right state, error code 0, a readable nozzle
and plate temperature, and filament at the sensor. What makes the machine stop goes out.

- The right state is idle, finished or stopped for `start`, and paused for `resume`.
- If `resume` is refused, a person must look at the printer. Resume can also be pressed on its screen.
- `pause` looks at the state only. An error, an unknown temperature or the filament sensor does not
  hold back a pause.

- `stop --yes-from WHO` reads the state first, and waits for nothing else. It is refused
  only when the printer is idle, finished or stopped (states 0, 2 and 4). If the state
  cannot be read, for any reason, the stop is sent with a warning. A blank name also gives
  a warning, and the stop is still sent. `start`, `pause` and `resume` refuse a blank name.
- `stop --emergency "REASON"` reads nothing first. It is sent at once, also to a printer
  that is not printing. A missing reason gives a warning, and the stop is still sent.
- If the connection for the stop fails before anything is sent, it is tried once more.
- `stop` waits up to 90 seconds to read back "idle" or "stopped". If the printer says the
  job had already finished, the tool says the stop was sent, not "confirmed".
- "stop confirmed" is said only when the read before the stop showed a job: printing, paused,
  pausing, cancelling, resuming or starting (states 1, 5, 6, 7, 8 and 9). After any other stop,
  also an emergency stop, the tool says the stop was sent and no job is running now.
- `stop` only ends a job. It cannot cool a printer that is not printing.
- `start`, `pause` and `resume` refuse an unknown or missing state.

### Watching

- `watch` runs for 90 minutes unless you give `--minutes`.
- `status` and `watch` end a line with `NO FILAMENT` when the filament sensor sees none, and
  with `filament ?` when the printer did not say. See "The filament sensor" below.
- If no job is running (idle, finished, failed or stopped), it keeps reading for 60 seconds,
  because a start just pressed on the screen takes a moment. Then it says so and ends.
- `TOO HOT` names the nozzle or the plate. It appears when the nozzle is more than 15 C
  above its target (targets above 170 C), or above 310 C whatever the target is, or when
  the plate is above 110 C.
- `NO CONTACT` is repeated about every 5 minutes. An old reading is then shown only as
  "last seen at" with its time.

### Camera

- `snapshot` reads video for about 14 seconds (`--seconds`) and keeps the last frame.
  It never overwrites a file. It needs IPv4.
- It starts `go2rtc` with a temporary config and ends it again. If `k1c` itself is killed
  hard (`SIGKILL` or `SIGQUIT`), `go2rtc` can be left running. End it yourself then.
- While the picture is taken (about 14 seconds), other programs on your computer that find the port
  can reach only the video path. Through it they can make `go2rtc` open a `webrtc:` address of their
  choice, but not an `http`, `rtsp`, `ffmpeg` or `exec` source.
- The control address of `go2rtc` is on your own computer only (127.0.0.1). The socket that
  carries the video is on your computer's address in your network.
- `go2rtc` 1.11.0 also opened UDP sockets on all addresses in a test in an isolated network:
  one on port 5353 (mDNS) and two on other ports. What they accept was not found out.

## For AI agents

`skills/k1c-printer/SKILL.md` is a skill file: the order of work, what only a person
can see, and what to do when a number looks wrong. Copy the folder to where your agent
loads skills from.

## Printer states

| Code | Name | Where the code was seen |
|---|---|---|
| 0 | idle | on a K1C, or in captures from one |
| 1 | printing | on a K1C, or in captures from one |
| 2 | finished | on a K1C, or in captures from one |
| 3 | failed | not recorded as seen; the name is an assumption |
| 4 | stopped | on a K1C, or in captures from one |
| 5 | paused | on a K1C, or in captures from one |
| 6 | pausing | on a K1C, in one job; the name is our reading |
| 7 | cancelling | only in published captures |
| 8 | resuming | on a K1C, in one job; the name is our reading |
| 9 | starting | only in published captures |

The captures are those of `ha_creality_ws` (below), from a K1C on firmware 1.3.5.22.

In one pause on a K1C, made by a person on the printer's screen, the error code stayed 0.

### The filament sensor

The printer's field `materialDetector1` is 0 when there is filament at the sensor and 1 when there
is none. This comes from [one published capture of a real runout](https://github.com/3dg1luk43/ha_creality_ws/blob/58c00818/tools/tests/fixtures/k1c_runout.jsonl)
on a K1C, firmware 1.3.5.22. It is not our own test. In it the printer paused, the field became 1
just after, and the error code stayed 0.

0 does not prove that plastic comes out of the nozzle.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Done. For `watch`: the job ended, or no job was running |
| 1 | Refused. No command or file was sent |
| 2 | Wrong usage |
| 3 | Sent, but NOT confirmed. Look at the printer |
| 4 | Printer unreachable. No command or file was sent |
| 5 | `watch` ran out of time before the job ended |
| 130 | Interrupted with Ctrl-C before anything was sent. After a send you get 3 or 0 |

## Tests

```
pip install -e '.[camera,test]'
python -m pytest
python tests/mutants.py
```

The tests use a fake printer and a fake `go2rtc` on 127.0.0.1. They never contact a printer.
`tests/mutants.py` breaks the code on purpose and checks that the tests notice.

## Credits

What this tool knows about the printer's local protocol comes from reading these
projects. Thank you to their authors.

- [OrcaSlicer](https://github.com/OrcaSlicer/OrcaSlicer), `src/slic3r/Utils/CrealityPrint.cpp`
- [3dg1luk43/ha_creality_ws](https://github.com/3dg1luk43/ha_creality_ws)
- [kooshak/k1c-control-panel-orcaplugin](https://github.com/kooshak/k1c-control-panel-orcaplugin)
- [AlexxIT/go2rtc](https://github.com/AlexxIT/go2rtc), which `snapshot` runs as a separate program

No code from these projects was copied into this one.

## Licence

Apache-2.0. See `LICENSE`.
