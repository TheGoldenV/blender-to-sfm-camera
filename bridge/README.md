# SFM connector (MCP) for Claude

```
Claude ──MCP stdio──► sfm_mcp/server.py (Py3, .venv) ──TCP 127.0.0.1:9877 JSON lines──► sfm_claude_bridge.py inside SFM (Py2.7.5 + PySide 1.2)
```

- `sfm_claude_bridge.py` — runs inside SFM; polled by a QTimer on the main thread (40 ms). Binds 127.0.0.1 only,
  requires the token in `token.txt` (created on first start). Requests carry a deadline: if SFM was busy past it,
  the request is dropped (not run late).
- Menu (the scripts in `menu/`): Scripts > Claude > Start / Stop / Restart Claude Bridge.
- `sfm_mcp/server.py` — FastMCP (mcp 1.x, pinned in `requirements.txt`; mcp 2.x renamed FastMCP).
- Port override: `bridge_config.json` `{"port": 9877}` (bridge) and env `SFM_BRIDGE_PORT` (server).

## Install
1. Copy this folder to `<SFM>\game\claude_connector`.
2. Copy `menu\*.py` to `<SFM>\game\platform\scripts\sfm\mainmenu\Claude\` and set the folder path in each.
3. Create the environment for the server: `python -m venv .venv`, then `.venv\Scripts\pip install -r requirements.txt`.
4. In SFM: Scripts > Claude > Start Claude Bridge. The first start writes `token.txt`. Keep it private: anyone
   who has it and can reach the port on this PC can run Python inside SFM.

## Register
Claude Code:
```
claude mcp add -s user sfm -- "<SFM>\game\claude_connector\.venv\Scripts\python.exe" "<SFM>\game\claude_connector\sfm_mcp\server.py"
```
Claude desktop app (`%APPDATA%\Claude\claude_desktop_config.json`, inside `"mcpServers"`), then restart the app:
```json
"sfm": {
  "command": "C:\\path\\to\\SourceFilmmaker\\game\\claude_connector\\.venv\\Scripts\\python.exe",
  "args": ["C:\\path\\to\\SourceFilmmaker\\game\\claude_connector\\sfm_mcp\\server.py"]
}
```

## Tests
```
.venv\Scripts\python -m pytest tests -q
```
Unit tests use a fake bridge; integration tests host the real bridge in SFM's bundled Python 2.7 with stub SFM modules.

## Live status (tested in SFM 2026-11-29, Python 2.7.5 / PySide 1.2.0)
Works: `bridge_status`, `get_scene`, `console` (+ captured output), `console_output`, `run_python`, `probe_api`,
`viewport_screenshot`, `save_session`, `open_session`, `load_map`, `list_controls`, `set_transform`,
`get_keys`, `remove_keys`, `get_pose`, `set_shot_camera`, `bridge_restart` (hot reload from disk).
Keyframe fixes verified live on a test session: get_keys read the expected
148 position / 3 rotation keys; a key at shot 4.0 s landed at log 9.0 s for both position and orientation and
was read back; shot 3.3 s evaluated halfway; one call = one Ctrl+Z (Redo is Ctrl+Shift+Z); remove_keys restored
148/3. `save_session(keep_current=True)` is new and not yet tested live.
Not working: `add_model` — `sfm.CreateModel` returns None outside SFM's own animation-set script context (even
for `models/player/heavy.mdl`; a Scripts-menu click doesn't provide it either). Workaround: `add_model()` in `../sfm/claude_sfm_tools.py`, or add it in the
Animation Set Editor (`+` > Create Animation Set for New Model), then pose with `list_controls`/`set_transform`.
Not yet tested live: `set_control` (flex sliders), `import_camera_animation` (no API found yet),
`render_sequence` (not scripted; use File > Export > Movie).
GLaDOS body: `models/npcs/glados/glados_animation.mdl` (44 controls; root `rootTransform`).

Since then, `../sfm/claude_sfm_tools.py` added what this list calls missing: adding models and cameras, keying a
camera path and exporting the movie.

## Keyframes (2026-11-29 fixes)
- Public times are **shot-local seconds**. Channel logs are in the animation set's `DmeChannelsClip` time,
  whose timeFrame usually starts at −5 s: `log = (shot − clip.start) * clip.scale + clip.offset` (shot 0 → log 5).
  The old bridge passed shot time straight to the log, so keys landed 5 s before the shot.
- Keys are written with `log.InsertKey`, not `SetKey`: `SetKey` drops "redundant" keys (equal to their
  neighbours), which is how identical orientation keys disappeared. Every write is read back from the layer and
  the tool fails if the key isn't there.
- `set_transform`/`set_control` no longer write the target transform directly (the channel overwrites it).
- Evaluation (`get_pose`, `evaluate=True`): the channel log evaluated at the time (`log.GetValue`) is
  authoritative. Control values are only refreshed from channels in the Motion/Graph Editor; in the Clip Editor
  they stay stale, so results carry `control_in_sync`.
- The shot renders through `shot.camera`, which can differ from the camera you key: use `set_shot_camera`.
- `save_session(path)` used to be Save As (re-pointed the open session). Default is now `keep_current=True`:
  save the current file, copy it to `path`.
- `bridge_requests.log` (next to the bridge) is a write-ahead log: each request is fsync'd before it runs, so
  after a crash the last `REQ` without an `END` is the culprit. (The 13:00 probe crash predates it; suspects:
  `layer.GetKeyCurveType`, `clip.ToChildMediaTime`, `clip.GetValue('channels').Count()`.)
- Still open: creating cameras/animation sets from script (`sfm.CreateAnimationSet` returns None, like
  `CreateModel`); `import_camera_animation`.

## SFM scripting facts learned the hard way
- **Edit only inside an undo scope.** Changing elements from a timer callback without one makes SFM show
  "Error in the undo system!" and quit. The bridge wraps editing commands in `vs.CUndoScopeGuard`.
- `sfmApp.SetTimelineMode(1)` is "Preview" (0 Off, 1 Preview, 2 Motion Editor, 3 Clip Editor, 4 Graph Editor).
- SWIG wants byte `str`, not `unicode` (the bridge converts JSON strings).
- Scalar/string/array attributes come back as `CDmAttribute` (`.GetValue()`/`.SetValue()`); element-typed
  attributes come back as the element (or None).
- The session's map is on the movie clip (`sfmApp.GetMovie().mapname`, e.g. `sfm_sp_a2_core.bsp`), not the shot.
- Session file: `vs.g_pDataModel.GetFileName(sfmApp.GetDocumentRoot().GetFileId())`.
- `sfmApp.SaveDocument()` returns 0 even on success (the bridge checks the file's mtime). `OpenDocument` and
  `LoadMap` return at once and load afterwards; passing their `forceSilent` argument breaks the binding.
- `sfm.GetCurrentShot()` is None for bridge calls; use `sfmApp.GetShotAtCurrentTime()`.
- PySide 1.2 can invalidate wrappers of C++ widgets between `findChildren()` calls: read values in one pass.
- `QPixmap.grabWindow` captures the D3D viewport fine (screen grab: window must be visible). In Motion Editor with
  no camera in the shot the viewport is black; Clip Editor shows the work camera.
- SFM only scans `mainmenu\` at startup. Its new-session dialog can open on the other monitor or behind the window.
- Launching via `steam://rungameid/1840` sometimes didn't start SFM; running `game\sfm.exe` directly works.

## Autostart (optional)
Append to `<SFM>\game\usermod\scripts\sfm\sfm_init.py` (keep a backup of the file):
```python
import sys
sys.path.insert(0, r"C:\path\to\SourceFilmmaker\game\claude_connector")
import sfm_claude_bridge
sfm_claude_bridge.start()
```
