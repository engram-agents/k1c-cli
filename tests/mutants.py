"""Break the code on purpose, one way at a time, and check that a test assertion notices each one.

    python tests/mutants.py [NAME ...]

Each mutant runs in its own temporary copy. Each row names the test file that must catch it, and
only that file is run for the row. It counts as caught only when pytest exits 1 and the failure
is an assertion, not an import error, a syntax error or some other crash.
"""
import concurrent.futures
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COPIED = ("k1c_cli", "tests", "config.example.json", "README.md")
WORKERS = 2

# name: (file in k1c_cli, text that occurs exactly once, what it becomes, test file that must catch it)
MUTANTS = {
    "start_ignores_busy": ("printer", "if state(d) not in (0, 2, 4):", "if False:", "test_control.py"),
    "start_ignores_error": ("printer", "elif errcode(d) != 0:", "elif False:", "test_control.py"),
    "no_readback": ("printer", "if reached(d):\n                    return d", "if True:\n                    return d", "test_control.py"),
    "yes_optional": ("cli", 'p.add_argument("--yes-from", required=True,', 'p.add_argument("--yes-from", default="x",', "test_control.py"),
    "blank_name_ok": ("cli", "not who.strip():", "False:", "test_control.py"),
    "stop_wrong_state": ("printer", "if state(d) in NOTHING_TO_STOP:", "if False:", "test_control.py"),
    "pause_wrong_state": ("printer", "if state(d) != NEEDED[action]:", "if False:", "test_control.py"),
    "unknown_state_refused": ("printer", "if state(d) in NOTHING_TO_STOP:", "if state(d) not in (1, 5, 9, None):", "test_control.py"),
    "missing_state_refused": ("printer", "d = state_before_stop(host)\n", "d = read(host)\n", "test_control.py"),
    "state_2_accepted_for_stop": ("printer", "NOTHING_TO_STOP = (0, 2, 4)", "NOTHING_TO_STOP = (0, 4)", "test_control.py"),
    "false_read_as_idle": ("printer", "    if isinstance(value, bool):\n        return None\n", "", "test_control.py"),
    "paused_not_begun": ("printer", "ACTIVE = (1, 5, 6, 7, 8, 9)", "ACTIVE = (1, 6, 7, 8, 9)", "test_read.py"),
    "no_log": ("printer", 'config.write_log("start", who, name)', "pass", "test_control.py"),
    "guess_path": ("printer", "printprt:{entry['path']}", "printprt:/x/{name}", "test_control.py"),
    "temps_unchecked": ("gcode", "if float(top) > limit:", "if False:", "test_read.py"),
    "silent_contact_loss": ("printer", "if fails >= 3 and", "if False and", "test_read.py"),
    "pause_is_resume": ("printer", '{"pause": 1})', '{"pause": 0})', "test_control.py"),
    "log_failure_blocks_stop": ("printer", 'config.write_log("stop", who, d.get("printFileName") or "")\n    except Exception as e:\n',
                                'config.write_log("stop", who, d.get("printFileName") or "")\n    except Exception as e:\n        raise Refused("log")\n', "test_control.py"),
    "log_failure_lets_start_through": (
        "printer", 'raise Refused(f"cannot write the action log {config.log_path()} ({e}); nothing was sent")\n    d = _command',
        'pass\n    d = _command', "test_control.py"),
    "log_failure_lets_pause_through": (
        "printer", 'raise Refused(f"cannot write the action log {config.log_path()} ({e}); nothing was sent")\n\n\ndef control',
        'pass\n\n\ndef control', "test_control.py"),
    "lost_after_send_is_4": ("printer", "            except Unreachable:\n                lost = True\n",
                             "            except Unreachable:\n                raise\n", "test_control.py"),
    "ctrl_c_after_send_not_3": ("printer", "except BaseException as e:  # Ctrl-C", "except Exception as e:  # Ctrl-C", "test_control.py"),
    "upload_loss_is_4": ("printer", "except BaseException as e:\n            raise NotConfirmed(f\"{name} was being sent",
                         "except BaseException as e:\n            raise Unreachable(f\"{name} was being sent", "test_read.py"),
    "size_not_compared": ("printer", 'if num(entry, "file_size", -1) == size:', "if True:", "test_read.py"),
    "overwrites_on_printer": ("printer", "if name in files(host):", "if False:", "test_read.py"),
    "host_not_validated": ("config", "if not _valid_host(host):", "if False:", "test_config.py"),
    "environment_beats_option": ("config", "if option is not None:",
                                 'if option is not None and not os.environ.get("K1C_HOST"):', "test_config.py"),
    "unreadable_called_missing": ("config", "except FileNotFoundError:", "except OSError:", "test_config.py"),
    "watch_timeout_exits_0": ("printer", "    return 5\n", "    return 0\n", "test_read.py"),
    "go2rtc_left_running": ("camera", "            _end(child)\n", "            pass\n", "test_snapshot.py"),
    "first_frame": ("camera", "for frame in video.decode(video=0):\n                    pass",
                    "for frame in video.decode(video=0):\n                    break", "test_snapshot.py"),
    "sigterm_not_handled": ("camera", 'for name in ("SIGTERM", "SIGHUP"):', "for name in ():", "test_snapshot.py"),
    "temp_config_kept": ("camera", 'tempfile.TemporaryDirectory(prefix="k1c-") as folder',
                         'contextlib.nullcontext(tempfile.mkdtemp(prefix="k1c-")) as folder', "test_snapshot.py"),
    "picture_overwritten": ("camera", "    if os.path.lexists(out):\n        raise _exists(out)\n", "", "test_snapshot.py"),
    "api_left_open": ("camera", ', "allow_paths": ["/api/stream.mp4"]', "", "test_snapshot.py"),
    "relies_on_a_lazy_import": ("printer", "from websockets.exceptions import WebSocketException",
                                "WebSocketException = websockets.exceptions.WebSocketException", "test_read.py"),
    "rtsp_listens": ("camera", '"rtsp": {"listen": ""}', '"rtsp": {"listen": ":8554"}', "test_snapshot.py"),
    # the reviewer's twelve wrong versions
    "sent_noted_after_the_send": (
        "printer", "                sent.append(message)  # noted before the send: a send that fails may still have arrived\n"
        "            await w.send(json.dumps(message))\n",
        "                pass\n            await w.send(json.dumps(message))\n"
        "            if sent is not None:\n                sent.append(message)\n", "test_control.py"),
    "stop_confirmed_by_state_2": ("printer", 'if state(d) == FINISHED:\n        return "the stop', 'if False:\n        return "the stop', "test_control.py"),
    "start_ignores_the_file_name": ("printer", "state(d) in (1, 9) and file_of(d) == name)", "state(d) in (1, 9))", "test_control.py"),
    "bare_error_number_ignored": ("printer", 'isinstance(e, dict) else e)', 'isinstance(e, dict) else 0)', "test_control.py"),
    "too_hot_never_said": ("printer", 'return " and ".join(parts)', 'return ""', "test_read.py"),
    "watch_ignores_a_new_error": ("printer", "key = (s, error_text(d), ", "key = (s, ", "test_read.py"),
    "watch_ignores_the_filament_sensor": ("printer", "filament(d), at_heat", "at_heat", "test_read.py"),
    "watch_ends_on_a_finished_job": ("printer", "if begun and s in ENDED + (0,):", "if s in ENDED + (0,):", "test_read.py"),
    "upload_ignores_an_http_error": ("printer", "if response.status >= 400:", "if False:", "test_read.py"),
    "no_kill_after_terminate": ("camera", "except subprocess.TimeoutExpired:\n        child.kill()\n        child.wait()\n",
                                "except subprocess.TimeoutExpired:\n        pass\n", "test_snapshot.py"),
    "second_signal_cuts_the_cleanup": ("camera", "if not told:  # a second signal", "if True:  # a second signal", "test_snapshot.py"),
    "commented_start_print_counts": ("gcode", 'command = raw.split(";", 1)[0].split()', 'command = raw.lstrip("; ").split()', "test_read.py"),
    # review round 1: the rulings
    "stop_waits_for_every_field": ("printer", 'lambda d: "state" in d, READ_SECONDS', "lambda d: all(k in d for k in NEED), READ_SECONDS", "test_control.py"),
    "failed_read_cancels_the_stop": ("printer", "    except Exception:\n        pass\n    return d",
                                     "    except ValueError:\n        pass\n    return d", "test_control.py"),
    "emergency_reads_first": ("printer", "if not emergency:", "if True:", "test_control.py"),
    "blank_reason_refused": ("cli", "        if not reason:\n", '        if not reason:\n            raise Refused("blank")\n', "test_control.py"),
    "stop_send_not_retried": ("printer", '2 if action == "stop" else 1', "1", "test_control.py"),
    "every_send_retried": ("printer", '2 if action == "stop" else 1', "2", "test_control.py"),
    "stop_window_60": ("printer", '"stop": 90}', '"stop": 60}', "test_control.py"),
    "unknown_error_read_as_none": ("printer", 'e.get("errcode") if isinstance(e, dict) else e)',
                                   'e.get("errcode", 0) if isinstance(e, dict) else (e or 0))', "test_control.py"),
    "old_reading_shown_as_current": ("printer", "elif fails:", "elif False:", "test_read.py"),
    "no_contact_said_once": ("printer", "time.monotonic() - told_lost >= NO_CONTACT_REPEAT", "False", "test_read.py"),
    "no_job_never_said": ("printer", "time.monotonic() - idle_since >= START_GRACE", "False", "test_read.py"),
    "no_job_said_at_once": ("printer", "time.monotonic() - idle_since >= START_GRACE", "True", "test_read.py"),
    "cancelling_is_not_a_job": ("printer", "ACTIVE = (1, 5, 6, 7, 8, 9)", "ACTIVE = (1, 5, 6, 8, 9)", "test_read.py"),
    "no_absolute_nozzle_limit": ("printer", "nozzle > NOZZLE_ALARM_C or ", "", "test_read.py"),
    "no_plate_alarm": ("printer", 'if num(d, "bedTemp0") > PLATE_ALARM_C:', "if False:", "test_read.py"),
    "any_go2rtc_version": ("camera", "if version < MINIMUM_GO2RTC:", "if False:", "test_snapshot.py"),
    "unreadable_go2rtc_version_ok": ("camera", "if not found:\n", "if not found:\n        return\n", "test_snapshot.py"),
    "version_read_from_stdout_only": ("camera", "stderr=subprocess.STDOUT, text=True", "stderr=subprocess.DEVNULL, text=True", "test_snapshot.py"),
    "only_the_first_start_print": ("gcode", "lines.append(command[1:])", "lines or lines.append(command[1:])", "test_read.py"),
    "start_print_case_matters": ("gcode", 'command[0].upper() == "START_PRINT"', 'command[0] == "START_PRINT"', "test_read.py"),
    "options_guessed_from_a_prefix": ("cli", 'kwargs.setdefault("allow_abbrev", False)', "pass", "test_control.py"),
    "ctrl_c_on_the_result_escapes": ("cli", "    with contextlib.suppress(KeyboardInterrupt):\n        say(text)\n", "    say(text)\n", "test_control.py"),
    "watch_ignores_it_getting_hot": ("printer", "at_heat, too_hot(d), ", "at_heat, ", "test_read.py"),
    "failed_heartbeat_reply_loses_the_state": ("printer", "                except CONTACT:\n                    pass",
                                               "                except ZeroDivisionError:\n                    pass", "test_control.py"),
    "blank_name_holds_back_a_stop": ("cli", 'if o.cmd != "stop":\n            raise Refused', 'if True:\n            raise Refused', "test_control.py"),
    "stop_confirmed_without_a_job_seen": ("printer", "if not job_seen:", "if False:", "test_control.py"),
    "no_job_only_from_the_first_reading": (
        "printer", "if idle_since is None and not begun and s in NO_JOB:\n                idle_since = time.monotonic()",
        'if idle_since is None:\n                idle_since = time.monotonic() if s in NO_JOB else float("inf")', "test_read.py"),
    "resume_sent_with_an_error": ("printer", 'why = unclear(d) if action == "resume" else ""',
                                  'why = unclear(d) if action == "resume" and not errcode(d) else ""', "test_control.py"),
    "resume_sent_with_the_error_missing": ("printer", 'why = unclear(d) if action == "resume" else ""',
                                           'why = unclear(d) if action == "resume" and errcode(d) is not None else ""', "test_control.py"),
    "start_sent_without_a_temperature": ("printer", "    if missing:\n", "    if False:\n", "test_control.py"),
    "pause_held_back_by_an_error": ("printer", 'why = unclear(d) if action == "resume" else ""', "why = unclear(d)", "test_control.py"),
    "unknown_shown_as_0": ("printer", 'return "?" if value is None else', 'return "0" if value is None else', "test_read.py"),
    "confirmed_after_failed": ("printer", "job_seen = state(d) in ACTIVE", "job_seen = state(d) in ACTIVE + (3,)", "test_control.py"),
    "unknown_temperature_not_a_milestone": ("printer", 'num(d, "layer") > 0, unknown)', 'num(d, "layer") > 0)', "test_read.py"),
    "misses_not_reset": ("printer", 'd, seen_at, fails, told_lost = latest, time.strftime("%H:%M:%S"), 0, None',
                         'd, seen_at, told_lost = latest, time.strftime("%H:%M:%S"), None', "test_read.py"),
    "second_loss_kept_quiet": ("printer", 'd, seen_at, fails, told_lost = latest, time.strftime("%H:%M:%S"), 0, None',
                               'd, seen_at, fails = latest, time.strftime("%H:%M:%S"), 0', "test_read.py"),
    "return_of_contact_not_shown": ("printer", "told_lost, last = time.monotonic(), None", "told_lost = time.monotonic()", "test_read.py"),
    "old_reading_current_after_two_misses": ("printer", "    elif fails:\n", "    elif fails >= 3:\n", "test_read.py"),
    "pausing_not_a_job_for_stop": ("printer", "ACTIVE = (1, 5, 6, 7, 8, 9)", "ACTIVE = (1, 5, 7, 8, 9)",
        "test_control.py"),
    "pausing_not_a_job_for_watch": ("printer", "ACTIVE = (1, 5, 6, 7, 8, 9)", "ACTIVE = (1, 5, 7, 8, 9)",
        "test_read.py"),
    "resuming_not_a_job_for_stop": ("printer", "ACTIVE = (1, 5, 6, 7, 8, 9)", "ACTIVE = (1, 5, 6, 7, 9)",
        "test_control.py"),
    "resuming_not_a_job_for_watch": ("printer", "ACTIVE = (1, 5, 6, 7, 8, 9)", "ACTIVE = (1, 5, 6, 7, 9)",
        "test_read.py"),
    "pause_wait_still_60": ("printer", '"pause": 120', '"pause": 60', "test_control.py"),
    "resume_wait_still_60": ("printer", '"resume": 120', '"resume": 60', "test_control.py"),
    "no_job_line_while_between": ("printer", "if s in (1, 5, 6, 8):", "if s in (1, 5):", "test_read.py"),
    "start_sent_without_filament": (
        "printer", "    why = unclear(d)\n    if why:\n        raise Refused(f\"{why}: ",
        "    why = unclear({**d, 'materialDetector1': 0} if filament(d) is False else d)\n    if why:\n        raise Refused(f\"{why}: ", "test_control.py"),
    "start_sent_with_the_filament_unknown": (
        "printer", "    why = unclear(d)\n    if why:\n        raise Refused(f\"{why}: ",
        "    why = unclear({**d, 'materialDetector1': 0} if filament(d) is None else d)\n    if why:\n        raise Refused(f\"{why}: ", "test_control.py"),
    "resume_sent_without_filament": (
        "printer", 'why = unclear(d) if action == "resume" else ""',
        'why = unclear({**d, "materialDetector1": 0} if filament(d) is False else d) if action == "resume" else ""',
        "test_control.py"),
    "resume_sent_with_the_filament_unknown": (
        "printer", 'why = unclear(d) if action == "resume" else ""',
        'why = unclear({**d, "materialDetector1": 0} if filament(d) is None else d) if action == "resume" else ""',
        "test_control.py"),
    "pause_held_back_by_filament": (
        "printer", 'why = unclear(d) if action == "resume" else ""',
        'why = unclear(d) if action == "resume" else ("" if filament(d) else "x")', "test_control.py"),
    "stop_held_back_by_filament": ("printer", "if state(d) in NOTHING_TO_STOP:",
                                   "if state(d) in NOTHING_TO_STOP or filament(d) is False:", "test_control.py"),
    "no_filament_never_shown": ("printer", '" | NO FILAMENT"', '""', "test_read.py"),
    "unknown_filament_shown_as_fine": ("printer", '" | filament ?"', '""', "test_read.py"),
    "filament_not_waited_for": ("printer", '"printFileName", "materialDetector1")', '"printFileName")', "test_control.py"),
    "stop_held_back_by_an_error": ("printer", "if state(d) in NOTHING_TO_STOP:",
                                   "if state(d) in NOTHING_TO_STOP or errcode(d):", "test_control.py"),
    "pause_done_while_pausing": ("printer", '"pause": ((5,),', '"pause": ((5, 6),', "test_control.py"),
    "resume_done_while_resuming": ("printer", '"resume": ((1,),', '"resume": ((1, 8),', "test_control.py"),
    "start_gate_only_when_idle": (
        "printer", "    why = unclear(d)\n    if why:\n        raise Refused(f\"{why}: ",
        "    why = unclear(d) if state(d) == 0 else ''\n    if why:\n        raise Refused(f\"{why}: ",
        "test_control.py"),
    "every_go2rtc_module_loaded": ("camera", '"app": {"modules": ["api", "webrtc", "mp4"]},', "", "test_snapshot.py"),
}


def make_copy(folder):
    for name in COPIED:
        source = os.path.join(ROOT, name)
        if os.path.isdir(source):
            shutil.copytree(source, os.path.join(folder, name), ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy(source, folder)


def pytest_in(folder, scratch, only=""):
    """Run the copy's tests, all of them or one file. Returns (exit code, the first failure as (test, message))."""
    report = os.path.join(scratch, "report.xml")
    # TMPDIR beside the copy: whatever a broken version leaves behind goes away with the scratch folder.
    temp = os.path.join(scratch, "tmp")
    os.makedirs(temp)
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", f"--junitxml={report}",
                           os.path.join(folder, "tests", only)], cwd=folder, capture_output=True, text=True, timeout=300,
                          env={**os.environ, "TMPDIR": temp, "PYTHONDONTWRITEBYTECODE": "1"})
    failure = None
    if os.path.exists(report):
        for case in xml.etree.ElementTree.parse(report).iter("testcase"):
            for found in case.findall("failure"):
                failure = failure or (case.get("name"), found.get("message", ""))
    return done.returncode, failure


def run_one(name):
    with tempfile.TemporaryDirectory(prefix="k1c-mutant-") as scratch:
        folder = os.path.join(scratch, "copy")
        os.mkdir(folder)
        make_copy(folder)
        only = ""
        if name is not None:
            module, old, new, only = MUTANTS[name]
            path = os.path.join(folder, "k1c_cli", module + ".py")
            with open(path, encoding="utf-8") as f:
                source = f.read()
            if source.count(old) != 1:
                return False, f"the text to replace occurs {source.count(old)} times"
            source = source.replace(old, new)
            compile(source, path, "exec")
            with open(path, "w", encoding="utf-8") as f:
                f.write(source)
        code, failure = pytest_in(folder, scratch, only)
    if name is None:
        return code == 0, f"pytest exit {code}"
    if code != 1 or failure is None:
        return False, f"pytest exit {code}, no failing test"
    test, message = failure
    by_assertion = message.startswith(("AssertionError", "assert ", "Failed:"))
    return by_assertion, f"{only}::{test}: {message.splitlines()[0][:70]}"


def main(names):
    clean, said = run_one(None)
    if not clean:
        sys.exit(f"the tests do not pass before any change ({said}); no mutant means anything")
    names = names or list(MUTANTS)
    with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(run_one, names))
    for name, (caught, said) in zip(names, results):
        print(f"{'CAUGHT' if caught else 'MISSED'}  {name:32} {said}")
    caught = sum(ok for ok, _ in results)
    print(f"{caught} of {len(names)} caught")
    return 0 if caught == len(names) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
