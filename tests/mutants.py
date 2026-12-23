"""Break the code on purpose, one way at a time, and check that a test assertion notices each one.

    python tests/mutants.py [NAME ...]

Each mutant runs in its own temporary copy. It counts as caught only when pytest exits 1 and
the failure is an assertion, not an import error, a syntax error or some other crash.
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

# name: (file in k1c_cli, text that occurs exactly once, what it becomes)
MUTANTS = {
    "start_ignores_busy": ("printer", "if state(d) not in (0, 2, 4):", "if False:"),
    "start_ignores_error": ("printer", "if errcode(d):\n        raise Refused", "if False:\n        raise Refused"),
    "no_readback": ("printer", "if reached(d):\n                    return d", "if True:\n                    return d"),
    "yes_optional": ("cli", 'p.add_argument("--yes-from", required=True,', 'p.add_argument("--yes-from", default="x",'),
    "blank_name_ok": ("cli", "not value.strip():", "False:"),
    "stop_wrong_state": ("printer", "if state(d) in NOTHING_TO_STOP:", "if False:"),
    "pause_wrong_state": ("printer", "if state(d) != NEEDED[action]:", "if False:"),
    "unknown_state_refused": ("printer", "if state(d) in NOTHING_TO_STOP:", "if state(d) not in (1, 5, 9, None):"),
    "missing_state_refused": ("printer", "d = poll(host)\n        if state(d)", "d = read(host)\n        if state(d)"),
    "state_2_accepted_for_stop": ("printer", "NOTHING_TO_STOP = (0, 2, 4)", "NOTHING_TO_STOP = (0, 4)"),
    "false_read_as_idle": ("printer", 'None if isinstance(d.get("state"), bool) else ', ""),
    "paused_not_begun": ("printer", "s in (1, 5, 9)", "s in (1, 9)"),
    "no_log": ("printer", 'config.write_log("start", who, name)', "pass"),
    "guess_path": ("printer", "printprt:{entry['path']}", "printprt:/x/{name}"),
    "temps_unchecked": ("gcode", "if len(digits) > 4 or int(digits) > limit:", "if False:"),
    "silent_contact_loss": ("printer", "if fails in (3, 30):", "if False:"),
    "pause_is_resume": ("printer", '{"pause": 1})', '{"pause": 0})'),
    "log_failure_blocks_stop": ("printer", 'if action != "stop":', "if True:"),
    "log_failure_lets_start_through": (
        "printer", 'raise Refused(f"cannot write the action log {config.log_path()} ({e}); nothing was sent")\n    d = _command',
        'pass\n    d = _command'),
    "log_failure_lets_pause_through": ("printer", 'if action != "stop":', "if False:"),
    "lost_after_send_is_4": ("printer", "            except Unreachable:\n                lost = True\n",
                             "            except Unreachable:\n                raise\n"),
    "ctrl_c_after_send_not_3": ("printer", "except BaseException as e:  # Ctrl-C", "except Exception as e:  # Ctrl-C"),
    "upload_loss_is_4": ("printer", "except BaseException as e:\n            raise NotConfirmed(f\"{name} was being sent",
                         "except BaseException as e:\n            raise Unreachable(f\"{name} was being sent"),
    "size_not_compared": ("printer", 'if num(entry, "file_size", -1) == size:', "if True:"),
    "overwrites_on_printer": ("printer", "if name in files(host):", "if False:"),
    "host_not_validated": ("config", "if not _valid_host(host):", "if False:"),
    "environment_beats_option": ("config", "if option is not None:",
                                 'if option is not None and not os.environ.get("K1C_HOST"):'),
    "unreadable_called_missing": ("config", "except FileNotFoundError:", "except OSError:"),
    "watch_timeout_exits_0": ("printer", "    return 5\n", "    return 0\n"),
    "go2rtc_left_running": ("camera", "            _end(child)\n", "            pass\n"),
    "first_frame": ("camera", "for frame in video.decode(video=0):\n                    pass",
                    "for frame in video.decode(video=0):\n                    break"),
    "sigterm_not_handled": ("camera", 'for name in ("SIGTERM", "SIGHUP"):', "for name in ():"),
    "temp_config_kept": ("camera", 'tempfile.TemporaryDirectory(prefix="k1c-") as folder',
                         'contextlib.nullcontext(tempfile.mkdtemp(prefix="k1c-")) as folder'),
    "picture_overwritten": ("camera", "    if os.path.lexists(out):\n        raise _exists(out)\n", ""),
    "api_left_open": ("camera", ', "allow_paths": ["/api/stream.mp4"]', ""),
    "relies_on_a_lazy_import": ("printer", "from websockets.exceptions import WebSocketException",
                                "WebSocketException = websockets.exceptions.WebSocketException"),
    "rtsp_listens": ("camera", '"rtsp": {"listen": ""}', '"rtsp": {"listen": ":8554"}'),
}


def make_copy(folder):
    for name in COPIED:
        source = os.path.join(ROOT, name)
        if os.path.isdir(source):
            shutil.copytree(source, os.path.join(folder, name), ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy(source, folder)


def pytest_in(folder, scratch):
    """Run the copy's tests. Returns (exit code, the first failure as (test, message))."""
    report = os.path.join(scratch, "report.xml")
    # TMPDIR beside the copy: whatever a broken version leaves behind goes away with the scratch folder.
    temp = os.path.join(scratch, "tmp")
    os.makedirs(temp)
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", f"--junitxml={report}",
                           os.path.join(folder, "tests")], cwd=folder, capture_output=True, text=True, timeout=300,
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
        if name is not None:
            module, old, new = MUTANTS[name]
            path = os.path.join(folder, "k1c_cli", module + ".py")
            with open(path, encoding="utf-8") as f:
                source = f.read()
            if source.count(old) != 1:
                return False, f"the text to replace occurs {source.count(old)} times"
            source = source.replace(old, new)
            compile(source, path, "exec")
            with open(path, "w", encoding="utf-8") as f:
                f.write(source)
        code, failure = pytest_in(folder, scratch)
    if name is None:
        return code == 0, f"pytest exit {code}"
    if code != 1 or failure is None:
        return False, f"pytest exit {code}, no failing test"
    test, message = failure
    by_assertion = message.startswith(("AssertionError", "assert ", "Failed:"))
    return by_assertion, f"{test}: {message.splitlines()[0][:70]}"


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
