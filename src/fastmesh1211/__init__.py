"""FastMesh1211: a private-network API endpoint for personal agents."""
from __future__ import annotations

import sys

__version__ = "0.10.48"
VERSION = __version__

MODES = ("window", "tray", "service", "help", "version", "selftest")


def parse_mode(argv: list[str] | None = None) -> str:
    """Map CLI arguments to a run mode.

    Lives here (not control.py) so --version/--help and the mode
    dispatch don't import the whole control stack first.
    No arguments opens the main window (double-click behaviour);
    ``--tray`` starts hidden in the system tray (logon autostart);
    ``--service`` is the old headless service-only mode.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if "--selftest" in args:
        return "selftest"
    if "--service" in args:
        return "service"
    if "--tray" in args:
        return "tray"
    if "--help" in args or "-h" in args:
        return "help"
    if "--version" in args or "-V" in args:
        return "version"
    return "window"
