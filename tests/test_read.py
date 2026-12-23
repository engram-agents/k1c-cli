"""status, files, check, upload and watch, against a fake printer."""
import http.client
import json
import re
import socket
import subprocess
import sys
import time

import pytest

from conftest import GCODE, ROOT, Clock, multipart
from k1c_cli import printer as module


def dead(*a, **k):
    raise OSError("off")


def test_the_command_starts_in_a_clean_interpreter():
    """The fakes import parts of websockets that the tool would otherwise have to import itself."""
    done = subprocess.run([sys.executable, "-m", "k1c_cli.cli", "--help"], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-300:]
    assert "usage: k1c" in done.stdout


def test_status_line_and_json(printer, run):
    printer.d.update(state=1, printFileName="/store/gcodes/part.gcode", printProgress=30, layer=3, TotalLayer=10)
    code, out, _ = run("status")
    assert code == 0 and "printing part.gcode: 30%, layer 3/10" in out and "error code 0" in out
    code, out, _ = run("status", "--json")
    assert code == 0 and json.loads(out)["printProgress"] == 30
    assert printer.sets == [] and printer.oks > 0


def test_files(printer, run):
    printer.files.append({"name": "heart_beat.gcode", "path": "/x", "file_size": 7, "timeCost": 5})
    code, out, _ = run("files")
    assert code == 0 and "part.gcode 10 bytes" in out and "heart_beat.gcode 7 bytes" in out


@pytest.mark.parametrize("cmd", [("status",), ("files",)])
def test_reading_an_unreachable_printer_is_4(printer, run, monkeypatch, cmd):
    monkeypatch.setattr(module.websockets, "connect", dead)
    code, _, err = run(*cmd)
    assert code == 4 and "cannot reach the printer" in err


# --- check ---

def test_check_reads_the_slice_and_needs_no_address(run, gcode):
    code, out, _ = run("check", gcode())
    r = json.loads(out)
    assert code == 0 and (r["nozzle_C"], r["plate_C"], r["layers"], r["time"]) == ("220", "55", "10", "1h 2m")


@pytest.mark.parametrize("text", [GCODE.replace("\n", "\r\n"), "START_PRINT EXTRUDER_TEMP=300 BED_TEMP=100\n"])
def test_check_accepts(run, gcode, text):
    assert run("check", gcode(text))[0] == 0


@pytest.mark.parametrize("text,word", [
    ("G28\n", "START_PRINT"), ("START_PRINT EXTRUDER_TEMP=220\n", "START_PRINT"),
    ("START_PRINT EXTRUDER_TEMP=301 BED_TEMP=55\n", "out of range"),
    ("START_PRINT EXTRUDER_TEMP=220 BED_TEMP=101\n", "out of range"),
    (b"", "empty"), (b"START_PRINT EXTRUDER_TEMP=220 BED_TEMP=55\n\xff\xfe\n", "UTF-8")])
def test_a_wrong_file_is_refused_by_check_and_upload(printer, run, gcode, text, word):
    path = gcode(text)
    for cmd in ("check", "upload"):
        code, _, err = run(cmd, path)
        assert code == 1 and word in err and "Traceback" not in err
    assert printer.upload.requests == []


OK = "START_PRINT EXTRUDER_TEMP=220 BED_TEMP=55\n"


@pytest.mark.parametrize("text", [
    "; START_PRINT EXTRUDER_TEMP=999 BED_TEMP=999\n" + OK, OK + ";START_PRINT EXTRUDER_TEMP=999\n",
    "START_PRINT EXTRUDER_TEMP=220 BED_TEMP=55 ; EXTRUDER_TEMP=999\n", OK + "START_PRINTER_CHECK\n",
    "START_PRINT EXTRUDER_TEMP=220.0 BED_TEMP=55.5\n"])
def test_check_reads_only_commands(run, gcode, text):
    assert run("check", gcode(text))[0] == 0


@pytest.mark.parametrize("text", [
    OK + "START_PRINT EXTRUDER_TEMP=999 BED_TEMP=55\n", OK + "  start_print extruder_temp=220 bed_temp=999\n",
    OK + "START_PRINT\n", "; " + OK, "START_PRINT EXTRUDER_TEMP=220 EXTRUDER_TEMP=999 BED_TEMP=55\n",
    "START_PRINT EXTRUDER_TEMP=2e3 BED_TEMP=55\n", "START_PRINT EXTRUDER_TEMP=300.5 BED_TEMP=55\n",
    "START_PRINT EXTRUDER_TEMP=220 ; BED_TEMP=55\n"])
def test_check_looks_at_every_start_print_line(run, gcode, text):
    code, _, err = run("check", gcode(text))
    assert code == 1 and "START_PRINT" in err


def test_check_reports_the_hottest_line(run, gcode):
    code, out, _ = run("check", gcode(OK + "START_PRINT EXTRUDER_TEMP=250 BED_TEMP=45\n"))
    r = json.loads(out)
    assert code == 0 and (r["nozzle_C"], r["plate_C"]) == ("250", "55")


def test_upload_that_the_printer_answers_with_an_error_is_3_even_if_listed(printer, run, gcode):
    printer.upload.status, printer.upload.list_even_on_error = 500, True
    code, out, err = run("upload", gcode())
    assert code == 3 and "HTTP 500" in err and "uploaded" not in out


@pytest.mark.parametrize("name", ["absent.gcode", ""])
def test_a_file_that_cannot_be_read_is_refused(run, tmp_path, name):
    code, _, err = run("check", str(tmp_path / name))
    assert code == 1 and "cannot read" in err


# --- upload ---

def test_upload_sends_the_exact_bytes(printer, run, gcode):
    data = GCODE.encode() + b"; a\r\nb\rc\n\n--x\r\n; \xc3\xa9\x00\n\r\n"
    path = gcode(data, folder='a; b, "c" d')
    code, out, _ = run("upload", path)
    assert code == 0 and "uploaded new.gcode" in out and "NOT started" in out
    [request] = printer.upload.requests
    assert request["path"] == "/upload/new.gcode"
    assert request["headers"]["Content-Length"] == str(len(request["body"]))
    assert multipart(request["headers"]["Content-Type"], request["body"]) == ("file", "new.gcode", data)
    assert printer.sets == []


def test_upload_waits_for_the_file_to_be_listed(printer, run, gcode):
    printer.upload.late = 2
    assert run("upload", gcode())[0] == 0


@pytest.mark.parametrize("name", ["a b.gcode", "a;b.gcode", 'a"b.gcode', "a,b.gcode", "part.txt", ".gcode"])
def test_upload_refuses_the_name(printer, run, gcode, name):
    code, _, err = run("upload", gcode(name=name))
    assert code == 1 and "name" in err and printer.upload.requests == []


def test_upload_refuses_a_name_that_is_already_there(printer, run, gcode):
    code, _, err = run("upload", gcode(name="part.gcode"))
    assert code == 1 and "already" in err and printer.upload.requests == []


@pytest.mark.parametrize("knob,value", [("size_delta", -1), ("listed", False), ("status", 500)])
def test_upload_not_confirmed_is_3(printer, run, gcode, knob, value):
    setattr(printer.upload, knob, value)
    code, out, err = run("upload", gcode())
    assert code == 3 and "sent" in err.lower() and "uploaded" not in out


def test_upload_contact_lost_after_sending_is_3(printer, run, gcode, monkeypatch):
    original = http.client.HTTPConnection.getresponse

    def lost(self):
        original(self)
        raise ConnectionResetError("gone")

    monkeypatch.setattr(http.client.HTTPConnection, "getresponse", lost)
    code, _, err = run("upload", gcode())
    assert code == 3 and "sent" in err.lower() and len(printer.upload.requests) == 1


def test_contact_lost_while_waiting_for_the_listing_is_3(printer, run, gcode, monkeypatch):
    real = module.files

    def files(host):
        if printer.upload.requests:
            raise module.Unreachable("off")
        return real(host)

    monkeypatch.setattr(module, "files", files)
    code, _, err = run("upload", gcode())
    assert code == 3 and "sent" in err.lower()


def test_upload_that_cannot_connect_is_4(printer, run, gcode, monkeypatch):
    with socket.socket() as nobody:  # bound and not listening: refused, and nobody else can take the port
        nobody.bind(("127.0.0.1", 0))
        monkeypatch.setattr(module, "HTTP_PORT", nobody.getsockname()[1])
        code, _, err = run("upload", gcode())
    assert code == 4 and "cannot reach the printer" in err


# --- watch ---

def test_watch_says_it_only_reads_and_reports_the_end(printer, run, clock):
    printer.d.update(state=1, printProgress=30)
    printer.script = [{}, {}, {"state": 2, "printProgress": 100}]
    code, out, _ = run("watch", "--minutes", "0.05")
    assert code == 0 and "only reads" in out.splitlines()[0]
    assert "30%" in out and "JOB ENDED as finished" in out and printer.sets == []


def test_watch_started_on_a_paused_job_reports_its_end(printer, run, clock):
    printer.d["state"] = 5
    printer.script = [{}, {}, {"state": 4}]
    code, out, _ = run("watch", "--minutes", "0.02")
    assert code == 0 and "JOB ENDED as stopped" in out


def test_watch_time_over_is_5(printer, run, clock):
    printer.d["state"] = 1
    code, out, _ = run("watch", "--minutes", "0.005")
    assert code == 5 and "WATCH TIME OVER" in out


def test_watch_without_contact_says_so_and_is_5(printer, run, monkeypatch, clock):
    monkeypatch.setattr(module.websockets, "connect", dead)
    code, out, _ = run("watch", "--minutes", "0.005")
    assert code == 5 and "NO CONTACT" in out and "never reached" in out


@pytest.fixture
def short_waits(monkeypatch):
    monkeypatch.setattr(module, "START_GRACE", 0.15)
    monkeypatch.setattr(module, "NO_CONTACT_REPEAT", 0.15)


@pytest.mark.parametrize("state,name", [(0, "idle"), (2, "finished"), (3, "failed"), (4, "stopped")])
def test_watch_says_when_no_job_is_running(printer, run, short_waits, clock, state, name):
    printer.d["state"] = state
    began = clock.now
    code, out, _ = run("watch", "--minutes", "0.05")
    assert code == 0 and f"no job is running: {name}" in out and "JOB ENDED" not in out
    assert clock.now - began >= 0.15, "a start just pressed was given no time to show"


def test_watch_waits_for_a_start_that_is_slow_to_show(printer, run, short_waits, clock):
    printer.d["state"] = 2
    printer.script = [{}, {}, {"state": 1}, {}, {"state": 4}]
    code, out, _ = run("watch", "--minutes", "0.05")
    assert code == 0 and "JOB ENDED as stopped" in out and "no job is running" not in out


@pytest.mark.parametrize("first", [42, "busy"])
def test_watch_says_no_job_also_after_an_unclear_first_reading(printer, run, short_waits, first, clock):
    printer.d["state"] = first
    printer.script = [{}, {"state": 0}]
    code, out, _ = run("watch", "--minutes", "0.02")
    assert code == 0 and "no job is running: idle" in out


def test_the_wait_for_a_start_is_a_minute():
    assert module.START_GRACE == 60 and module.NO_CONTACT_REPEAT == 300


def test_watch_shorter_than_the_wait_does_not_claim_a_job(printer, run, monkeypatch, clock):
    monkeypatch.setattr(module, "START_GRACE", 30)
    printer.d["state"] = 2
    code, out, _ = run("watch", "--minutes", "0.005")
    assert code == 5 and "no job is running: finished" in out
    assert "may still be running" not in out and "JOB ENDED" not in out


def test_watch_counts_cancelling_as_a_job(printer, run, short_waits, clock):
    printer.d["state"] = 7
    printer.script = [{}, {}, {"state": 4}]
    code, out, _ = run("watch", "--minutes", "0.02")
    assert code == 0 and "JOB ENDED as stopped" in out


def test_watch_does_not_show_an_old_reading_as_current(printer, run, short_waits, clock):
    printer.d.update(state=1, printFileName="part.gcode")
    printer.on_get = lambda n: setattr(printer, "dead", True) if n == 1 else None
    code, out, _ = run("watch", "--minutes", "0.012")
    assert code == 5 and "may still be running" not in out
    last = out.strip().splitlines()[-1]
    assert "WATCH TIME OVER" in last and "no contact" in last and re.search(r"last seen at \d\d:\d\d:\d\d: printing", last)
    assert out.count("NO CONTACT") >= 2, "the warning is not repeated"


def test_watch_does_not_repeat_no_contact_at_every_try(printer, run, monkeypatch, clock):
    monkeypatch.setattr(module.websockets, "connect", dead)
    assert run("watch", "--minutes", "0.005")[1].count("NO CONTACT") == 1


def test_watch_speaks_again_when_contact_returns(printer, run, short_waits, clock):
    printer.d["state"] = 1
    printer.cut_reads = []
    printer.on_get = lambda n: printer.cut_reads.extend([None] * 4) if n == 1 else None
    out = run("watch", "--minutes", "0.01")[1]
    assert out.index("NO CONTACT") < out.rindex("printing")


@pytest.mark.parametrize("reading,part", [
    ({"nozzleTemp": 240, "targetNozzleTemp": 220}, "nozzle"), ({"nozzleTemp": 311, "targetNozzleTemp": 0}, "nozzle"),
    ({"bedTemp0": 111, "targetBedTemp0": 0}, "plate"), ({"nozzleTemp": 340, "bedTemp0": 140}, "nozzle and plate")])
def test_watch_says_too_hot_and_names_the_part(printer, run, reading, part, clock):
    printer.d.update(state=1, **reading)
    assert f"TOO HOT ({part})" in milestones(run("watch", "--minutes", "0.005")[1])


@pytest.mark.parametrize("reading", [{"nozzleTemp": 310, "targetNozzleTemp": 300}, {"bedTemp0": 110},
                                     {"nozzleTemp": 200, "targetNozzleTemp": 0}])
def test_watch_does_not_cry_too_hot(printer, run, reading, clock):
    printer.d.update(state=1, **reading)
    assert "TOO HOT" not in run("watch", "--minutes", "0.005")[1]


def happening(lines):
    """The lines watch prints as things happen: not its closing line, not the ones about contact or no job."""
    other = ("WATCH TIME OVER", "NO CONTACT", "no job is running")
    return [x for x in lines if " | error code " in x and not any(w in x for w in other)]


def milestones(out):
    return "\n".join(happening(out.splitlines()))


def test_watch_reports_it_getting_too_hot_during_a_job(printer, run, clock):
    printer.d["state"] = 1
    printer.script = [{}, {}, {"bedTemp0": 140}]
    assert "TOO HOT (plate)" in milestones(run("watch", "--minutes", "0.005")[1])


def test_watch_reports_a_new_error_code(printer, run, clock):
    printer.d["state"] = 1
    printer.script = [{}, {}, {"err": {"errcode": 2564}}]
    assert "error code 2564" in milestones(run("watch", "--minutes", "0.005")[1])


def test_watch_prints_a_line_when_the_filament_reading_changes(printer, run, clock):
    printer.d["state"] = 1
    printer.script = [{}, {}, {"materialDetector1": 1}, {}, {"materialDetector1": ""}, {}, {"materialDetector1": "0"}, {},
                      {"materialDetector1": 0}]
    out = run("watch", "--minutes", "0.01")[1]
    assert [x.rsplit(" | ", 1)[1] for x in happening(out.splitlines())] == [
        "error code 0", "NO FILAMENT", "filament ?", "error code 0"]
    assert "materialDetector1" not in out


def test_watch_runs_90_minutes_unless_told():
    from k1c_cli.cli import parser
    assert parser().parse_args(["watch"]).minutes == 90


# --- a number the printer did not send is "?", never 0 ---

NUMBERS = ("nozzleTemp", "targetNozzleTemp", "bedTemp0", "targetBedTemp0", "printProgress", "layer", "TotalLayer",
           "printLeftTime")


@pytest.mark.parametrize("value", ["absent", None, "", "x", "nan", True])
def test_an_unknown_number_is_shown_as_a_question_mark(printer, run, value):
    printer.d.update(state=1, printFileName="part.gcode")
    for key in NUMBERS:
        if value == "absent":
            del printer.d[key]
        else:
            printer.d[key] = value
    code, out, _ = run("status")
    assert code == 0 and out == ("printing part.gcode: ?%, layer ?/?, about ? min left | "
                                 "nozzle ? (target ?) C, plate ? (target ?) C | error code 0\n")


def test_a_real_zero_stays_zero(printer, run):
    printer.d.update(state=1, printFileName="part.gcode")
    for key in NUMBERS:
        printer.d[key] = 0
    assert run("status")[1] == ("printing part.gcode: 0%, layer 0/0, about 0 min left | "
                                "nozzle 0 (target 0) C, plate 0 (target 0) C | error code 0\n")


# --- watch, on a clock that only moves when watch sleeps ---

GOOD = {"state": 1, "err": 0, "nozzleTemp": 220, "targetNozzleTemp": 220, "bedTemp0": 55, "targetBedTemp0": 55,
        "printFileName": "part.gcode", "printProgress": 10, "layer": 2, "TotalLayer": 9, "printLeftTime": 600,
        "materialDetector1": 0}


def watched(monkeypatch, *readings):
    """Run watch over these reads, 5 s apart; None is a read that fails. Returns the lines after the first."""
    left = list(readings)

    def read(host):
        reading = left.pop(0)
        if reading is None:
            raise module.Unreachable("off")
        return dict(reading)

    monkeypatch.setattr(module, "read", read)
    monkeypatch.setattr(module, "time", Clock())
    lines = []
    assert module.watch("192.0.2.10", (5 * len(readings) - 1) / 60, lines.append) == 5
    assert left == []
    return lines[1:]


def count(lines, word):
    return sum(word in x for x in lines)


def test_misses_with_good_readings_between_are_not_lost_contact(monkeypatch):
    lines = watched(monkeypatch, GOOD, None, GOOD, None, GOOD, None, GOOD)
    assert count(lines, "NO CONTACT") == 0 and "may still be running" in lines[-1]


def test_a_second_loss_of_contact_is_said_at_once(monkeypatch):
    lines = watched(monkeypatch, GOOD, None, None, None, GOOD, None, None, None, GOOD)
    assert count(lines, "NO CONTACT") == 2


def test_contact_coming_back_is_shown_also_when_nothing_changed(monkeypatch):
    lines = watched(monkeypatch, GOOD, None, None, None, GOOD)
    assert len(happening(lines)) == 2 and happening(lines)[-1] == lines[-2]


@pytest.mark.parametrize("misses", [1, 2])
def test_an_end_right_after_a_miss_does_not_show_the_old_reading_as_current(monkeypatch, misses):
    lines = watched(monkeypatch, GOOD, *[None] * misses)
    assert "no contact with the printer now; last seen at" in lines[-1] and "may still be running" not in lines[-1]


@pytest.mark.parametrize("key,shown", [("nozzleTemp", "nozzle ? (target"), ("bedTemp0", "plate ? (target")])
def test_watch_says_when_a_temperature_becomes_unknown_and_known_again(monkeypatch, key, shown):
    cold = dict(GOOD, nozzleTemp=25, targetNozzleTemp=0)  # nothing else in the line's key changes with it
    unknown = dict(cold, **{key: ""})
    lines = watched(monkeypatch, cold, cold, unknown, unknown, cold, cold)
    said = happening(lines)
    assert len(said) == 3 and shown in said[1] and "?" not in said[0] + said[2]


# --- 6 (pausing) and 8 (resuming) are part of a job ---

BETWEEN = [(6, "pausing"), (8, "resuming")]


@pytest.mark.parametrize("state,name", BETWEEN)
def test_the_line_shows_the_job_while_pausing_or_resuming(printer, run, state, name):
    printer.d.update(state=state, printFileName="part.gcode", printProgress=30, layer=3, TotalLayer=10, printLeftTime=600)
    assert run("status")[1].startswith(f"{name} part.gcode: 30%, layer 3/10, about 10 min left | ")


@pytest.mark.parametrize("state", [6, 8])
def test_watch_first_seen_pausing_or_resuming_reports_the_end(printer, run, short_waits, state, clock):
    printer.d["state"] = state
    printer.script = [{}, {"state": 4}]
    code, out, _ = run("watch", "--minutes", "0.02")
    assert code == 0 and "JOB ENDED as stopped" in out and "no job is running" not in out


# --- the filament sensor: 0 = filament, 1 = none, anything else = unknown ---

UNKNOWN_FILAMENT = ["absent", None, "", "x", 2, -1, 0.5, True, False]


def set_filament(printer, value):
    if value == "absent":
        del printer.d["materialDetector1"]
    else:
        printer.d["materialDetector1"] = value


@pytest.mark.parametrize("value,end", [(0, "error code 0"), ("0", "error code 0"), (1, "NO FILAMENT"), ("1", "NO FILAMENT"),
                                       *[(v, "filament ?") for v in UNKNOWN_FILAMENT]])
def test_the_line_says_when_there_is_no_filament_or_no_reading(printer, run, value, end):
    set_filament(printer, value)
    code, out, _ = run("status")
    assert code == 0 and out.rstrip("\n").rsplit(" | ", 1)[1] == end


def test_a_reading_that_comes_in_a_later_message_is_waited_for(printer, run):
    printer.d.update(state=5, materialDetector1=1)
    printer.held = ("materialDetector1",)
    assert run("status")[1].endswith(" | NO FILAMENT\n")


def test_watch_shows_no_filament_that_comes_after_the_pause(printer, run, clock):
    """The order in the published capture: state 5 first, the 1 in the next message."""
    printer.d["state"] = 1
    printer.script = [{}, {"state": 5}, {"materialDetector1": 1}]
    lines = happening(run("watch", "--minutes", "0.005")[1].splitlines())
    assert len(lines) == 3 and "paused" in lines[1] and "NO FILAMENT" not in lines[1]
    assert "paused" in lines[2] and lines[2].endswith(" | NO FILAMENT")
