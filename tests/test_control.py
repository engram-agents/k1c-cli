"""start, pause, resume, stop, the action log and the exit codes, against a fake printer."""
import json
import os
import sys
import time

import pytest

from conftest import Clock
from k1c_cli import printer as module

REAL_CONFIRM = dict(module.CONFIRM_SECONDS)  # read before any test shortens it

ALL_CONTROL = [("start", 0), ("pause", 1), ("resume", 5), ("stop", 1)]


def argv(cmd, *extra):
    return (cmd, "part.gcode", *extra) if cmd == "start" else (cmd, *extra)


def rows(path):
    assert path.exists(), "no row was written to the action log"
    return [json.loads(x) for x in path.read_text().splitlines()]


def test_start_sends_the_listed_path_and_logs_who_said_yes(printer, run):
    code, out, _ = run("start", "part.gcode", "--yes-from", "Alex")
    assert code == 0 and "started" in out
    assert printer.sets == [{"opGcodeFile": "printprt:/store/gcodes/part.gcode", "enableSelfTest": 0}]
    [row] = rows(printer.log)
    assert (row["action"], row["yes_from"], row["detail"]) == ("start", "Alex", "part.gcode")


def test_self_test_is_passed_on(printer, run):
    assert run("start", "part.gcode", "--yes-from", "Alex", "--self-test")[0] == 0
    assert printer.sets[0]["enableSelfTest"] == 1


@pytest.mark.parametrize("args", [("start", "part.gcode"), ("start", "part.gcode", "--yes-from"), ("pause",), ("resume",),
                                  ("stop",), ("stop", "--yes-from", "Alex", "--emergency", "x"), ("heat",), ()])
def test_usage_errors_exit_2_and_send_nothing(printer, run, args):
    assert run(*args)[0] == 2
    assert printer.sets == []


@pytest.mark.parametrize("args", [("start", "part.gcode", "--yes-from", " "), ("pause", "--yes-from", ""),
                                  ("resume", "--yes-from", " ")])
def test_a_blank_name_or_reason_is_refused(printer, run, args):
    printer.d["state"] = {"pause": 1, "resume": 5, "stop": 1}.get(args[0], 0)
    code, _, err = run(*args)
    assert code == 1 and "empty" in err and printer.sets == []


def test_start_of_a_file_the_printer_does_not_have(printer, run):
    code, _, err = run("start", "other.gcode", "--yes-from", "Alex")
    assert code == 1 and "not on the printer" in err and printer.sets == []


@pytest.mark.parametrize("state,err", [(1, 0), (5, 0), (9, 0), (7, 0), (3, 0), (0, 2564)])
def test_start_refused_when_busy_or_in_error(printer, run, state, err):
    printer.d.update(state=state, err={"errcode": err})
    assert run("start", "part.gcode", "--yes-from", "Alex")[0] == 1
    assert printer.sets == [] and not printer.log.exists()


@pytest.mark.parametrize("state", [0, 2, 4])
def test_start_allowed_when_idle_finished_or_stopped(printer, run, state):
    printer.d["state"] = state
    assert run("start", "part.gcode", "--yes-from", "Alex")[0] == 0


@pytest.mark.parametrize("cmd,state,sent,end", [
    ("pause", 1, {"pause": 1}, 5), ("resume", 5, {"pause": 0}, 1), ("stop", 1, {"stop": 1}, 4),
    ("stop", 5, {"stop": 1}, 4), ("stop", 9, {"stop": 1}, 4)])
def test_control(printer, run, cmd, state, sent, end):
    printer.d["state"] = state
    code, out, _ = run(cmd, "--yes-from", "Alex")
    assert code == 0 and f"{cmd} confirmed" in out
    assert printer.sets == [sent] and printer.d["state"] == end
    assert rows(printer.log)[0]["action"] == cmd


@pytest.mark.parametrize("cmd,state", [("pause", 0), ("pause", 5), ("resume", 1), ("stop", 0), ("stop", 2), ("stop", 4)])
def test_control_refused_in_the_wrong_state(printer, run, cmd, state):
    printer.d["state"] = state
    code, _, err = run(cmd, "--yes-from", "Alex")
    assert code == 1 and f"nothing to {cmd}" in err and printer.sets == []


# --- a stop is not refused because the state is unfamiliar ---

WHO = [("--yes-from", "Alex"), ("--emergency", "nozzle far too hot")]
SENT = ("the stop was sent; the printer says no job is running now. "
        "A stop does not cool a printer without a job. ")


@pytest.mark.parametrize("who", WHO)
@pytest.mark.parametrize("state", [3, 6, 7, 8, 42, -1, 2.5])
def test_stop_is_sent_in_every_other_state(printer, run, state, who):
    printer.d["state"] = state
    code, out, _ = run("stop", *who)
    # 6, 7 and 8 are a job; 2.5 is not a whole number, so it counts as unreadable
    said = "stop confirmed" if state in (6, 7, 8) and who[0] == "--yes-from" else SENT
    assert code == 0 and said in out and printer.sets == [{"stop": 1}]


@pytest.mark.parametrize("state", ["missing", "busy", None, False, "nan", [1]])
def test_stop_is_sent_with_a_warning_when_the_state_is_unreadable(printer, run, state):
    if state == "missing":
        printer.stateless = True
        printer.on_set = lambda: setattr(printer, "stateless", False)
    else:
        printer.d["state"] = state
    code, out, err = run("stop", "--yes-from", "Alex")
    assert code == 0 and SENT in out and "confirmed" not in out and printer.sets == [{"stop": 1}]
    assert "WARNING" in err and "state was unreadable" in err


@pytest.mark.parametrize("state", [3, 7, 42])
def test_no_warning_about_a_state_that_can_be_read(printer, run, state):
    printer.d["state"] = state
    assert "WARNING" not in run("stop", "--yes-from", "Alex")[2]


@pytest.mark.parametrize("after", ["missing", "busy", False, 4.5, 42])
def test_stop_is_confirmed_only_by_reading_0_or_4(printer, run, after):
    printer.d["state"], printer.deaf = 1, True

    def change():
        if after == "missing":
            printer.stateless = True
        else:
            printer.d["state"] = after

    printer.on_set = change
    code, out, err = run("stop", "--yes-from", "Alex")
    assert code == 3 and "WAS SENT" in err and "confirmed" not in out


@pytest.mark.parametrize("state", [0, 2, 4, "2"])
def test_nothing_to_stop(printer, run, state):
    printer.d["state"] = state
    code, _, err = run("stop", "--yes-from", "Alex")
    assert code == 1 and "nothing to stop" in err and printer.sets == []
    assert "nozzle" not in err and "error code" not in err, "only the state was waited for"


def test_stop_logs_an_empty_detail_when_the_file_name_is_missing(printer, run):
    printer.d["state"] = 3
    del printer.d["printFileName"]
    assert run("stop", "--yes-from", "Alex")[0] == 0
    assert rows(printer.log)[0]["detail"] == ""


@pytest.mark.parametrize("state", [3, 7, 42, "busy", None, False, "missing"])
@pytest.mark.parametrize("cmd", ["start", "pause", "resume"])
def test_the_others_still_refuse_an_unknown_or_missing_state(printer, run, cmd, state):
    if state == "missing":
        printer.stateless = True
    else:
        printer.d["state"] = state
    assert run(*argv(cmd, "--yes-from", "Alex"))[0] == 1
    assert printer.sets == []


def test_emergency_stop_needs_no_name_but_logs_the_reason(printer, run):
    printer.d["state"] = 1
    assert run("stop", "--emergency", "nozzle too hot")[0] == 0
    assert rows(printer.log)[0]["yes_from"] == "EMERGENCY: nozzle too hot"


# --- nothing is called done without reading it back ---

@pytest.mark.parametrize("cmd,state", ALL_CONTROL)
def test_a_command_the_printer_ignores_is_never_called_done(printer, run, cmd, state):
    printer.d["state"], printer.deaf = state, True
    code, out, err = run(*argv(cmd, "--yes-from", "Alex"))
    assert code == 3 and "WAS SENT" in err and "did not confirm" in err
    assert "confirmed" not in out and "started" not in out


@pytest.mark.parametrize("cmd,before,between,after", [("pause", 1, 6, 5), ("resume", 5, 8, 1)])
def test_a_slow_change_of_state_is_still_confirmed(printer, run, monkeypatch, cmd, before, between, after):
    clock, sent_at = Clock(), []
    monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(module, "CONFIRM_SECONDS", REAL_CONFIRM)
    monkeypatch.setattr(module, "CONFIRM_POLL", 2)
    printer.d["state"], printer.deaf = before, True
    printer.on_set = lambda: (sent_at.append(clock.now), printer.d.update(state=between))

    def arrive(n):
        if sent_at and clock.now - sent_at[0] >= 75:  # longer than the old limit of 60 s
            printer.d["state"] = after

    printer.on_get = arrive
    code, out, _ = run(cmd, "--yes-from", "Alex")
    assert code == 0 and f"{cmd} confirmed" in out


@pytest.mark.parametrize("state", [6, 8])
@pytest.mark.parametrize("cmd", ["start", "pause", "resume"])
def test_nothing_else_is_sent_while_pausing_or_resuming(printer, run, cmd, state):
    printer.d["state"] = state
    assert run(*argv(cmd, "--yes-from", "Alex"))[0] == 1
    assert printer.sets == [] and not printer.log.exists()


def test_the_wait_for_confirmation_is_the_documented_one():
    assert module.CONFIRM_SECONDS == {"start": 40, "pause": 120, "resume": 120, "stop": 90}


@pytest.mark.parametrize("cmd,state", ALL_CONTROL)
def test_contact_lost_after_sending_is_3_and_says_it_was_sent(printer, run, cmd, state):
    printer.d["state"], printer.die_on_set = state, True
    code, out, err = run(*argv(cmd, "--yes-from", "Alex"))
    assert code == 3 and "WAS SENT" in err and "contact" in err
    assert len(printer.sets) == 1 and "confirmed" not in out


def test_a_short_loss_of_contact_after_sending_is_retried(printer, run):
    printer.d["state"], printer.drop_reads = 1, 2
    code, out, _ = run("pause", "--yes-from", "Alex")
    assert code == 0 and "pause confirmed" in out and len(printer.sets) == 1


def test_no_state_in_the_read_back_is_3(printer, run):
    printer.d["state"] = 1
    printer.on_set = lambda: setattr(printer, "stateless", True)
    code, _, err = run("pause", "--yes-from", "Alex")
    assert code == 3 and "WAS SENT" in err


def test_ctrl_c_while_waiting_for_confirmation_is_3(printer, run, monkeypatch):
    printer.d["state"] = 1
    real = module.read

    def read(host):
        if printer.sets:
            raise KeyboardInterrupt
        return real(host)

    monkeypatch.setattr(module, "read", read)
    code, _, err = run("pause", "--yes-from", "Alex")
    assert code == 3 and "WAS SENT" in err


def test_a_broken_output_after_a_command_is_not_reported_as_unreachable(printer, run, monkeypatch):
    printer.d["state"] = 1

    class Closed:
        def write(self, *_):
            raise BrokenPipeError

        flush = write

    monkeypatch.setattr(sys, "stdout", Closed())
    assert run("pause", "--yes-from", "Alex")[0] == 0


@pytest.mark.parametrize("cmd,state", ALL_CONTROL)
def test_printer_unreachable_before_sending_is_4(printer, run, monkeypatch, cmd, state):
    def dead(*a, **k):
        raise OSError("off")

    monkeypatch.setattr(module.websockets, "connect", dead)
    code, _, err = run(*argv(cmd, "--yes-from", "Alex"))
    assert code == 4 and "cannot reach the printer" in err and printer.sets == []


@pytest.mark.parametrize("cmd,state,reads", [("start", 0, 2), ("pause", 1, 1)])
def test_no_connection_for_the_command_itself_is_4(printer, run, monkeypatch, cmd, state, reads):
    printer.d["state"] = state
    real, calls = module.websockets.connect, []

    def connect(*a, **k):
        calls.append(1)
        if len(calls) > reads:
            raise OSError("off")
        return real(*a, **k)

    monkeypatch.setattr(module.websockets, "connect", connect)
    assert run(*argv(cmd, "--yes-from", "Alex"))[0] == 4
    assert printer.sets == []


def test_a_printer_that_sends_no_state_is_refused(printer, run):
    printer.stateless = True
    code, _, err = run("pause", "--yes-from", "Alex")
    assert code == 1 and "no state" in err and printer.sets == []


# --- the action log ---

@pytest.mark.parametrize("cmd,state", ALL_CONTROL)
def test_the_row_is_written_before_the_command_is_sent(printer, run, cmd, state):
    printer.d["state"] = state
    seen = []
    printer.on_set = lambda: seen.append(printer.log.read_text() if printer.log.exists() else "")
    assert run(*argv(cmd, "--yes-from", "Alex"))[0] == 0
    assert json.loads(seen[0])["action"] == cmd


@pytest.mark.parametrize("cmd,state", [("start", 0), ("pause", 1), ("resume", 5)])
def test_no_log_no_command(printer, run, monkeypatch, tmp_path, cmd, state):
    printer.d["state"] = state
    monkeypatch.setenv("K1C_LOG", str(tmp_path))  # a folder cannot be appended to
    code, _, err = run(*argv(cmd, "--yes-from", "Alex"))
    assert code == 1 and "log" in err and printer.sets == []


@pytest.mark.parametrize("who", [("--yes-from", "Alex"), ("--emergency", "nozzle far too hot")])
def test_stop_is_sent_even_when_the_log_cannot_be_written(printer, run, monkeypatch, tmp_path, who):
    printer.d["state"] = 1
    monkeypatch.setenv("K1C_LOG", str(tmp_path))
    code, out, err = run("stop", *who)
    said = SENT if who[0] == "--emergency" else "stop confirmed"
    assert code == 0 and said in out and printer.sets == [{"stop": 1}]
    assert "WARNING" in err and "log" in err


def test_stop_is_sent_when_even_the_warning_cannot_be_printed(printer, run, monkeypatch, tmp_path):
    printer.d["state"] = 1
    monkeypatch.setenv("K1C_LOG", str(tmp_path))

    class Full:
        def write(self, *_):
            raise OSError(28, "No space left on device")

        flush = write

    monkeypatch.setattr(sys, "stderr", Full())
    assert run("stop", "--emergency", "nozzle far too hot")[0] == 0
    assert printer.sets == [{"stop": 1}]


@pytest.mark.parametrize("state_home,expected", [("state", "state/k1c/actions.jsonl"),
                                                 ("", "userdir/.local/state/k1c/actions.jsonl"),
                                                 (None, "userdir/.local/state/k1c/actions.jsonl")])
def test_where_the_log_goes_and_that_the_folder_is_made(printer, run, monkeypatch, tmp_path, state_home, expected):
    monkeypatch.delenv("K1C_LOG")
    if state_home is not None:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / state_home) if state_home else "")
    assert run("start", "part.gcode", "--yes-from", "Alex")[0] == 0
    assert rows(tmp_path / expected)[0]["yes_from"] == "Alex"


def test_the_log_is_appended_to(printer, run):
    printer.log.write_text('{"old": 1}\n')
    assert run("start", "part.gcode", "--yes-from", "Alex")[0] == 0
    assert len(rows(printer.log)) == 2


def test_help_says_the_name_is_a_declaration_only(run):
    code, out, _ = run("--help")
    assert code == 0 and "not a security control" in " ".join(out.split())


# --- a stop goes out whatever goes wrong with the read before it ---

@pytest.mark.parametrize("cut", [
    [None], [{"nozzleTemp": "25.0"}], [{"state": 1}], [{"state": "busy"}]], ids=["nothing", "no-state", "state-1", "bad-state"])
def test_stop_goes_out_when_the_read_is_cut_off(printer, run, cut):
    printer.d["state"], printer.cut_reads = 1, list(cut)
    code, out, err = run("stop", "--yes-from", "Alex")
    seen = cut == [{"state": 1}]
    assert code == 0 and ("stop confirmed" if seen else SENT) in out and printer.sets == [{"stop": 1}]
    assert ("state was unreadable" in err) != seen


def test_a_state_that_arrived_before_contact_broke_counts(printer, run):
    printer.cut_reads = [{"state": 0}]
    code, _, err = run("stop", "--yes-from", "Alex")
    assert code == 1 and "nothing to stop" in err and printer.sets == []


@pytest.mark.parametrize("state,expected", [(1, 0), (0, 1)])
def test_a_heartbeat_that_cannot_be_answered_does_not_lose_the_state(printer, run, monkeypatch, state, expected):
    """The connection is closing: the reply to the heartbeat fails, but the state is already on its way."""
    printer.d["state"] = state
    real, first = module.websockets.connect, []

    class Closing:
        def __init__(self, *a, **k):
            self.inner = real(*a, **k)

        async def __aenter__(self):
            socket = await self.inner.__aenter__()
            if not first:
                first.append(1)
                send = socket.send

                async def refuse_ok(message):
                    if message == "ok":
                        raise OSError("closing")
                    await send(message)

                socket.send = refuse_ok
            return socket

        async def __aexit__(self, *a):
            return await self.inner.__aexit__(*a)

    monkeypatch.setattr(module.websockets, "connect", Closing)
    code, _, err = run("stop", "--yes-from", "Alex")
    assert code == expected and "unreadable" not in err and len(printer.sets) == 1 - expected


@pytest.mark.parametrize("error", [OSError("off"), RuntimeError("anything")])
def test_stop_goes_out_when_the_read_fails_in_any_way(printer, run, monkeypatch, error):
    printer.d["state"] = 1
    real, calls = module.websockets.connect, []

    def connect(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise error
        return real(*a, **k)

    monkeypatch.setattr(module.websockets, "connect", connect)
    try:
        code, out, err = run("stop", "--yes-from", "Alex")
    except RuntimeError:
        code, err = "crashed", ""
    assert code == 0 and printer.sets == [{"stop": 1}] and "state was unreadable" in err


def test_stop_waits_for_the_state_and_nothing_else(printer, run, monkeypatch):
    monkeypatch.setattr(module, "READ_SECONDS", 3.0)
    printer.d["state"] = 1
    full = dict(printer.d)
    for key in ("err", "nozzleTemp", "bedTemp0", "printFileName", "materialDetector1"):
        del printer.d[key]
    took = []
    printer.on_set = lambda: (took.append(time.monotonic() - began), printer.d.update({**full, "state": 1}))
    began = time.monotonic()
    assert run("stop", "--yes-from", "Alex")[0] == 0
    assert took[0] < 2, "the stop waited for fields it does not need"


def test_emergency_stop_does_not_read_first(printer, run):
    printer.d["state"] = 1
    before = []
    printer.on_set = lambda: before.append(list(printer.gets))
    code, out, err = run("stop", "--emergency", "nozzle far too hot")
    assert code == 0 and SENT in out and before == [[]] and "WARNING" not in err


@pytest.mark.parametrize("state", [0, 4])
def test_emergency_stop_is_sent_even_when_nothing_seems_to_run(printer, run, state):
    printer.d["state"], printer.deaf = state, True
    assert run("stop", "--emergency", "nozzle far too hot")[0] == 0
    assert printer.sets == [{"stop": 1}]


@pytest.mark.parametrize("reason", ["", "  "])
def test_a_blank_emergency_reason_warns_and_still_stops(printer, run, reason):
    printer.d["state"] = 1
    code, _, err = run("stop", "--emergency", reason)
    assert code == 0 and printer.sets == [{"stop": 1}] and "WARNING" in err and "no reason" in err
    assert rows(printer.log)[0]["yes_from"] == "EMERGENCY: no reason given"


@pytest.mark.parametrize("name", ["", "   "])
def test_a_stop_with_a_blank_name_warns_and_is_sent(printer, run, name):
    printer.d["state"] = 1
    code, out, err = run("stop", "--yes-from", name)
    assert code == 0 and "stop confirmed" in out and printer.sets == [{"stop": 1}]
    assert "WARNING" in err and "no name" in err
    assert rows(printer.log)[0]["yes_from"] == "no name given"


def test_a_stop_with_a_blank_name_still_reads_first(printer, run):
    code, _, err = run("stop", "--yes-from", "")
    assert code == 1 and "nothing to stop" in err and printer.sets == [] and not printer.log.exists()


@pytest.mark.parametrize("after", [0, 4])
@pytest.mark.parametrize("before,who", [(0, WHO[1]), (1, WHO[1]), ("busy", WHO[0]), (3, WHO[0]), (-1, WHO[0]),
                                        (42, WHO[0])])
def test_without_a_job_seen_first_a_stop_is_not_called_confirmed(printer, run, before, who, after):
    printer.d["state"], printer.deaf = before, True
    printer.on_set = lambda: printer.d.update(state=after)
    code, out, _ = run("stop", *who)
    assert code == 0 and out.startswith(SENT) and "confirmed" not in out and "nozzle" in out


@pytest.mark.parametrize("before", [1, 5, 6, 7, 8, 9])
def test_a_job_seen_first_and_then_gone_is_confirmed(printer, run, before):
    printer.d["state"] = before
    code, out, _ = run("stop", "--yes-from", "Alex")
    assert code == 0 and out.startswith("stop confirmed. ")


@pytest.mark.parametrize("who", WHO)
def test_a_stop_that_finds_the_job_finished_is_not_called_confirmed(printer, run, who):
    printer.d["state"], printer.deaf = 1, True
    printer.on_set = lambda: printer.d.update(state=2)
    code, out, _ = run("stop", *who)
    assert code == 0 and "the stop was sent" in out and "already finished" in out and "confirmed" not in out


def fail_connections(monkeypatch, which):
    real, calls = module.websockets.connect, []

    def connect(*a, **k):
        calls.append(1)
        if which(len(calls)):
            raise OSError("off")
        return real(*a, **k)

    monkeypatch.setattr(module.websockets, "connect", connect)
    return calls


@pytest.mark.parametrize("who,failing", [(WHO[0], 2), (WHO[1], 1)])
def test_the_send_of_a_stop_is_tried_once_more(printer, run, monkeypatch, who, failing):
    printer.d["state"] = 1
    fail_connections(monkeypatch, lambda n: n == failing)
    code, out, _ = run("stop", *who)
    said = SENT if who[0] == "--emergency" else "stop confirmed"
    assert code == 0 and said in out and printer.sets == [{"stop": 1}]


@pytest.mark.parametrize("who,connections", [(WHO[0], 3), (WHO[1], 2)])
def test_two_failed_sends_are_4(printer, run, monkeypatch, who, connections):
    calls = fail_connections(monkeypatch, lambda n: True)
    code, _, err = run("stop", *who)
    assert code == 4 and "cannot reach" in err and len(calls) == connections and printer.sets == []


@pytest.mark.parametrize("cmd,state,reads", [("pause", 1, 1), ("resume", 5, 1)])
def test_other_commands_are_not_sent_twice(printer, run, monkeypatch, cmd, state, reads):
    printer.d["state"] = state
    calls = fail_connections(monkeypatch, lambda n: n > reads)
    assert run(cmd, "--yes-from", "Alex")[0] == 4 and len(calls) == reads + 1


@pytest.mark.parametrize("cmd,state", ALL_CONTROL)
def test_a_send_that_fails_half_way_counts_as_sent(printer, run, monkeypatch, cmd, state):
    printer.d["state"], printer.deaf = state, True
    real = module.websockets.connect

    class Half:
        def __init__(self, *a, **k):
            self.inner = real(*a, **k)

        async def __aenter__(self):
            socket = await self.inner.__aenter__()
            send = socket.send

            async def half(message):
                await send(message)
                if '"set"' in message:
                    raise OSError("broke while sending")

            socket.send = half
            return socket

        async def __aexit__(self, *a):
            return await self.inner.__aexit__(*a)

    monkeypatch.setattr(module.websockets, "connect", Half)
    code, _, err = run(*argv(cmd, "--yes-from", "Alex"))
    assert code == 3 and "WAS SENT" in err


# --- start wants a clear "no error" ---

@pytest.mark.parametrize("err", ["absent", None, "", "none", {}, {"key": 1}, {"errcode": None}, {"errcode": "x"},
                                 [0], False, {"errcode": False}, 1.5, 2564, {"errcode": "2564"}])
def test_start_is_refused_unless_the_error_code_is_clearly_zero(printer, run, err):
    if err == "absent":
        del printer.d["err"]
    else:
        printer.d["err"] = err
    code, _, said = run("start", "part.gcode", "--yes-from", "Alex")
    assert code == 1 and "error" in said and printer.sets == []


@pytest.mark.parametrize("err", [0, "0", {"errcode": 0, "key": 0}])
def test_start_accepts_a_clear_zero(printer, run, err):
    printer.d["err"] = err
    assert run("start", "part.gcode", "--yes-from", "Alex")[0] == 0


def test_start_is_not_confirmed_for_another_file(printer, run):
    printer.after_start = "other.gcode"
    code, out, err = run("start", "part.gcode", "--yes-from", "Alex")
    assert code == 3 and "WAS SENT" in err and "started" not in out


# --- after a send, Ctrl-C never turns the exit code into "interrupted" ---

@pytest.mark.parametrize("args,state,text,expected", [
    (("start", "part.gcode", "--yes-from", "Alex"), 0, "started", 0),
    (("pause", "--yes-from", "Alex"), 1, "pause confirmed", 0),
    (("stop", "--emergency", "nozzle far too hot"), 1, "the stop was sent", 0),
    (("upload", "GCODE"), 0, "uploaded", 0),
    (("pause", "--yes-from", "Alex"), 1, "WAS SENT", 3)])
def test_ctrl_c_while_the_result_prints(printer, run, gcode, monkeypatch, args, state, text, expected):
    from k1c_cli import cli

    real = cli.say

    def say(message, stream=None):
        if text in message:
            raise KeyboardInterrupt
        real(message, stream)

    monkeypatch.setattr(cli, "say", say)
    printer.d["state"], printer.deaf = state, expected == 3
    try:
        code = run(*[gcode() if a == "GCODE" else a for a in args])[0]
    except KeyboardInterrupt:
        code = "escaped"  # as an assertion: an escaping interrupt would stop the whole test run
    assert code == expected


@pytest.mark.parametrize("args", [("pause", "--yes", "Alex"), ("stop", "--emerg", "x"), ("watch", "--min", "1"),
                                  ("status", "--js"), ("start", "part.gcode", "--yes-from", "Alex", "--self")])
def test_options_are_not_guessed_from_a_prefix(printer, run, args):
    assert run(*args)[0] == 2 and printer.sets == []


def test_no_parser_accepts_abbreviations(run):
    from k1c_cli.cli import parser

    top = parser()
    [commands] = [a for a in top._actions if isinstance(a.choices, dict)]
    assert [p.prog for p in (top, *commands.choices.values()) if p.allow_abbrev] == []
    assert run("--hos", "192.0.2.1", "status")[0] == 2


def test_there_is_no_heating_command():
    folder = os.path.dirname(module.__file__)
    source = "".join(open(os.path.join(folder, n), encoding="utf-8").read() for n in os.listdir(folder) if n.endswith(".py"))
    assert "def " in source
    for word in ("nozzleTempControl", "bedTempControl", "gcodeCmd"):
        assert word not in source


# --- start and resume want the state, the error code and both temperatures to be clear ---

LOOK = "a person must look at the printer; resume can also be pressed on its screen"
MAKES_MORE = [("start", 0), ("start", 2), ("start", 4), ("resume", 5)]
TEMPERATURES = [("nozzleTemp", "nozzle temperature"), ("bedTemp0", "plate temperature")]


def spoil(printer, key, value):
    if value == "absent":
        del printer.d[key]
    else:
        printer.d[key] = value


def refused(printer, run, cmd):
    code, _, err = run(*argv(cmd, "--yes-from", "Alex"))
    assert code == 1 and printer.sets == [] and not printer.log.exists()
    assert (LOOK in err) == (cmd == "resume")
    return err


@pytest.mark.parametrize("value", ["absent", None, "", "x", "nan", True, [25]])
@pytest.mark.parametrize("key,name", TEMPERATURES)
@pytest.mark.parametrize("cmd,state", MAKES_MORE)
def test_without_a_readable_temperature_nothing_is_started_or_resumed(printer, run, cmd, state, key, name, value):
    printer.d["state"] = state
    spoil(printer, key, value)
    assert f"no readable {name}" in refused(printer, run, cmd)


@pytest.mark.parametrize("err,word", [("absent", "did not say clearly"), ("boom", "did not say clearly"),
                                      (7, "reports an error"), ({"errcode": 2564}, "reports an error")])
def test_resume_is_refused_unless_the_error_code_is_clearly_zero(printer, run, err, word):
    printer.d["state"] = 5
    spoil(printer, "err", err)
    assert word in refused(printer, run, "resume")


def test_the_refusal_names_everything_that_is_unclear(printer, run):
    printer.d.update(state=5, err="boom", nozzleTemp="", bedTemp0=None)
    err = refused(printer, run, "resume")
    assert "did not say clearly" in err and "nozzle temperature" in err and "plate temperature" in err


@pytest.mark.parametrize("state", ["busy", "missing"])
def test_resume_with_an_unreadable_state_sends_a_person_to_the_printer(printer, run, state):
    if state == "missing":
        printer.stateless = True
    else:
        printer.d["state"] = state
    refused(printer, run, "resume")


def test_resume_of_a_job_that_is_not_paused_does_not_send_anybody(printer, run):
    printer.d["state"] = 1
    code, _, err = run("resume", "--yes-from", "Alex")
    assert code == 1 and "nothing to resume" in err and LOOK not in err


@pytest.mark.parametrize("cmd,state", MAKES_MORE)
def test_a_temperature_of_zero_is_readable(printer, run, cmd, state):
    printer.d.update(state=state, nozzleTemp=0, bedTemp0="0")
    assert run(*argv(cmd, "--yes-from", "Alex"))[0] == 0


@pytest.mark.parametrize("key,value", [("err", "absent"), ("err", "boom"), ("err", {"errcode": 2564}),
                                       ("nozzleTemp", "absent"), ("bedTemp0", "x")])
def test_an_error_or_an_unknown_temperature_does_not_hold_back_a_pause(printer, run, key, value):
    printer.d["state"] = 1
    spoil(printer, key, value)
    code, out, _ = run("pause", "--yes-from", "Alex")
    assert code == 0 and "pause confirmed" in out and printer.sets == [{"pause": 1}]


# --- the filament sensor holds back start and resume, and nothing else ---

NONE_THERE = "the printer's sensor sees no filament"
NOT_SAID = "the printer did not say whether it has filament"


@pytest.mark.parametrize("value,why", [(1, NONE_THERE), ("1", NONE_THERE),
                                       *[(v, NOT_SAID) for v in ("absent", None, "", "x", 2, -1, 0.5, True, False)]])
@pytest.mark.parametrize("cmd,state", MAKES_MORE)
def test_without_filament_at_the_sensor_nothing_is_started_or_resumed(printer, run, cmd, state, value, why):
    printer.d["state"] = state
    spoil(printer, "materialDetector1", value)
    err = refused(printer, run, cmd)
    assert why in err and (NONE_THERE in err) != (NOT_SAID in err)


@pytest.mark.parametrize("value", [0, "0"])
@pytest.mark.parametrize("cmd,state", MAKES_MORE)
def test_with_filament_at_the_sensor_they_go(printer, run, cmd, state, value):
    printer.d.update(state=state, materialDetector1=value)
    assert run(*argv(cmd, "--yes-from", "Alex"))[0] == 0


@pytest.mark.parametrize("cmd,state", MAKES_MORE)
def test_a_late_filament_reading_is_not_taken_for_a_missing_one(printer, run, cmd, state):
    printer.d["state"], printer.held = state, ("materialDetector1",)
    assert run(*argv(cmd, "--yes-from", "Alex"))[0] == 0


@pytest.mark.parametrize("value", [1, "absent"])
@pytest.mark.parametrize("cmd", ["pause", "stop"])
def test_the_filament_sensor_holds_back_neither_pause_nor_stop(printer, run, cmd, value):
    printer.d["state"] = 1
    spoil(printer, "materialDetector1", value)
    code, out, _ = run(cmd, "--yes-from", "Alex")
    assert code == 0 and f"{cmd} confirmed" in out and len(printer.sets) == 1


# --- nothing but "nothing to stop" holds back a stop; pausing and resuming are not done ---

@pytest.mark.parametrize("key,value", [("err", {"errcode": 2564}), ("materialDetector1", 1)])
def test_neither_an_error_nor_missing_filament_holds_back_a_stop(printer, run, key, value):
    printer.d.update({"state": 1, key: value})
    code, out, _ = run("stop", "--yes-from", "Alex")
    assert code == 0 and "stop confirmed" in out and printer.sets == [{"stop": 1}]


@pytest.mark.parametrize("cmd,before,between", [("pause", 1, 6), ("resume", 5, 8)])
def test_a_change_of_state_that_does_not_finish_is_not_confirmed(printer, run, cmd, before, between):
    printer.d["state"], printer.deaf = before, True
    printer.on_set = lambda: printer.d.update(state=between)
    code, out, err = run(cmd, "--yes-from", "Alex")
    assert code == 3 and "WAS SENT" in err and "confirmed" not in out
