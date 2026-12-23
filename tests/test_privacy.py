"""The repository is public: no private network address and no host path in any file."""
import os
import re
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRIVATE = re.compile(r"(?<![\d.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\d.])")
HOST_PATH = re.compile("/(?:ho" + "me|Us" + "ers)/")
SKIPPED = {".git", ".venv", "__pycache__", ".pytest_cache", "build", "dist"}


def files():
    """Every tracked file, and new ones not yet added. Without git, every file here."""
    if os.path.exists(os.path.join(ROOT, ".git")):  # a folder, or a file in a linked checkout
        out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                             capture_output=True, check=True, text=True).stdout
        return [p for p in out.split("\0") if p]
    found = []
    for folder, folders, names in os.walk(ROOT):
        folders[:] = [f for f in folders if f not in SKIPPED and not f.endswith(".egg-info")]
        found += [os.path.relpath(os.path.join(folder, n), ROOT) for n in names]
    return found


def test_the_patterns_can_find_what_they_look_for():
    for text in (".".join(("10", "1", "2", "3")), ".".join(("192", "168", "0", "9")), ".".join(("172", "31", "4", "5"))):
        assert PRIVATE.search("host " + text + ":9999")
    assert not PRIVATE.search("192.0.2.10 127.0.0.1 172.32.0.1")
    assert HOST_PATH.search("/ho" + "me/x") and HOST_PATH.search("/Us" + "ers/x")


def test_no_private_address_or_host_path_in_any_file():
    names = files()
    assert "README.md" in names and "k1c_cli/cli.py" in names
    found = []
    for name in names:
        with open(os.path.join(ROOT, name), encoding="utf-8", errors="replace") as f:
            for number, line in enumerate(f, 1):
                if PRIVATE.search(line) or HOST_PATH.search(line):
                    found.append(f"{name}:{number}")
    assert found == []
