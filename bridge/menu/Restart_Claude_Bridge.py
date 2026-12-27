import sys
_d = r"C:\path\to\SourceFilmmaker\game\claude_connector"  # edit: the folder holding sfm_claude_bridge.py
if _d not in sys.path:
    sys.path.insert(0, _d)
import sfm_claude_bridge
sfm_claude_bridge.restart()

