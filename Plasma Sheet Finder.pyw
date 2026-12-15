# Double-click this file to start Plasma Sheet Finder without a console window.
# (.pyw files run with pythonw.exe, which has no black cmd window.)
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import plasma_sheet_finder  # noqa: E402

plasma_sheet_finder.main()
