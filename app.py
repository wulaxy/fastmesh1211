"""Portable entry point (source checkout / deployed folder).

The implementation lives in src/fastmesh1211; this shim lets a plain
folder deployment keep launching `python app.py` / `pythonw app.py`.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from fastmesh1211.__main__ import main

if __name__ == "__main__":
    main()
