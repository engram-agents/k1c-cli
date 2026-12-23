"""Read what a sliced file asks of the printer. Only the START_PRINT line's two temperatures are limited."""
import os
import re

from . import Refused

MAX_NOZZLE_C = 300
MAX_PLATE_C = 100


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

    facts = {"nozzle_C": find(r"^START_PRINT.*EXTRUDER_TEMP=([0-9]+)"), "plate_C": find(r"^START_PRINT.*BED_TEMP=([0-9]+)"),
             "time": find(r"^; estimated printing time \(normal mode\) = (.+)$"),
             "grams": find(r"^; total filament used \[g\] = (.+)$"), "layers": find(r"^; total layers count = ([0-9]+)"),
             "height_mm": find(r"^; max_z_height: (.+)$"), "filament": find(r"^; filament_type = (.+)$"),
             "printer": find(r"^; printer_model = (.+)$")}
    missing = [k for k in ("nozzle_C", "plate_C") if not facts[k]]
    if missing:
        raise Refused(f"{name} has no START_PRINT with {', '.join(missing)}: not sliced for this printer?")
    for key, limit in (("nozzle_C", MAX_NOZZLE_C), ("plate_C", MAX_PLATE_C)):
        digits = facts[key].lstrip("0") or "0"
        if len(digits) > 4 or int(digits) > limit:
            raise Refused(f"{name}: temperature out of range for this printer ({key} is above {limit})")
    return facts, data
