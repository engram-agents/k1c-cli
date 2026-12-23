"""One still picture from the printer's camera, through a go2rtc child that only listens on this computer."""
import contextlib
import http.client
import io
import json
import os
import signal
import socket
import subprocess
import tempfile
import threading
import time

from . import Refused, Unreachable, config

CAMERA_PORT = 8000
API_WAIT = 5.0


def local_address(host):
    """The address of this computer on the way to the printer. A UDP connect sends nothing."""
    try:
        target = socket.getaddrinfo(host, CAMERA_PORT, socket.AF_INET, socket.SOCK_DGRAM)[0][4]
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(target)
            return s.getsockname()[0]
    except (OSError, UnicodeError) as e:
        raise Unreachable(f"{type(e).__name__}: {e}") from e


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def child_config(host, address, port):
    """go2rtc reads YAML, and JSON is valid YAML, so no value can break out of its string."""
    # allow_paths: other programs on this computer must not be able to use the rest of go2rtc's API meanwhile.
    return {"api": {"listen": f"127.0.0.1:{port}", "allow_paths": ["/api/stream.mp4"]},
            "rtsp": {"listen": ""}, "srtp": {"listen": ""},
            "webrtc": {"listen": "", "filters": {"ips": [address], "networks": ["udp4"]}, "ice_servers": []},
            "streams": {"k1c": f"webrtc:http://{host}:{CAMERA_PORT}/call/webrtc_local#format=creality"}}


@contextlib.contextmanager
def _quit_as_interrupt():
    """Make SIGTERM and SIGHUP unwind like Ctrl-C, so the child is ended."""
    previous, told = {}, []

    def handler(number, frame):
        if not told:  # a second signal must not cut the cleanup short
            told.append(number)
            raise KeyboardInterrupt

    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP"):
            number = getattr(signal, name, None)
            if number is not None and signal.getsignal(number) is not signal.SIG_IGN:
                previous[number] = signal.signal(number, handler)
    try:
        yield
    finally:
        for number, old in previous.items():
            signal.signal(number, old)


def _end(child):
    if child is None:
        return
    try:
        child.terminate()
        child.wait(3)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
    except BaseException:
        child.kill()
        child.wait()
        raise


def _wait_for_api(child, port, log_file):
    end = time.monotonic() + API_WAIT
    while True:
        if child.poll() is not None:
            with open(log_file, "rb") as f:
                said = f.read().decode("utf-8", "replace").strip().splitlines()
            raise Refused(f"no frame: go2rtc stopped before it was ready. {said[-1] if said else ''}".strip())
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            return
        except OSError:
            if time.monotonic() > end:
                raise Refused("no frame: go2rtc did not open its local address in time")
        time.sleep(0.05)


def read_stream(port, seconds):
    """What go2rtc's live mp4 sends in this many seconds."""
    end, data = time.monotonic() + seconds, bytearray()
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=seconds)
    try:
        connection.request("GET", "/api/stream.mp4?src=k1c")
        sock = connection.sock
        response = connection.getresponse()
        if response.status != 200:
            raise Refused(f"no frame: go2rtc answered HTTP {response.status}; is the printer on?")
        while (left := end - time.monotonic()) > 0:
            sock.settimeout(left)
            part = response.read1(65536)
            if not part:
                break
            data += part
    except (OSError, http.client.HTTPException):
        pass  # the time ran out, or the stream broke off: use what arrived
    finally:
        connection.close()
    return bytes(data)


def last_frame(data):
    """The last frame that decodes, or None. The first ones are often unusable."""
    import av

    frame = None
    if data:
        try:
            with av.open(io.BytesIO(data)) as video:
                for frame in video.decode(video=0):
                    pass
        except Exception:  # a cut-off stream ends in a decode error; keep the last good frame
            pass
    return frame


def _need_camera_extra():
    for module, package in (("av", "av"), ("PIL.Image", "pillow")):
        try:
            __import__(module)
        except ImportError:
            raise Refused(f"the python package {package} is missing; install the camera extra: "
                          "pip install 'k1c-cli[camera]'")


def _exists(out):
    return Refused(f"{out} already exists; choose a new name")


def snapshot(host, out, seconds):
    if os.path.lexists(out):
        raise _exists(out)
    if not os.path.isdir(os.path.dirname(out) or "."):
        raise Refused(f"the folder for {out} does not exist")
    if ":" in host:
        raise Refused("snapshot needs the printer's name or IPv4 address, not an IPv6 one")
    program = config.go2rtc()
    _need_camera_extra()
    address = local_address(host)
    port = _free_port()
    with _quit_as_interrupt(), tempfile.TemporaryDirectory(prefix="k1c-") as folder:
        config_file = os.path.join(folder, "go2rtc.yaml")
        with open(config_file, "w", encoding="utf-8") as f:
            json.dump(child_config(host, address, port), f)
        log_file = os.path.join(folder, "go2rtc.log")
        child = None
        try:
            with open(log_file, "wb") as log:
                try:
                    child = subprocess.Popen([program, "-config", config_file], cwd=folder, stdin=subprocess.DEVNULL,
                                             stdout=log, stderr=subprocess.STDOUT)
                except OSError as e:
                    raise Refused(f"go2rtc could not be started ({e.strerror}): {program}")
            _wait_for_api(child, port, log_file)
            data = read_stream(port, seconds)
        finally:
            _end(child)
        frame = last_frame(data)
        if frame is None:
            raise Refused("no frame: go2rtc sent no video that could be read; is the printer on?")
        picture = io.BytesIO()
        frame.to_image().save(picture, "JPEG", quality=92)
    _write_new(out, picture.getvalue())
    return f"saved {out} ({frame.width}x{frame.height})"


def _write_new(out, data):
    try:
        f = open(out, "xb")
    except FileExistsError:
        raise _exists(out)
    except OSError as e:
        raise Refused(f"cannot write {out}: {e.strerror}")
    try:
        with f:
            f.write(data)
    except BaseException as e:
        os.unlink(out)
        if isinstance(e, OSError):
            raise Refused(f"cannot write {out}: {e.strerror}")
        raise
