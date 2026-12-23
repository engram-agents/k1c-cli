"""Where the printer address comes from, and what is refused."""
import json
import os

import pytest

from k1c_cli import printer as module


@pytest.fixture
def asked(monkeypatch):
    """Record the address each connection is made to; never connect."""
    urls = []

    def connect(url, **kw):
        urls.append(url)
        raise OSError("off")

    monkeypatch.setattr(module.websockets, "connect", connect)
    return urls


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value))
    return path


def url(host):
    return f"ws://{host}:9999"


def test_host_option_beats_environment_beats_file(run, asked, monkeypatch, tmp_path):
    monkeypatch.setenv("K1C_CONFIG", str(write(tmp_path / "c.json", {"host": "192.0.2.3"})))
    run("status")
    monkeypatch.setenv("K1C_HOST", "192.0.2.2")
    run("status")
    run("--host", "192.0.2.1", "status")
    assert asked == [url("192.0.2.3"), url("192.0.2.2"), url("192.0.2.1")]


def test_config_file_places(run, asked, monkeypatch, tmp_path):
    write(tmp_path / "userdir/.config/k1c/config.json", {"host": "192.0.2.4"})
    write(tmp_path / "xdg/k1c/config.json", {"host": "192.0.2.5"})
    run("status")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    run("status")
    monkeypatch.setenv("K1C_CONFIG", str(write(tmp_path / "own.json", {"host": "192.0.2.6"})))
    run("status")
    assert asked == [url("192.0.2.4"), url("192.0.2.5"), url("192.0.2.6")]


def test_a_config_file_next_to_the_code_or_here_is_not_read(run, asked, monkeypatch, tmp_path):
    write(tmp_path / "here/config.json", {"host": "192.0.2.7"})
    monkeypatch.chdir(tmp_path / "here")
    code, _, err = run("status")
    assert code == 1 and asked == [] and "config.json" in err


@pytest.mark.parametrize("content", [None, "not json", "[1]", '"192.0.2.1"', "{}", '{"host": ""}', '{"host": "  "}',
                                     '{"host": 5}', '{"host": null}', b"\xff\xfe"])
def test_a_bad_config_is_refused_in_one_sentence(run, asked, monkeypatch, tmp_path, content):
    path = tmp_path / "c.json"
    if isinstance(content, bytes):
        path.write_bytes(content)
    elif content is not None:
        path.write_text(content)
    monkeypatch.setenv("K1C_CONFIG", str(path))
    code, _, err = run("status")
    assert code == 1 and asked == []
    assert str(path) in err and len(err.strip().splitlines()) == 1 and "--host" in err
    assert ("does not exist" in err) == (content is None)


def test_an_unreadable_config_is_not_called_missing(run, asked, monkeypatch, tmp_path):
    monkeypatch.setenv("K1C_CONFIG", str(tmp_path))  # a folder cannot be read as a file
    code, _, err = run("status")
    assert code == 1 and asked == [] and "cannot be read" in err and "does not exist" not in err


def test_a_given_host_does_not_need_the_config(run, asked, monkeypatch, tmp_path):
    monkeypatch.setenv("K1C_CONFIG", str(write(tmp_path / "c.json", "not json")))
    assert run("--host", "192.0.2.1", "status")[0] == 4


BAD = ['a"b', "a'b", "a\nb", "192.0.2.1\n", "a b", "a/b", "a@b", "a_b", "h#", "192.0.2.1:80", "a:b", "\u00e9", " "]
COMMANDS = [("status",), ("files",), ("watch",), ("start", "part.gcode", "--yes-from", "Alex"), ("pause", "--yes-from", "Alex"),
            ("resume", "--yes-from", "Alex"), ("stop", "--emergency", "x"), ("upload", "GCODE"), ("snapshot", "OUT")]


@pytest.mark.parametrize("command", COMMANDS)
def test_every_command_validates_the_host(run, asked, gcode, tmp_path, command):
    args = [gcode() if a == "GCODE" else str(tmp_path / "o.jpg") if a == "OUT" else a for a in command]
    code, _, err = run("--host", 'a"b', *args)
    assert code == 1 and "host" in err and asked == []


@pytest.mark.parametrize("host", BAD)
@pytest.mark.parametrize("source", ["option", "environment", "file"])
def test_bad_hosts_from_every_source(run, asked, monkeypatch, tmp_path, host, source):
    args = ["status"]
    if source == "option":
        args = ["--host", host, "status"]
    elif source == "environment":
        monkeypatch.setenv("K1C_HOST", host)
    else:
        monkeypatch.setenv("K1C_CONFIG", str(write(tmp_path / "c.json", {"host": host})))
    assert run(*args)[0] == 1 and asked == []


def test_an_empty_host_option_is_refused_not_skipped(run, asked, monkeypatch):
    monkeypatch.setenv("K1C_HOST", "192.0.2.2")
    assert run("--host", "", "status")[0] == 1 and asked == []


@pytest.mark.parametrize("host,shown", [("printer.example", "printer.example"), ("2001:db8::1", "[2001:db8::1]")])
def test_names_and_ipv6_addresses_are_accepted(run, asked, host, shown):
    assert run("--host", host, "status")[0] == 4 and asked == [url(shown)]


def test_the_example_config_is_valid():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "config.example.json"), encoding="utf-8") as f:
        assert json.load(f)["host"] == "192.0.2.10"
