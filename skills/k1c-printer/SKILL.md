---
name: k1c-printer
description: Use when printing something on a Creality K1C with the `k1c` command, or when asked how a print is going. Covers the order of work (slice, check, upload, a person's yes, start, watch), what only a person can see, and what to do when a number looks wrong. Load it before any `k1c` command that changes the printer.
---

# Printing on a K1C with `k1c`

A 3D printer is a hot machine in somebody's home. You can send it files and read
its numbers. You cannot see it, smell it or touch it. Everything below follows
from that.

## Four rules

1. **No start without a clear yes, for this print, from a person who can go to
   the printer.** A yes for an earlier print does not count. "Uploaded" is not a
   yes, and neither is silence. If the design belongs to somebody else, ask them
   too. `--yes-from` records the name; it does not check it. The honesty is yours.
2. **Never start or heat it while nobody is home.**
3. **The printer counts motion, not plastic.** "Printing", "finished", the layer
   number and "material used" all look normal while nothing comes out of the
   nozzle. Never report a part as made until a person has seen it.
4. **"Sent" is not "done".** Say that a command worked only when `k1c` says the
   printer confirmed it. If it says "sent, not confirmed", ask a person to look
   at the printer. Do not send a start, pause or resume again before you know
   its state. **A stop is the exception: send it again if you are not sure.**
   Reading the answer back can take over two minutes, so let `start`, `pause`,
   `resume` and `stop` run for at least 3 minutes before your harness ends them. If
   one was cut off without an answer, treat it as sent and not confirmed.

## The order of work

| Step | You | The person |
|---|---|---|
| 1 | Ask which filament is loaded and which plate is on | Answers |
| 2 | Slice for this printer, this filament, this plate | |
| 3 | `k1c check FILE.gcode`: read temperatures, time, grams, layers | |
| 4 | `k1c status`: idle, finished or stopped, no error, no `?` for the nozzle or plate temperature, and no `NO FILAMENT` or `filament ?` | Printer on a table that does not shake. Plate empty and clean, glue if the plate asks for it |
| 5 | `k1c upload FILE.gcode` (never starts anything) | |
| 6 | Tell them: what, how long, which temperatures. Ask for the yes | Says yes |
| 7 | They press start on the screen, or `k1c start NAME --yes-from WHO` | Watches the first layers |
| 8 | `k1c watch`, in the background | Stays in reach |
| 9 | Ask if the part is good | Looks, lets the plate cool, removes the part and the purge line at the edge |

Temperatures are inside the sliced file. A different filament or plate means
slicing again, not a new setting on the printer.

Do not scale, rotate, mirror or "repair" a model that somebody gave you. If the
slicer shows something that does not match their instructions, stop and ask.

## Filament first, after a long rest

Old PLA takes up water and gets brittle. It can snap inside the feed tube, and
then the printer prints air without any error.

- Bend a piece. If it snaps, do not print with it.
- After a filament change or a long pause, ask the person to run the printer's
  own feed function and to say whether **a string comes out of the nozzle**. A
  "success" on the screen is not enough.
- Then print something tiny (a few minutes) before anything that matters.

## While it prints

`k1c watch` prints one line for each milestone. Run it with whatever your
harness offers for background watching, and act on these:

| Line | Do |
|---|---|
| a temperature shown as `?` | The printer did not say. It is unknown, not cold: treat it as hot, and tell the person if it stays |
| `NO CONTACT` | You are blind. Tell the person now; the print may well be running. A "last seen" reading is old, not current |
| `TOO HOT` | Tell the person now, and say which part. No such line is not proof of a safe temperature: it only compares the printer's own numbers with limits |
| an error code other than 0 | Tell the person the code; look it up in the maker's documentation, do not guess |
| `pausing` or `paused`, and you did not send it | Ask the person first: they may have paused it on the screen. Do not guess a cause, and do not resume it yourself |
| `NO FILAMENT` | The printer's sensor sees no filament. Tell the person at once. The print may pause by itself (it did in one published capture), but do not count on that. The error code can stay 0. They load filament before anyone resumes. No such line does not prove that plastic comes out: only eyes do |
| `filament ?` | The printer did not say whether it has filament. Ask the person to look |
| `JOB ENDED` | Ask whether the part is good. This is not proof of a part |
| `WATCH TIME OVER` | Read the rest of the line. "may still be running": start the watch again. "no contact" or "never reached": you are blind, tell the person now. "no job is running": see the next row |
| `no job is running` | Stop watching. Run `k1c status`, then ask a person how the print ended |

`k1c snapshot OUT.jpg` takes one camera picture. Look at it before you say
anything about it. If you cannot make out the plate, say so: a dark or blurry
picture is not a sign that all is well.

## Stopping

- Ordinary stop or pause: a person's yes. Resume needs one too, from somebody who
  can go to the printer: it sets a hot machine moving again. `k1c` refuses to resume
  while the printer reports an error, sees no filament, or does not say, or while the
  nozzle or plate temperature cannot be read. Then a person looks at the printer first, and presses
  resume on its screen if all is well.
- **A stop only ends a job. It cannot cool a printer that is hot with no job
  running**, and `k1c` has no command that can. Then a person has to go to it.
- After a stop, `k1c` says "stop confirmed" only if it had seen a job first. Else it
  says that no job is running now: that does not tell you what the stop did.
- `k1c stop --emergency "REASON"` is for real danger that you can name from a
  reading during a job (far too hot, an error while heating) when nobody
  answers. Then tell a person at once. **A stop command is not a fire alarm and not an off switch.**
  If there is smoke, a smell or anything burning, people come first: they leave
  and call for help. They cut the power only if that is safe.
- A paused print is still hot.

## Before you report

- Which of your sentences came from the printer, and which from a person's eyes?
- Did the printer confirm the last command, or did you only send it?
- Is anything still hot, or still running?
