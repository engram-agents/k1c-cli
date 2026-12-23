# k1c-cli

A small command-line tool for a Creality K1C 3D printer, over your own network.

This project is NOT affiliated with Creality. It is not supported by them.

Tested on: K1C, stock firmware 1.3.5.22. Other models and versions are untried.

## What was really tried on a printer

Tried once each on a K1C, with this package (2026-12-23): `status`, `files`, `check`,
`upload` and `snapshot`. An earlier prototype of `watch` followed one short print.

NOT yet tried on a printer: `start`, `pause`, `resume`, `stop`, and this package's `watch`.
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
- `check` looks only at the two temperatures on the `START_PRINT` line
  (nozzle up to 300 C, plate up to 100 C). It does not check the other lines of the file.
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
- `start` refuses if the printer is busy or reports an error. `--self-test` asks
  the printer to run its self test first.
- `stop` is refused only when the printer is idle, finished or stopped (states 0, 2
  and 4). In every other state it is sent, also when the code is unknown. If the
  printer answers but its state cannot be read, it is sent with a warning.
  `start`, `pause` and `resume` refuse an unknown or missing state.
- "started" and "confirmed" are printed only after the printer's state was read back.
- `watch` runs for 90 minutes unless you give `--minutes`.
- `snapshot` reads video for about 14 seconds (`--seconds`) and keeps the last frame.
  It never overwrites a file. It starts `go2rtc` with a temporary config and ends it
  again. It needs IPv4.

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
| 7 | cancelling | only in published captures |
| 9 | starting | only in published captures |

The captures are those of `ha_creality_ws` (below), from a K1C on firmware 1.3.5.22.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Done |
| 1 | Refused. No command or file was sent |
| 2 | Wrong usage |
| 3 | Sent, but NOT confirmed. Look at the printer |
| 4 | Printer unreachable. No command or file was sent |
| 5 | `watch` ran out of time before the job ended |
| 130 | Interrupted with Ctrl-C (after a send, you get 3 instead) |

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
