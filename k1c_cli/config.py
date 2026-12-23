"""Settings from the command line, the environment and the config file, and the action log."""
import ipaddress
import json
import os
import re
import shutil
import time

from . import Refused

_NAME_OR_IPV4 = re.compile(r"[A-Za-z0-9.-]+")
_IPV6_CHARS = re.compile(r"[A-Fa-f0-9:.]+")
_EXAMPLE = '{"host": "192.0.2.10"}'


def _folder(variable, default):
    return os.environ.get(variable) or os.path.expanduser(default)


def config_path():
    return os.environ.get("K1C_CONFIG") or os.path.join(_folder("XDG_CONFIG_HOME", "~/.config"), "k1c", "config.json")


def load():
    """The config file as (path, dict). The dict is None when there is no file."""
    path = config_path()
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return path, None
    except OSError as e:
        raise Refused(f"the config file {path} cannot be read ({e.strerror}); fix its permissions, or use --host")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise Refused(f"the config file {path} is not valid JSON; write it like {_EXAMPLE}, or use --host")
    if not isinstance(data, dict):
        raise Refused(f"the config file {path} is not a JSON object; write it like {_EXAMPLE}, or use --host")
    return path, data


def _valid_host(host):
    """A name or IPv4 address, or a whole IPv6 address. Nothing else can reach a URL or a config file."""
    if _NAME_OR_IPV4.fullmatch(host):
        return True
    if not _IPV6_CHARS.fullmatch(host):
        return False
    try:
        ipaddress.IPv6Address(host)
    except ValueError:
        return False
    return True


def _checked(host, source):
    if not _valid_host(host):
        raise Refused(f"the host from {source} is not a printer name or address: use letters, digits, dot and dash, "
                      "or an IPv6 address, with no port (set it with --host, $K1C_HOST or the config file)")
    return host


def host(option):
    """--host, then $K1C_HOST, then "host" in the config file."""
    if option is not None:
        return _checked(option, "--host")
    if os.environ.get("K1C_HOST"):
        return _checked(os.environ["K1C_HOST"], "$K1C_HOST")
    path, data = load()
    if data is None:
        raise Refused(f"no printer address: {path} does not exist; create it with {_EXAMPLE}, or use --host or $K1C_HOST")
    value = data.get("host")
    if not isinstance(value, str) or not value.strip():
        raise Refused(f'no printer address: "host" in {path} is not a non-empty string; write it like {_EXAMPLE}, '
                      "or use --host")
    return _checked(value, path)


def go2rtc():
    """The go2rtc program: "go2rtc" in the config file, else the one on PATH."""
    path, data = load()
    if data and "go2rtc" in data:
        value = data["go2rtc"]
        if not isinstance(value, str) or not value.strip():
            raise Refused(f'"go2rtc" in {path} must be the path of the go2rtc program; set it, or remove the line')
        program = os.path.abspath(os.path.expanduser(value))
        if not (os.path.isfile(program) and os.access(program, os.X_OK)):
            raise Refused(f'go2rtc is not a program that can be run at {value}; fix "go2rtc" in {path}')
        return program
    program = shutil.which("go2rtc")
    if not program:
        raise Refused(f'go2rtc was not found on PATH; install it, or set "go2rtc" in {path}')
    return os.path.abspath(program)


def log_path():
    return os.environ.get("K1C_LOG") or os.path.join(
        _folder("XDG_STATE_HOME", "~/.local/state"), "k1c", "actions.jsonl")


def write_log(action, who, detail):
    """Append one row. Raises OSError when it cannot be written."""
    path = log_path()
    row = {"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "user": os.environ.get("USER", "?"),
           "action": action, "yes_from": who, "detail": detail}
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
