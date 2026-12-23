"""status, files, check, upload and watch, against a fake printer."""
import http.client
import json
import subprocess
import sys

import pytest

from conftest import GCODE, ROOT, multipart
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
    printer.upload.server.shutdown()
    printer.upload.server.server_close()
    code, _, err = run("upload", gcode())
    assert code == 4 and "cannot reach the printer" in err


# --- watch ---

def test_watch_says_it_only_reads_and_reports_the_end(printer, run):
    printer.d.update(state=1, printProgress=30)
    printer.script = [{}, {}, {"state": 2, "printProgress": 100}]
    code, out, _ = run("watch", "--minutes", "0.05")
    assert code == 0 and "only reads" in out.splitlines()[0]
    assert "30%" in out and "JOB ENDED as finished" in out and printer.sets == []


def test_watch_started_on_a_paused_job_reports_its_end(printer, run):
    printer.d["state"] = 5
    printer.script = [{}, {}, {"state": 4}]
    code, out, _ = run("watch", "--minutes", "0.02")
    assert code == 0 and "JOB ENDED as stopped" in out


def test_watch_time_over_is_5(printer, run):
    printer.d["state"] = 1
    code, out, _ = run("watch", "--minutes", "0.005")
    assert code == 5 and "WATCH TIME OVER" in out


def test_watch_without_contact_says_so_and_is_5(printer, run, monkeypatch):
    monkeypatch.setattr(module.websockets, "connect", dead)
    code, out, _ = run("watch", "--minutes", "0.005")
    assert code == 5 and "NO CONTACT" in out and "never reached" in out


def test_watch_runs_90_minutes_unless_told():
    from k1c_cli.cli import parser
    assert parser().parse_args(["watch"]).minutes == 90
