"""snapshot, with a fake go2rtc program and a small video made here."""
import json
import os
import signal
import socket
import sys
import time

import pytest

from k1c_cli import camera

FAKE = r'''
import json, os, signal, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
signal.alarm(20)  # never outlive a test run for long
if "-version" in sys.argv:
    if os.environ.get("FAKE_VERSION") == "hang":
        time.sleep(20)
    # the real go2rtc prints its version on standard error
    print(os.environ.get("FAKE_VERSION", "go2rtc version 1.11.0 (abc) linux/amd64"), file=sys.stderr)
    sys.exit(int(os.environ.get("FAKE_VERSION_EXIT", "0")))
config_path = sys.argv[sys.argv.index("-config") + 1]
config = json.load(open(config_path))
mode = os.environ.get("FAKE_MODE", "video")
with open(os.environ["FAKE_RECORD"], "w") as f:
    json.dump({"pid": os.getpid(), "path": config_path, "config": config}, f)
if mode == "exit":
    sys.exit("fake: cannot start")
if mode == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if mode == "noapi":
    time.sleep(20)

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # go2rtc sends its live stream in chunks

    def chunk(self, data):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))

    def do_GET(self):
        with open(os.environ["FAKE_RECORD"] + ".get", "w") as f:
            f.write(self.path)
        self.send_response(500 if mode == "error" else 200)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        if mode in ("video", "stubborn"):
            data = open(os.environ["FAKE_VIDEO"], "rb").read()
            for i in range(0, len(data), 1000):
                self.chunk(data[i:i + 1000])
        if mode == "garbage":
            self.chunk(b"not a video" * 100)
        if mode not in ("video", "silent", "stubborn"):
            self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()
        if mode in ("video", "silent", "stubborn"):
            time.sleep(20)  # a live stream does not end by itself

    def log_message(self, *a):
        pass

host, port = config["api"]["listen"].rsplit(":", 1)
ThreadingHTTPServer((host, int(port)), Handler).serve_forever()
'''


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class Go2rtc:
    def __init__(self, folder):
        self.record = folder / "record.json"
        self.path = folder / "bin" / "go2rtc"
        self.path.parent.mkdir()
        self.path.write_text(f"#!{sys.executable}\n{FAKE}")
        self.path.chmod(0o755)

    def seen(self):
        return json.loads(self.record.read_text())


@pytest.fixture
def go2rtc(tmp_path, monkeypatch):
    fake = Go2rtc(tmp_path)
    (tmp_path / "config.json").write_text(json.dumps({"host": "127.0.0.1", "go2rtc": str(fake.path)}))
    monkeypatch.setenv("K1C_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("FAKE_RECORD", str(fake.record))
    monkeypatch.setattr(camera, "API_WAIT", 15.0)  # a loaded computer can take seconds to start the fake
    yield fake
    if fake.record.exists():  # our own fake child, if the code under test left it running
        pid = fake.seen()["pid"]
        if alive(pid):
            os.kill(pid, signal.SIGKILL)


@pytest.fixture(scope="session")
def video(tmp_path_factory):
    """Fragmented mp4 like a live stream: red frames first, blue at the end."""
    av = pytest.importorskip("av", reason="the camera extra (av) is not installed")
    image = pytest.importorskip("PIL.Image", reason="the camera extra (pillow) is not installed")
    path = tmp_path_factory.mktemp("video") / "v.mp4"
    with av.open(str(path), "w", options={"movflags": "frag_keyframe+empty_moov+default_base_moof"}) as out:
        stream = out.add_stream("mpeg4", rate=10)
        codec = stream.codec_context
        codec.width, codec.height, codec.pix_fmt = 64, 64, "yuv420p"
        for i in range(30):
            colour = (255, 0, 0) if i < 20 else (0, 0, 255)
            for packet in stream.encode(av.VideoFrame.from_image(image.new("RGB", (64, 64), colour))):
                out.mux(packet)
        for packet in stream.encode():
            out.mux(packet)
    return path


@pytest.fixture
def with_video(video, monkeypatch):
    monkeypatch.setenv("FAKE_VIDEO", str(video))


def cleaned_up(go2rtc):
    seen = go2rtc.seen()
    assert not alive(seen["pid"]), "go2rtc was left running"
    assert not os.path.exists(seen["path"]), "the temporary config was left behind"


def test_snapshot_writes_the_last_frame(go2rtc, with_video, run, tmp_path):
    out = tmp_path / "shot.jpg"
    code, text, _ = run("snapshot", str(out), "--seconds", "0.7")
    assert code == 0 and str(out) in text
    from PIL import Image
    with Image.open(out) as image:
        red, _, blue = image.convert("RGB").getpixel((32, 32))
    assert image.format == "JPEG" and blue > 180 and red < 80, "not the last frame"
    assert (tmp_path / "record.json.get").read_text() == "/api/stream.mp4?src=k1c"
    cleaned_up(go2rtc)


def test_the_child_gets_a_config_that_stays_local(go2rtc, with_video, run, tmp_path, monkeypatch):
    monkeypatch.setattr(camera, "local_address", lambda host: "192.0.2.77")
    assert run("snapshot", str(tmp_path / "o.jpg"), "--seconds", "0.5")[0] == 0
    config = go2rtc.seen()["config"]
    host, port = config["api"]["listen"].rsplit(":", 1)
    assert host == "127.0.0.1" and int(port) > 0
    assert config["api"].get("allow_paths") == ["/api/stream.mp4"], "the rest of the API must stay closed"
    assert config.get("app") == {"modules": ["api", "webrtc", "mp4"]}, "go2rtc would load more than the picture needs"
    assert all(config[k]["listen"] == "" for k in ("rtsp", "srtp", "webrtc"))
    assert config["webrtc"]["filters"] == {"ips": ["192.0.2.77"], "networks": ["udp4"]}
    assert config["webrtc"]["ice_servers"] == []
    assert config["streams"] == {"k1c": "webrtc:http://127.0.0.1:8000/call/webrtc_local#format=creality"}


def test_the_local_address_is_found_without_sending_anything(monkeypatch):
    sent, kinds = [], []
    real = socket.socket.connect

    def connect(self, address):
        kinds.append(self.type)
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    for name in ("send", "sendto", "sendall"):
        monkeypatch.setattr(socket.socket, name, lambda *a, **k: sent.append(a))
    assert camera.local_address("127.0.0.1") == "127.0.0.1"
    assert kinds == [socket.SOCK_DGRAM] and sent == []


def test_it_reads_for_14_seconds_unless_told():
    from k1c_cli.cli import parser
    assert parser().parse_args(["snapshot", "o.jpg"]).seconds == 14


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "x"])
def test_seconds_must_be_a_positive_number(go2rtc, run, tmp_path, value):
    assert run("snapshot", str(tmp_path / "o.jpg"), "--seconds", value)[0] == 2
    assert not go2rtc.record.exists()


def test_an_existing_file_is_refused(go2rtc, run, tmp_path):
    out = tmp_path / "o.jpg"
    out.write_text("keep me")
    code, _, err = run("snapshot", str(out))
    assert code == 1 and "already" in err and out.read_text() == "keep me" and not go2rtc.record.exists()


def test_a_dangling_link_is_not_written_through(go2rtc, run, tmp_path):
    out = tmp_path / "o.jpg"
    out.symlink_to(tmp_path / "elsewhere")
    assert run("snapshot", str(out))[0] == 1 and not (tmp_path / "elsewhere").exists()


def test_a_folder_that_is_not_there(go2rtc, run, tmp_path):
    assert run("snapshot", str(tmp_path / "no" / "o.jpg"))[0] == 1 and not go2rtc.record.exists()


@pytest.mark.parametrize("missing", ["av", "PIL"])
def test_the_camera_extra_is_refused_by_name(go2rtc, run, tmp_path, monkeypatch, missing):
    monkeypatch.setitem(sys.modules, missing, None)
    code, _, err = run("snapshot", str(tmp_path / "o.jpg"))
    assert code == 1 and {"av": "av", "PIL": "pillow"}[missing] in err.split() and "camera" in err
    assert not go2rtc.record.exists()


def test_go2rtc_missing_is_refused_by_name(run, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    code, _, err = run("--host", "127.0.0.1", "snapshot", str(tmp_path / "o.jpg"))
    assert code == 1 and "go2rtc" in err and "PATH" in err


def test_go2rtc_is_found_on_the_path(go2rtc, with_video, run, tmp_path, monkeypatch):
    monkeypatch.delenv("K1C_CONFIG")
    monkeypatch.setenv("PATH", str(go2rtc.path.parent))
    assert run("--host", "127.0.0.1", "snapshot", str(tmp_path / "o.jpg"), "--seconds", "0.5")[0] == 0
    cleaned_up(go2rtc)


@pytest.mark.parametrize("config,word", [
    ({"host": "127.0.0.1", "go2rtc": "/nowhere/go2rtc"}, "/nowhere/go2rtc"),
    ({"host": "127.0.0.1", "go2rtc": ""}, "go2rtc"), ({"host": "127.0.0.1", "go2rtc": 3}, "go2rtc"), ("junk", "JSON")])
def test_a_wrong_go2rtc_setting_is_not_silently_replaced(go2rtc, run, tmp_path, monkeypatch, config, word):
    (tmp_path / "config.json").write_text(config if isinstance(config, str) else json.dumps(config))
    monkeypatch.setenv("PATH", str(go2rtc.path.parent))
    code, _, err = run("--host", "127.0.0.1", "snapshot", str(tmp_path / "o.jpg"))
    assert code == 1 and word in err and not go2rtc.record.exists()


@pytest.mark.parametrize("mode", ["empty", "silent", "garbage", "error", "exit", "noapi"])
def test_no_frame_means_no_file(go2rtc, run, tmp_path, monkeypatch, mode):
    pytest.importorskip("av", reason="the camera extra (av) is not installed")
    monkeypatch.setenv("FAKE_MODE", mode)
    if mode == "noapi":
        monkeypatch.setattr(camera, "API_WAIT", 0.5)
    out = tmp_path / "o.jpg"
    code, _, err = run("snapshot", str(out), "--seconds", "0.5")
    assert code == 1 and "no frame" in err and not out.exists()
    cleaned_up(go2rtc)


def test_ctrl_c_ends_the_child(go2rtc, run, tmp_path, monkeypatch):
    pytest.importorskip("av", reason="the camera extra (av) is not installed")

    def interrupted(port, seconds):
        assert go2rtc.seen()["pid"]
        raise KeyboardInterrupt

    monkeypatch.setattr(camera, "read_stream", interrupted)
    out = tmp_path / "o.jpg"
    assert run("snapshot", str(out))[0] == 130 and not out.exists()
    cleaned_up(go2rtc)


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP])
def test_being_told_to_quit_ends_the_child(go2rtc, run, tmp_path, monkeypatch, number):
    pytest.importorskip("av", reason="the camera extra (av) is not installed")
    before = signal.signal(number, signal.SIG_DFL)  # even when the tests run under nohup

    def told_to_quit(port, seconds):
        assert signal.getsignal(number) not in (signal.SIG_DFL, signal.SIG_IGN), "the child would be left running"
        signal.raise_signal(number)
        time.sleep(1)

    monkeypatch.setattr(camera, "read_stream", told_to_quit)
    assert run("snapshot", str(tmp_path / "o.jpg"))[0] == 130
    after = signal.getsignal(number)
    signal.signal(number, before)
    assert after == signal.SIG_DFL, "the handler was not put back"
    cleaned_up(go2rtc)


def test_a_child_that_ignores_terminate_is_killed(go2rtc, with_video, run, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "stubborn")
    monkeypatch.setattr(camera, "KILL_WAIT", 0.3)
    assert run("snapshot", str(tmp_path / "o.jpg"), "--seconds", "0.5")[0] == 0
    cleaned_up(go2rtc)


def test_a_second_signal_does_not_cut_the_cleanup_short(go2rtc, run, tmp_path, monkeypatch):
    pytest.importorskip("av", reason="the camera extra (av) is not installed")
    before = signal.signal(signal.SIGTERM, signal.SIG_DFL)
    real_end = camera._end

    def told_to_quit():
        assert signal.getsignal(signal.SIGTERM) not in (signal.SIG_DFL, signal.SIG_IGN), "the child would be left running"
        signal.raise_signal(signal.SIGTERM)

    def end(child):
        told_to_quit()  # again, while the cleanup runs
        real_end(child)

    monkeypatch.setattr(camera, "read_stream", lambda port, seconds: told_to_quit())
    monkeypatch.setattr(camera, "_end", end)
    try:
        code = run("snapshot", str(tmp_path / "o.jpg"))[0]
    except KeyboardInterrupt:
        code = None
    finally:
        signal.signal(signal.SIGTERM, before)
    assert code == 130
    cleaned_up(go2rtc)


@pytest.mark.parametrize("version", ["1.9.11", "1.9.4", "1.8.99", "0.9.0"])
def test_an_old_go2rtc_is_refused_by_name(go2rtc, run, tmp_path, monkeypatch, version):
    monkeypatch.setenv("FAKE_VERSION", f"go2rtc version {version} (abc) linux/amd64")
    code, _, err = run("snapshot", str(tmp_path / "o.jpg"), "--seconds", "0.5")
    assert code == 1 and "go2rtc" in err and version in err and "1.9.12" in err and not go2rtc.record.exists()


@pytest.mark.parametrize("answer,status", [("", 0), ("something else", 0), ("go2rtc version 1.11.0", 1), ("hang", 0)])
def test_a_go2rtc_of_unknown_version_is_refused(go2rtc, run, tmp_path, monkeypatch, answer, status):
    monkeypatch.setenv("FAKE_VERSION", answer)
    monkeypatch.setenv("FAKE_VERSION_EXIT", str(status))
    monkeypatch.setattr(camera, "VERSION_WAIT", 0.5)
    code, _, err = run("snapshot", str(tmp_path / "o.jpg"), "--seconds", "0.5")
    assert code == 1 and "version" in err and "go2rtc" in err and not go2rtc.record.exists()


@pytest.mark.parametrize("version", ["1.9.12", "1.10.0", "2.0.0"])
def test_a_new_enough_go2rtc_is_used(go2rtc, with_video, run, tmp_path, monkeypatch, version):
    monkeypatch.setenv("FAKE_VERSION", f"go2rtc version {version}")
    assert run("snapshot", str(tmp_path / "o.jpg"), "--seconds", "0.5")[0] == 0


def test_an_error_while_decoding_ends_the_child(go2rtc, with_video, run, tmp_path, monkeypatch):
    def broken(*a):
        raise RuntimeError("boom")

    monkeypatch.setattr(camera, "last_frame", broken)
    out = tmp_path / "o.jpg"
    with pytest.raises(RuntimeError):
        run("snapshot", str(out), "--seconds", "0.5")
    assert not out.exists()
    cleaned_up(go2rtc)


def test_an_ipv6_printer_is_refused(go2rtc, run, tmp_path):
    code, _, err = run("--host", "2001:db8::1", "snapshot", str(tmp_path / "o.jpg"))
    assert code == 1 and "IPv4" in err and not go2rtc.record.exists()
