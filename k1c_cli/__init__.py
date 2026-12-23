"""k1c: a small command-line tool for a Creality K1C 3D printer. Not affiliated with Creality."""

__version__ = "0.1.0"


class Refused(Exception):
    """The request was not carried out, and no command or file was sent to the printer."""


class Unreachable(Exception):
    """No contact with the printer, and no command or file was sent to it."""


class NotConfirmed(Exception):
    """A command or a file was sent, but the printer has not shown that it took effect."""
