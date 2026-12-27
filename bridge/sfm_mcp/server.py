"""sfm-mcp: MCP server (stdio) that relays tool calls to sfm_claude_bridge.py running inside
Source Filmmaker, over TCP 127.0.0.1:9877 with newline-delimited JSON.

Never print to stdout here: stdout is the MCP transport. Log to stderr.

Coordinates are Source units (inches); X forward, Y left, Z up; quaternions [x, y, z, w].
Euler angles, where accepted, are Source QAngle [pitch, yaw, roll] in degrees.
"""
from __future__ import annotations

import json
import math
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP, Image

HERE = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = int(os.environ.get("SFM_BRIDGE_PORT", "9877"))
TOKEN_FILE = Path(os.environ.get("SFM_BRIDGE_TOKEN_FILE", HERE.parent / "token.txt"))
DEFAULT_TIMEOUT = float(os.environ.get("SFM_BRIDGE_TIMEOUT", "15"))
SLOW_TIMEOUT = 180.0  # map loads / saves freeze SFM's main thread for a while

NOT_RUNNING = ("SFM bridge is not running. Open Source Filmmaker, then Scripts > Claude > "
               "Start Claude Bridge (and make sure a session is open).")


class BridgeError(RuntimeError):
    pass


def _token() -> str:
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        raise BridgeError(f"token file {TOKEN_FILE} not found. {NOT_RUNNING} "
                          "(the bridge creates it on first start)") from None


def call(cmd: str, args: dict | None = None, timeout: float = DEFAULT_TIMEOUT) -> Any:
    """Send one request to the bridge and return its `result`, raising BridgeError on failure."""
    req = {"token": _token(), "cmd": cmd, "args": {k: v for k, v in (args or {}).items()},
           "deadline": time.time() + timeout}
    try:
        sock = socket.create_connection((HOST, PORT), timeout=3)
    except (ConnectionRefusedError, TimeoutError, OSError) as e:
        raise BridgeError(f"{NOT_RUNNING} ({e.__class__.__name__}: {e})") from None
    try:
        sock.settimeout(timeout)
        sock.sendall((json.dumps(req) + "\n").encode("utf-8"))
        buf = bytearray()
        while not buf.endswith(b"\n"):
            try:
                chunk = sock.recv(1 << 20)
            except TimeoutError:
                raise BridgeError(
                    f"SFM did not answer within {timeout:.0f}s; it is probably busy (loading a map, "
                    "a modal dialog, or a long script). The request was not run if SFM was still busy "
                    "when it expired. Try again shortly.") from None
            except OSError as e:
                raise BridgeError(f"connection to SFM lost ({e}); SFM may have closed or crashed. "
                                  f"{NOT_RUNNING}") from None
            if not chunk:
                break
            buf += chunk
    finally:
        sock.close()
    if not buf:
        raise BridgeError("bridge closed the connection without replying")
    resp = json.loads(buf.decode("utf-8"))
    if not resp.get("ok"):
        parts = [resp.get("error") or "unknown error"]
        if resp.get("stdout"):
            parts.append("stdout:\n" + resp["stdout"])
        if resp.get("traceback"):
            parts.append(resp["traceback"])
        raise BridgeError("\n".join(parts))
    if resp.get("stdout"):
        return {"result": resp.get("result"), "stdout": resp["stdout"]}
    return resp.get("result")


# ----------------------------------------------------------------------------- math

def euler_to_quat(pitch: float, yaw: float, roll: float) -> list[float]:
    """Source engine AngleQuaternion (QAngle degrees -> [x, y, z, w])."""
    p, y, r = (math.radians(a) * 0.5 for a in (pitch, yaw, roll))
    sp, cp = math.sin(p), math.cos(p)
    sy, cy = math.sin(y), math.cos(y)
    sr, cr = math.sin(r), math.cos(r)
    srcp, crsp = sr * cp, cr * sp
    crcp, srsp = cr * cp, sr * sp
    return [srcp * cy - crsp * sy,
            crsp * cy + srcp * sy,
            crcp * sy - srsp * cy,
            crcp * cy + srsp * sy]


def quat_to_euler(q: list[float]) -> list[float]:
    """Source engine QuaternionAngles ([x,y,z,w] -> [pitch, yaw, roll] degrees)."""
    x, y, z, w = q
    m00 = 1 - 2 * (y * y + z * z)
    m10 = 2 * (x * y + w * z)
    m20 = 2 * (x * z - w * y)
    m21 = 2 * (y * z + w * x)
    m22 = 1 - 2 * (x * x + y * y)
    m01 = 2 * (x * y - w * z)
    m11 = 1 - 2 * (x * x + z * z)
    xy = math.hypot(m00, m10)
    pitch = math.degrees(math.atan2(-m20, xy))
    if xy > 0.001:
        yaw = math.degrees(math.atan2(m10, m00))
        roll = math.degrees(math.atan2(m21, m22))
    else:
        yaw = math.degrees(math.atan2(-m01, m11))
        roll = 0.0
    return [round(pitch, 4), round(yaw, 4), round(roll, 4)]


def _add_euler(res: Any) -> Any:
    """Annotate orientation quaternions in bridge results with Source Euler angles."""
    if isinstance(res, dict) and "result" in res and "stdout" in res:
        res["result"] = _add_euler(res["result"])
        return res
    if not isinstance(res, dict):
        return res
    ch = res.get("channels", {}).get("orientation")
    if ch:
        for layer in ch.get("layers", []):
            layer["keys"] = [k + [quat_to_euler(k[2])] if isinstance(k[2], list) and len(k[2]) == 4
                             else k for k in layer["keys"]]
        ch["key_format"] = "[shot_time, log_time, quat xyzw, euler pitch/yaw/roll]"
    o = res.get("orientation")
    if isinstance(o, dict) and isinstance(o.get("stored"), list) and len(o["stored"]) == 4:
        o["stored_euler"] = quat_to_euler(o["stored"])
    ev = res.get("evaluated") if "evaluated" in res else res
    vo = ev.get("valueOrientation") if isinstance(ev, dict) else None
    if isinstance(vo, list) and len(vo) == 4:
        ev["valueOrientation_euler"] = quat_to_euler(vo)
    return res


def _quat(orientation: list[float] | None) -> list[float] | None:
    if orientation is None:
        return None
    if len(orientation) == 3:
        return euler_to_quat(*orientation)
    if len(orientation) == 4:
        return [float(v) for v in orientation]
    raise ValueError("orientation must be [x,y,z,w] quaternion or [pitch,yaw,roll] degrees")


def _vec3(position: list[float] | None) -> list[float] | None:
    if position is None:
        return None
    if len(position) != 3:
        raise ValueError("position must be [x, y, z]")
    return [float(v) for v in position]


# ----------------------------------------------------------------------------- tools

mcp = FastMCP(
    "sfm",
    instructions=(
        "Drive Source Filmmaker (SFM) through a bridge script running inside SFM. "
        "Units are Source units (inches); X forward, Y left, Z up; quaternions [x,y,z,w]; "
        "Euler angles are Source [pitch, yaw, roll] degrees. Times are shot-local seconds. "
        "SFM embeds Python 2.7 (no f-strings). If a typed tool fails, run_python is the escape "
        "hatch (modules vs, sfm, sfmApp, sfmUtils, QtCore, QtGui are preloaded)."),
)


@mcp.tool()
def bridge_status() -> Any:
    """Check the bridge is reachable; returns SFM's Python version and request count."""
    return call("ping", timeout=5)


@mcp.tool()
def run_python(code: str, reset_namespace: bool = False, undo: bool = True,
               timeout_s: float = 30) -> Any:
    """Run Python 2.7 code on SFM's main thread in a persistent namespace (vs, sfm, sfmApp,
    sfmUtils, QtCore, QtGui, bridge preloaded). A single expression returns its value; otherwise
    assign to `result`. print output is captured and returned as stdout. Vectors/quaternions are
    returned as lists, other SFM objects as repr().
    SFM notes: element attributes of scalar/string/array type come back as CDmAttribute (use
    .GetValue()/.SetValue()); element-typed attributes come back as the element. The code runs
    inside an undo scope (one Ctrl+Z in SFM) - editing elements outside one makes SFM assert
    "Error in the undo system" and quit. Set undo=False only for app-level calls that manage
    their own (sfmApp.LoadMap/OpenDocument/SaveDocument)."""
    return call("run_python", {"code": code, "reset": reset_namespace, "undo": undo},
                timeout=timeout_s)


@mcp.tool()
def probe_api(modules: list[str] | None = None) -> Any:
    """List the names in SFM's Python modules (default: sfm, sfmApp, sfmUtils, vs) to discover
    the scripting API."""
    return call("probe", {"names": modules})


@mcp.tool()
def console(command: str, wait_ms: int = 300) -> Any:
    """Run an SFM/engine console command (sfmApp.ExecuteGameCommand), e.g. 'fog_override 1',
    'fog_start 0', 'fog_end 2000', 'fog_color 20 25 30', 'mat_fullbright 0', 'path'. Returns the
    text the command added to SFM's console panel (read after `wait_ms`)."""
    return call("console", {"command": command, "wait_ms": wait_ms})


@mcp.tool()
def console_output(lines: int = 60) -> Any:
    """The last `lines` lines of SFM's console panel (errors, script output, map load logs)."""
    return call("console_output", {"lines": lines})


@mcp.tool()
def get_scene() -> Any:
    """Session file, current map, framerate, shots, animation sets (name, model path, root
    position/orientation) and cameras."""
    return call("get_scene")


@mcp.tool()
def load_map(bsp_name: str) -> Any:
    """Load a map into the session (sfmApp.LoadMap), e.g. 'sfm_sp_a2_core' or
    'sfm_sp_a2_core_nofog'. The session stores it on the movie clip. Returns immediately; the
    load runs afterwards (SFM is unresponsive meanwhile) - check console_output / get_scene."""
    return call("load_map", {"bsp_name": bsp_name}, timeout=SLOW_TIMEOUT)


@mcp.tool()
def open_session(path: str) -> Any:
    """Open a session .dmx (absolute path, e.g. under game/usermod/elements/sessions). Unsaved
    changes in the current session are lost - save_session first if needed. Loading continues
    after this returns; an error may pop up a dialog in SFM."""
    return call("open_session", {"path": path}, timeout=SLOW_TIMEOUT)


@mcp.tool()
def add_model(model_path: str, name: str | None = None, position: list[float] | None = None,
              orientation: list[float] | None = None) -> Any:
    """Create an animation set for a model (e.g. 'models/npcs/glados/glados_animation.mdl') and
    optionally set its root transform. position [x,y,z]; orientation [x,y,z,w] or
    [pitch,yaw,roll] degrees.
    KNOWN LIMITATION: SFM's sfm.CreateModel only works in its own animation-set script context,
    so from the bridge it currently fails. Ask the user to add the model in SFM (Animation Set
    Editor '+' > Create Animation Set for New Model), then use list_controls / set_transform."""
    return call("add_model", {"model_path": model_path, "name": name,
                              "position": _vec3(position), "orientation": _quat(orientation)},
                timeout=60)


@mcp.tool()
def set_transform(animset: str, control: str = "rootTransform", position: list[float] | None = None,
                  orientation: list[float] | None = None, time: float | None = None,
                  evaluate: bool = True) -> Any:
    """Key a transform control of an animation set ('rootTransform' for models, 'transform' for
    camera animation sets). `time` is SHOT-local seconds (None = current head time); the bridge
    converts it to the channel log's clip time. Each key is read back from the log (error if it was
    not stored); with evaluate=True the head moves to `time` and the control's evaluated value is
    returned. orientation [x,y,z,w] or [pitch,yaw,roll] degrees. One Ctrl+Z in SFM per call."""
    return _add_euler(call("set_transform", {"animset": animset, "control": control,
                                             "position": _vec3(position),
                                             "orientation": _quat(orientation),
                                             "time": time, "evaluate": evaluate}))


@mcp.tool()
def set_control(animset: str, control: str, value: float, time: float | None = None,
                evaluate: bool = True) -> Any:
    """Key a scalar (flex / slider) control, usually 0..1, at SHOT-local `time` seconds
    (None = head). Read back and evaluated like set_transform."""
    return call("set_control", {"animset": animset, "control": control, "value": value,
                                "time": time, "evaluate": evaluate})


@mcp.tool()
def get_keys(animset: str, control: str = "transform", channel: str = "both",
             start_s: float | None = None, end_s: float | None = None, max_keys: int = 400) -> Any:
    """List the keys of a control's channel logs: per layer, [shot_time, log_time, value]
    (orientation keys also get Euler pitch/yaw/roll). channel: 'both', 'position',
    'orientation' or 'value'. start_s/end_s filter by shot time."""
    return _add_euler(call("get_keys", {"animset": animset, "control": control, "channel": channel,
                                        "start_s": start_s, "end_s": end_s, "max_keys": max_keys}))


@mcp.tool()
def remove_keys(animset: str, control: str = "transform", from_s: float | None = None,
                to_s: float | None = None, channel: str = "both") -> Any:
    """Remove keys whose SHOT time is in [from_s, to_s] (None = open end; both None = all keys)
    from a control's channel logs. One Ctrl+Z in SFM."""
    return call("remove_keys", {"animset": animset, "control": control, "from_s": from_s,
                                "to_s": to_s, "channel": channel})


@mcp.tool()
def get_pose(animset: str, control: str = "transform", time: float | None = None) -> Any:
    """Move the playhead to SHOT-local `time` (None = stay) and return the control's evaluated
    position/orientation/value - what SFM will actually show at that time."""
    return _add_euler(call("get_pose", {"animset": animset, "control": control, "time": time}))


@mcp.tool()
def set_shot_camera(animset: str) -> Any:
    """Make the current shot render through the camera of this camera animation set (the shot's
    camera can differ from the one you are keying)."""
    return call("set_shot_camera", {"animset": animset})


@mcp.tool()
def list_controls(animset: str, filter: str | None = None) -> Any:
    """List an animation set's controls (bones, flexes) with current values. `filter` is a
    case-insensitive substring."""
    return call("list_controls", {"animset": animset, "filter": filter})


@mcp.tool()
def save_session(path: str | None = None, keep_current: bool = True) -> Any:
    """Save the session. With `path` and keep_current=True (default): save to the current file and
    copy it to `path` (the open session keeps its file). keep_current=False is Save As: the open
    session is re-pointed to `path` and later saves go there."""
    return call("save_session", {"path": path, "keep_current": keep_current}, timeout=SLOW_TIMEOUT)


@mcp.tool()
def import_camera_animation(dmx_path: str, camera: str = "camera1") -> Any:
    """Import a camera animation DMX (from the Blender pipeline) onto a camera."""
    return call("import_camera_animation", {"dmx_path": dmx_path, "camera": camera}, timeout=60)


@mcp.tool()
def render_sequence(out_dir: str, width: int = 1280, height: int = 720, start_s: float | None = None,
                    end_s: float | None = None, motion_blur: bool = False, dof: bool = False) -> Any:
    """Render the movie to an image sequence (replaces File > Export > Movie)."""
    return call("render_sequence", {"out_dir": out_dir, "width": width, "height": height,
                                    "start_s": start_s, "end_s": end_s, "motion_blur": motion_blur,
                                    "dof": dof}, timeout=3600)


@mcp.tool()
def viewport_screenshot(target: str = "viewport", max_width: int = 1280, settle_ms: int = 400) -> Image:
    """Capture SFM's viewport (target='viewport'; switches to the Primary Viewport tab first),
    the console tab (target='console') or the whole window (target='window') as PNG.
    It is a screen grab, so the SFM window must be visible and not covered by other windows."""
    res = call("viewport_screenshot", {"target": target, "max_width": max_width,
                                       "settle_ms": settle_ms})
    if isinstance(res, dict) and "result" in res:
        res = res["result"]
    return Image(path=res["path"])


@mcp.tool()
def bridge_restart() -> Any:
    """Reload sfm_claude_bridge.py from disk inside SFM and restart the listener (after edits)."""
    out = call("bridge_restart", timeout=5)
    time.sleep(1.0)
    return {"restart": out, "after": call("ping", timeout=10)}


def main() -> None:
    print(f"sfm-mcp: relaying to {HOST}:{PORT}", file=sys.stderr)
    mcp.run()


if __name__ == "__main__":
    main()
