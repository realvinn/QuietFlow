"""Double-click / autostart launcher: runs SQF without a console window (use the venv's pythonw)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sqf.__main__ import main  # noqa: E402

sys.exit(main())
