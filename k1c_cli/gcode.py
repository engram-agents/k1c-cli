"""Read what a sliced file asks of the printer. Only the temperatures on START_PRINT lines are limited."""
import os
import re

from . import Refused

MAX_NOZZLE_C = 300
MAX_PLATE_C = 100


def _start_temperatures(name, text):
    """The hottest nozzle and plate of all START_PRINT commands. Every one must be complete and in range.

    Comments never count. Names are read in any case, as the printer's firmware does.
    """
    lines = []
    for raw in text.split("\n"):
        command = raw.split(";", 1)[0].split()
        if command and command[0].upper() == "START_PRINT":
            lines.append(command[1:])
    if not lines:
        raise Refused(f"{name} has no START_PRINT command: not sliced for this printer?")
    hottest = []
    for key, limit in (("EXTRUDER_TEMP", MAX_NOZZLE_C), ("BED_TEMP", MAX_PLATE_C)):
        found = []
        for words in lines:
            values = [w.split("=", 1)[1] for w in words if w.upper().startswith(key + "=")]
            if not values or not all(re.fullmatch(r"[0-9]+(\.[0-9]*)?", v) for v in values):
                raise Refused(f"{name}: a START_PRINT line has no plain number for {key}")
            found += values
        top = max(found, key=float)
        if float(top) > limit:
            raise Refused(f"{name}: temperature out of range for this printer (START_PRINT asks {key} above {limit})")
        hottest.append(top)
    return hottest


def check(path):
    """Return (facts, the file's bytes), or refuse the file."""
    name = os.path.basename(path) or path
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise Refused(f"cannot read {path}: {e.strerror}")
    if not data:
        raise Refused(f"{name} is empty")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Refused(f"{name} is not UTF-8 text: is it a G-code file?")
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    def find(pattern):
        m = re.search(pattern, text, re.M)
        return m.group(1).strip() if m else None

    nozzle, plate = _start_temperatures(name, text)
    facts = {"nozzle_C": nozzle, "plate_C": plate,
             "time": find(r"^; estimated printing time \(normal mode\) = (.+)$"),
             "grams": find(r"^; total filament used \[g\] = (.+)$"), "layers": find(r"^; total layers count = ([0-9]+)"),
             "height_mm": find(r"^; max_z_height: (.+)$"), "filament": find(r"^; filament_type = (.+)$"),
             "printer": find(r"^; printer_model = (.+)$")}
    return facts, data
