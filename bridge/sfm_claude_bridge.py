# -*- coding: utf-8 -*-
"""Claude bridge for Source Filmmaker (runs INSIDE SFM: Python 2.7 + PySide/Qt4).

Listens on 127.0.0.1:<port> for newline-delimited JSON requests from the sfm-mcp
server and executes them on SFM's main (UI) thread, polled from a QTimer.

Request : {"token": str, "cmd": str, "args": {...}, "deadline": epoch_seconds}
Response: {"ok": bool, "result": any, "stdout": str, "error": str, "traceback": str}

Started from SFM's menu: Scripts > Claude > Start Claude Bridge
(the menu script inserts this folder into sys.path and calls start()).
Keep this file Python 2.7 compatible (no f-strings, no print() keyword args).
"""

import os
import sys
import json
import time
import math
import errno
import socket
import traceback
import binascii
from StringIO import StringIO

from PySide import QtCore, QtGui

HOST = "127.0.0.1"
DEFAULT_PORT = 9877
POLL_MS = 40
MAX_REQUEST_BYTES = 32 * 1024 * 1024
CLIENT_TIMEOUT_S = 5.0
HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "bridge_config.json")
TOKEN_PATH = os.path.join(HERE, "token.txt")

# Module state survives reload() (reload re-runs the module in the same dict).
try:
    _state
except NameError:
    _state = {"sock": None, "timer": None, "port": None, "ns": None, "requests": 0}


def _log(msg):
    try:
        sys.__stdout__.write("[claude-bridge] %s\n" % msg)
    except Exception:
        pass
    try:
        print "[claude-bridge] %s" % msg
    except Exception:
        pass


# --------------------------------------------------------------------------- config

def _load_token():
    if not os.path.exists(TOKEN_PATH):
        tok = binascii.hexlify(os.urandom(24))
        f = open(TOKEN_PATH, "w")
        try:
            f.write(tok)
        finally:
            f.close()
        return tok
    f = open(TOKEN_PATH, "r")
    try:
        return f.read().strip()
    finally:
        f.close()


def _load_port():
    try:
        f = open(CONFIG_PATH, "r")
        try:
            return int(json.load(f).get("port", DEFAULT_PORT))
        finally:
            f.close()
    except Exception:
        return DEFAULT_PORT


def _const_eq(a, b):
    if len(a) != len(b):
        return False
    r = 0
    for x, y in zip(a, b):
        r |= ord(x) ^ ord(y)
    return r == 0


# --------------------------------------------------------------------------- lifecycle

def is_running():
    return _state.get("sock") is not None


def start(port=None):
    """Start listening. No-op if already running in this SFM process."""
    if is_running():
        _log("already running on %s:%s" % (HOST, _state["port"]))
        return False
    port = int(port or _load_port())
    _load_token()  # create token file on first start
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    excl = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
    if excl is not None:
        try:
            s.setsockopt(socket.SOL_SOCKET, excl, 1)
        except Exception:
            pass
    try:
        s.bind((HOST, port))
    except socket.error, e:
        s.close()
        _log("could not bind %s:%s (%s) - is another SFM/bridge already using it?" % (HOST, port, e))
        raise
    s.listen(16)
    s.setblocking(0)
    timer = QtCore.QTimer()
    timer.setInterval(POLL_MS)
    timer.timeout.connect(_poll)
    _state["sock"] = s
    _state["timer"] = timer  # keep a reference or Qt garbage-collects it
    _state["port"] = port
    timer.start()
    _wal("START port=%s pid=%s" % (port, os.getpid()))
    _log("listening on %s:%s (token in %s)" % (HOST, port, TOKEN_PATH))
    return True


def stop():
    t = _state.get("timer")
    if t is not None:
        try:
            t.stop()
            t.timeout.disconnect(_poll)
        except Exception:
            pass
    s = _state.get("sock")
    if s is not None:
        try:
            s.close()
        except Exception:
            pass
    was = s is not None
    _state["sock"] = None
    _state["timer"] = None
    _state["port"] = None
    if was:
        _log("stopped")
    return was


def restart():
    """Stop, reload this module from disk, start again (picks up code edits)."""
    port = _state.get("port")
    stop()
    mod = reload(sys.modules[__name__])
    mod.start(port)
    return mod


# --------------------------------------------------------------------------- socket loop

def _poll():
    s = _state.get("sock")
    if s is None or _state.get("busy"):
        return  # re-entrancy guard: LoadMap/OpenDocument/etc. pump events mid-command
    _state["busy"] = True
    try:
        _poll_inner(s)
    finally:
        _state["busy"] = False


def _poll_inner(s):
    for _ in range(8):
        try:
            conn, addr = s.accept()
        except socket.error, e:
            if e.args and e.args[0] in (errno.EWOULDBLOCK, errno.EAGAIN, 10035):
                return
            _log("accept error: %s" % (e,))
            return
        try:
            _serve(conn)
        except Exception:
            _log("serve error: %s" % traceback.format_exc())
        finally:
            try:
                conn.close()
            except Exception:
                pass
        if _state.get("sock") is None:  # a command stopped the bridge
            return


def _read_line(conn):
    conn.setblocking(1)
    conn.settimeout(CLIENT_TIMEOUT_S)
    buf = []
    total = 0
    while True:
        chunk = conn.recv(65536)
        if not chunk:
            break
        nl = chunk.find("\n")
        if nl >= 0:
            buf.append(chunk[:nl])
            break
        buf.append(chunk)
        total += len(chunk)
        if total > MAX_REQUEST_BYTES:
            raise ValueError("request too large")
    return "".join(buf)


def _send(conn, obj):
    try:
        data = json.dumps(obj, default=_json_default)
    except Exception:
        obj = {"ok": False, "result": None, "stdout": obj.get("stdout", ""),
               "error": "could not serialize result", "traceback": traceback.format_exc()}
        data = json.dumps(obj, default=repr)
    try:
        conn.sendall(data + "\n")
    except socket.error:
        pass  # client gave up (timeout); nothing to do


def _serve(conn):
    line = _read_line(conn)
    if not line.strip():
        return
    try:
        req = json.loads(line)
    except Exception, e:
        _send(conn, _err("bad JSON: %s" % e))
        return
    tok = req.get("token") or ""
    if isinstance(tok, unicode):
        tok = tok.encode("utf-8")
    if not _const_eq(tok, _load_token()):
        _send(conn, _err("bad token"))
        return
    deadline = req.get("deadline")
    if deadline is not None and time.time() > float(deadline):
        # SFM was busy (e.g. loading a map) and the client already timed out: don't run stale work.
        _send(conn, _err("request expired before SFM was free to run it; nothing was executed"))
        return
    _state["requests"] += 1
    n = _state["requests"]
    _wal("REQ %d %s %s" % (n, req.get("cmd"), _short(req.get("args"))))
    t0 = time.time()
    resp = _dispatch(req.get("cmd"), req.get("args") or {})
    _wal("END %d %s %.0fms%s" % (n, "ok" if resp.get("ok") else "ERR", (time.time() - t0) * 1000,
                                  "" if resp.get("ok") else " " + _short(resp.get("error"), 300)))
    _send(conn, resp)


# --------------------------------------------------------------------------- write-ahead log
# Every request is appended (and fsync'd) BEFORE it runs, so after an SFM crash the last
# "REQ" line without a matching "END" is the call that took SFM down.

WAL_PATH = os.path.join(HERE, "bridge_requests.log")
WAL_MAX_BYTES = 2 * 1024 * 1024


def _short(x, limit=4000):
    try:
        s = json.dumps(x, default=repr)
    except Exception:
        s = repr(x)
    return s if len(s) <= limit else s[:limit] + "...[%d chars]" % len(s)


def _wal(line):
    try:
        if os.path.exists(WAL_PATH) and os.path.getsize(WAL_PATH) > WAL_MAX_BYTES:
            old = WAL_PATH + ".1"
            if os.path.exists(old):
                os.remove(old)
            os.rename(WAL_PATH, old)
        f = open(WAL_PATH, "a")
        try:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), line.replace("\n", "\\n")))
            f.flush()
            os.fsync(f.fileno())
        finally:
            f.close()
    except Exception:
        pass


def _err(msg, tb="", out=""):
    return {"ok": False, "result": None, "stdout": out, "error": msg, "traceback": tb}


def _dispatch(cmd, args):
    cmd = _to_str(cmd)
    args = _to_str(args)
    fn = COMMANDS.get(cmd)
    if fn is None:
        return _err("unknown command %r (known: %s)" % (cmd, ", ".join(sorted(COMMANDS))))
    out = StringIO()
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = out
    guard = None
    try:
        # SFM asserts ("Error in the undo system", then exits) if elements change outside an
        # undo scope. Menu scripts get one from SFM's script runner; we must open our own.
        use_undo = args.pop("undo", True)
        try:
            if cmd in UNDO_COMMANDS and use_undo:
                guard = _undo_guard("Claude: %s" % cmd)
            res = fn(**dict((str(k), v) for k, v in args.items()))
        except Exception, e:
            if guard is not None:
                try:
                    guard.Abort()
                except Exception:
                    pass
                guard = None
            return _err("%s: %s" % (type(e).__name__, e), traceback.format_exc(), out.getvalue())
        return {"ok": True, "result": res, "stdout": out.getvalue(), "error": None, "traceback": None}
    finally:
        if guard is not None:
            try:
                guard.Release()
            except Exception:
                pass
        sys.stdout, sys.stderr = old_out, old_err


def _undo_guard(desc):
    try:
        import vs
    except ImportError:
        return None  # outside SFM (tests)
    cls = getattr(vs, "CUndoScopeGuard", None)
    return cls(str(desc)) if cls is not None else None


def _to_str(x):
    """JSON gives unicode; SFM's SWIG bindings want byte str for char const*."""
    if isinstance(x, unicode):
        return x.encode("utf-8")
    if isinstance(x, list):
        return [_to_str(v) for v in x]
    if isinstance(x, dict):
        return dict((_to_str(k), _to_str(v)) for k, v in x.items())
    return x


# --------------------------------------------------------------------------- serialization helpers

def _json_default(o):
    v = _vec(o)
    if v is not None:
        return v
    return repr(o)


def _vec(v):
    """Vector / Quaternion / QAngle / Color -> list, else None."""
    for names in (("x", "y", "z", "w"), ("x", "y", "z"), ("r", "g", "b", "a")):
        try:
            vals = [float(getattr(v, n)) for n in names]
            return vals
        except Exception:
            continue
    return None


def _is_attr(x):
    return type(x).__name__ == "CDmAttribute"


def _val(x):
    """Unwrap a CDmAttribute (scalars/strings/vectors/arrays come back wrapped)."""
    if not _is_attr(x):
        return x
    try:
        if x.IsArray():
            return _iter(x)
    except Exception:
        pass
    try:
        return x.GetValue()
    except Exception:
        return x


def _g(obj, name, default=None):
    if obj is None:
        return default
    try:
        return _val(getattr(obj, name))
    except Exception:
        return default


def _set(el, name, value):
    a = getattr(el, name)
    if _is_attr(a):
        a.SetValue(value)
    else:
        setattr(el, name, value)


def _name(el):
    for n in ("GetName",):
        f = _g(el, n)
        if f is not None:
            try:
                return f()
            except Exception:
                pass
    return _g(el, "name", repr(el))


def _type(el):
    for n in ("GetTypeString", "GetType"):
        f = _g(el, n)
        if f is not None:
            try:
                r = f()
                return r if isinstance(r, basestring) else repr(r)
            except Exception:
                pass
    return type(el).__name__


def _seconds(t):
    for n in ("GetSeconds", "GetSecondsF"):
        f = _g(t, n)
        if f is not None:
            try:
                return float(f())
            except Exception:
                pass
    try:
        return float(t)
    except Exception:
        return repr(t)


def _iter(attr):
    if attr is None:
        return []
    try:
        return list(attr)
    except Exception:
        try:
            return [attr[i] for i in range(len(attr))]
        except Exception:
            return []


def _mods():
    import vs
    import sfm
    import sfmApp
    return vs, sfm, sfmApp


# --------------------------------------------------------------------------- commands

def cmd_ping():
    return {"pong": True, "python": sys.version, "port": _state.get("port"),
            "requests": _state.get("requests"), "file": __file__}


def _namespace():
    ns = _state.get("ns")
    if ns is None:
        ns = {"__name__": "__claude__", "bridge": sys.modules[__name__],
              "QtCore": QtCore, "QtGui": QtGui}
        for m in ("vs", "sfm", "sfmApp", "sfmUtils", "sfmClipEditor"):
            try:
                ns[m] = __import__(m)
            except Exception:
                pass
        _state["ns"] = ns
    return ns


def cmd_run_python(code, reset=False):
    """Exec code in a persistent namespace. A lone expression returns its value;
    otherwise assign to `result` to return something."""
    if reset:
        _state["ns"] = None
    ns = _namespace()
    ns.pop("result", None)
    try:
        compiled = compile(code, "<claude>", "eval")
    except SyntaxError:
        compiled = None
    if compiled is not None:
        return eval(compiled, ns)
    exec compile(code, "<claude>", "exec") in ns
    return ns.get("result")


def cmd_probe(names=None):
    """dir() of the SFM modules, to discover the API."""
    out = {}
    for m in (names or ["sfm", "sfmApp", "sfmUtils", "vs"]):
        try:
            mod = __import__(m)
            out[m] = [n for n in dir(mod) if not n.startswith("__")]
        except Exception, e:
            out[m] = "import failed: %s" % e
    return out


def _pump(ms=0):
    """Let Qt/engine process events (our _poll is guarded against re-entrancy)."""
    end = time.time() + ms / 1000.0
    while True:
        QtGui.QApplication.processEvents()
        if time.time() >= end:
            break
        time.sleep(0.01)


def _console_text():
    """Text of the largest plain-text widget (SFM's console). Read in the same pass: PySide 1.2
    can invalidate wrappers of C++-owned widgets between findChildren() calls."""
    mw = _main_window()
    if mw is None:
        return None
    best = None
    for w in mw.findChildren(QtGui.QPlainTextEdit):
        try:
            t = w.toPlainText()
        except Exception:
            continue
        if best is None or len(t) > len(best):
            best = t
    return best


def _select_tab(label):
    mw = _main_window()
    if mw is None:
        return False
    for tb in mw.findChildren(QtGui.QTabBar):
        for i in range(tb.count()):
            if tb.tabText(i).replace("&", "") == label:
                if tb.currentIndex() != i:
                    tb.setCurrentIndex(i)
                return True
    return False


def cmd_console_output(lines=60):
    """Last lines of SFM's console panel."""
    t = _console_text()
    if t is None:
        raise RuntimeError("console widget not found")
    return "\n".join(t.splitlines()[-int(lines):])


def cmd_console(command, wait_ms=1500, max_lines=80):
    vs, sfm, sfmApp = _mods()
    before = _console_text() or ""
    sfmApp.ExecuteGameCommand(command)
    # output reaches the console panel asynchronously: wait until it changes, then a bit more
    end = time.time() + wait_ms / 1000.0
    after = before
    while time.time() < end:
        _pump(50)
        after = _console_text() or ""
        if after != before:
            _pump(200)
            after = _console_text() or ""
            break
    if after is None:
        return {"ran": command, "output": None, "note": "console widget not found"}
    # console may be trimmed at the top; fall back to the tail
    new = after[len(before):] if after.startswith(before[:2000]) and len(after) >= len(before) else after
    out_lines = new.splitlines()[-int(max_lines):]
    return {"ran": command, "output": "\n".join(out_lines)}


def _anim_set_info(a):
    info = {"name": _name(a), "type": _type(a)}
    gm = _g(a, "gameModel")
    if gm is not None:
        info["model"] = _g(gm, "modelName")
        tr = _g(gm, "transform")
        if tr is not None:
            info["position"] = _vec(_g(tr, "position"))
            info["orientation"] = _vec(_g(tr, "orientation"))
    cam = _g(a, "camera")
    if cam is not None:
        info["camera"] = _camera_info(cam)
    return info


def _camera_info(cam):
    tr = _g(cam, "transform")
    return {"name": _name(cam),
            "fov": _g(cam, "fieldOfView"),
            "position": _vec(_g(tr, "position")) if tr is not None else None,
            "orientation": _vec(_g(tr, "orientation")) if tr is not None else None}


def _shot_info(shot, detail=True):
    info = {"name": _name(shot), "map": _g(shot, "mapname")}
    for key, fn in (("start_s", "GetStartTime"), ("duration_s", "GetDuration")):
        f = _g(shot, fn)
        if f is not None:
            try:
                info[key] = _seconds(f())
            except Exception:
                pass
    cam = _g(shot, "camera")
    if cam is not None:
        info["camera"] = _camera_info(cam)
    if detail:
        info["animation_sets"] = [_anim_set_info(a) for a in _iter(_g(shot, "animationSets"))]
    return info


def _session_file():
    vs, sfm, sfmApp = _mods()
    try:
        root = sfmApp.GetDocumentRoot()
        return vs.g_pDataModel.GetFileName(root.GetFileId()) if root is not None else None
    except Exception:
        return None


def _session_map():
    """The session's map lives on the movie clip (e.g. 'sfm_sp_a2_core.bsp'), not on shots."""
    vs, sfm, sfmApp = _mods()
    f = getattr(sfmApp, "GetMovie", None)
    name = _g(f(), "mapname") if f is not None else None
    if not name:
        for sh in _iter(sfmApp.GetShots()):
            name = _g(sh, "mapname")
            if name:
                break
    return name or None


def cmd_get_scene():
    vs, sfm, sfmApp = _mods()
    if hasattr(sfmApp, "HasDocument") and not sfmApp.HasDocument():
        return {"session_file": None, "note": "no session open"}
    cur = _current_shot(required=False)
    shots = _iter(sfmApp.GetShots())
    cur_name = _name(cur) if cur is not None else None
    res = {"session_file": _session_file(),
           "fps": sfmApp.GetFramesPerSecond(),
           "current_shot": cur_name,
           "sfm_current_shot_set": sfm.GetCurrentShot() is not None,
           "map": _session_map(),
           "shots": [_shot_info(s, detail=(_name(s) == cur_name or len(shots) <= 3)) for s in shots]}
    for k, fn in (("head_time_s", "GetHeadTimeInSeconds"), ("timeline_mode", "GetTimelineMode")):
        f = getattr(sfmApp, fn, None)
        if f is not None:
            res[k] = f()
    return res


def _current_shot(required=True):
    vs, sfm, sfmApp = _mods()
    shot = sfm.GetCurrentShot()
    if shot is None and hasattr(sfmApp, "GetShotAtCurrentTime"):
        shot = sfmApp.GetShotAtCurrentTime()
    if shot is None:
        shots = _iter(sfmApp.GetShots())
        shot = shots[0] if shots else None
    if shot is None and required:
        raise RuntimeError("no shot found (open or create a session first)")
    return shot


def _find_anim_set(name):
    shot = _current_shot()
    sets = _iter(_g(shot, "animationSets"))
    for a in sets:
        if _name(a) == name:
            return a
    for a in sets:
        if _name(a).lower() == name.lower():
            return a
    raise RuntimeError("animation set %r not found in current shot; have: %s"
                       % (name, ", ".join(_name(a) for a in sets)))


def cmd_load_map(bsp_name):
    """sfmApp.LoadMap. The session stores the map on the movie clip as '<name>.bsp'."""
    vs, sfm, sfmApp = _mods()
    n = bsp_name.replace("\\", "/").split("/")[-1]
    if not n.endswith(".bsp"):
        n += ".bsp"
    before = _session_map()
    ok = sfmApp.LoadMap(n)  # forceSilent arg is broken in SFM's binding (see cmd_open_session)
    return {"requested": n, "returned": ok, "map_before": before, "map_after": _session_map()}


def cmd_add_model(model_path, name=None, position=None, orientation=None):
    vs, sfm, sfmApp = _mods()
    import sfmUtils
    mp = model_path.replace("\\", "/")
    if not mp.lower().startswith("models/"):
        mp = "models/" + mp
    if not mp.lower().endswith(".mdl"):
        mp += ".mdl"
    if not name:
        name = os.path.splitext(os.path.basename(mp))[0]
    # Same steps as sfmUtils.CreateModelAnimationSet, but with an explicit shot
    # (sfm.GetCurrentShot() is None in clip-editor mode).
    shot = _current_shot()
    model = sfm.CreateModel(mp)
    if model is None:
        raise RuntimeError(
            "sfm.CreateModel returned None for %s. Known SFM limitation (verified 2026-11-29): "
            "sfm.CreateModel/CreateAnimationSet only work inside SFM's own animation-set script "
            "context, which a bridge (or Scripts-menu) call does not get - it fails even for "
            "models/player/heavy.mdl. Workaround: in SFM's Animation Set Editor click '+' > "
            "'Create Animation Set for New Model' and pick the model; then pose it with "
            "list_controls / set_transform." % mp)
    n_before = len(_iter(_g(shot, "animationSets")))
    a = sfm.CreateAnimationSet(name, target=model)
    if a is None:
        raise RuntimeError("sfm.CreateAnimationSet returned None for %s" % mp)
    if len(_iter(_g(shot, "animationSets"))) == n_before:  # not added to a shot by SFM
        shot.animationSets.append(a)
    dag = vs.CreateElement("DmeDag", name, shot.GetFileId())
    dag.AddChild(model)
    shot.scene.AddChild(dag)
    res = {"animation_set": _name(a), "model": mp}
    if position is not None or orientation is not None:
        res["transform"] = cmd_set_transform(_name(a), "rootTransform", position, orientation)
    return res


def _find_control(a, control):
    ctrls = _iter(_g(a, "controls"))
    for c in ctrls:
        if _name(c) == control:
            return c
    for c in ctrls:
        if _name(c).lower() == control.lower():
            return c
    raise RuntimeError("control %r not found on %s (try list_controls)" % (control, _name(a)))


# --------------------------------------------------------------------------- time + keys
# Times in the public API are SHOT-LOCAL seconds. Channel logs live in the channels clip's
# local time, which usually starts at -5 s (shot t=0 -> log t=5). Never pass shot time to a log.

KEY_TOL_S = 0.0005


def _dmetime_s(v):
    if v is None:
        return 0.0
    f = getattr(v, "GetSeconds", None)
    if f is not None:
        return float(f())
    return float(v) / 10000.0  # raw DmeTime ticks (1/10000 s)


def _timeframe(clip):
    """(start_s, offset_s, scale) of a clip's timeFrame."""
    tf = _g(clip, "timeFrame")
    if tf is None:
        return 0.0, 0.0, 1.0
    scale = _g(tf, "scale", 1.0)
    return _dmetime_s(_g(tf, "start")), _dmetime_s(_g(tf, "offset")), float(scale or 1.0)


def _channels_clip(shot, animset_name):
    clips = []
    for tg in _iter(_g(shot, "trackGroups")):
        for tr in _iter(_g(tg, "tracks")):
            for c in _iter(_g(tr, "children")):
                if _type(c) == "DmeChannelsClip":
                    clips.append(c)
                    if _name(c) == animset_name:
                        return c
    if len(clips) == 1:
        return clips[0]
    raise RuntimeError("no channels clip named %r in shot %s (have: %s)"
                       % (animset_name, _name(shot), ", ".join(_name(c) for c in clips)))


def _shot_to_log(shot, animset_name, t_shot):
    start, off, scale = _timeframe(_channels_clip(shot, animset_name))
    return (float(t_shot) - start) * scale + off


def _log_to_shot(shot, animset_name, t_log):
    start, off, scale = _timeframe(_channels_clip(shot, animset_name))
    return (float(t_log) - off) / scale + start


def _shot_to_movie(shot, t_shot):
    start, off, scale = _timeframe(shot)
    return (float(t_shot) - off) / scale + start


def _movie_to_shot(shot, t_movie):
    start, off, scale = _timeframe(shot)
    return (float(t_movie) - start) * scale + off


def _layers(log):
    try:
        n = log.GetNumLayers()
    except Exception:
        return []
    return [log.GetLayer(i) for i in range(n)]


def _find_key(layer, t_log):
    for k in range(layer.GetKeyCount()):
        if abs(_dmetime_s(layer.GetKeyTime(k)) - t_log) < KEY_TOL_S * 2:
            return k
    return -1


def _plain(v):
    vv = _vec(v)
    if vv is not None:
        return vv
    try:
        return float(v)
    except Exception:
        return repr(v)


def _write_key(channel, value, t_log):
    """Insert (or replace) a key at log time t_log, then read it back. Raises if not stored.
    Uses InsertKey, not SetKey: SetKey drops 'redundant' keys (equal to their neighbours),
    which silently lost identical orientation keys."""
    if channel is None:
        raise RuntimeError("control has no channel for this value")
    log = _g(channel, "log")
    if log is None:
        raise RuntimeError("channel %s has no log" % _name(channel))
    vs = _mods()[0]
    tt = vs.DmeTime_t(float(t_log))
    layers = _layers(log)
    if not layers:
        raise RuntimeError("log has no layers")
    top = layers[-1]
    k = _find_key(top, t_log)
    if k >= 0:
        top.RemoveKey(k)
    log.InsertKey(tt, value)
    k = _find_key(top, t_log)
    if k < 0:
        raise RuntimeError("key at log time %.4f s was NOT stored (layer has %d keys)"
                           % (t_log, top.GetKeyCount()))
    return {"stored": _plain(top.GetKeyValue(k)), "keys_in_layer": top.GetKeyCount(),
            "layers": len(layers), "log_value_at_t": _plain(log.GetValue(tt))}


def _key_report(shot, animset_name, t_shot):
    start, off, scale = _timeframe(_channels_clip(shot, animset_name))
    t_log = (float(t_shot) - start) * scale + off
    return t_log, {"shot_time": float(t_shot), "log_time": t_log, "channels_clip_start": start}


def _head_shot_time(shot):
    import sfmApp
    return _movie_to_shot(shot, sfmApp.GetHeadTimeInSeconds())


def _close(a, b, tol=1e-3):
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return all(abs(x - y) < tol for x, y in zip(a, b))
    try:
        return abs(float(a) - float(b)) < tol
    except Exception:
        return False


def _evaluate(shot, c, t_shot, keys=("valuePosition", "valueOrientation", "value"),
              animset_name=None):
    """Move the head to t_shot and report what the channels give there.
    `log_*` is the channel log evaluated at that time (authoritative: what playback/render use).
    `control_*` is the control's current value; SFM only refreshes it from the channels in the
    Motion/Graph Editor, so in the Clip Editor it can be stale (`control_in_sync` False)."""
    import sfmApp
    vs = _mods()[0]
    sfmApp.SetHeadTimeInSeconds(_shot_to_movie(shot, t_shot))
    _pump(50)
    if animset_name is None:
        animset_name = _owner_animset_name(c)
    t_log = _shot_to_log(shot, animset_name, t_shot)
    out = {"head_shot_time": float(t_shot), "log_time": t_log,
           "timeline_mode": sfmApp.GetTimelineMode()}
    in_sync = True
    for key, chan_attr in (("valuePosition", "positionChannel"),
                           ("valueOrientation", "orientationChannel"), ("value", "channel")):
        if key not in keys:
            continue
        ch = _g(c, chan_attr)
        log = _g(ch, "log") if ch is not None else None
        if log is None:
            continue
        lv = _plain(log.GetValue(vs.DmeTime_t(float(t_log))))
        cv = _plain(_g(c, key))
        out[key] = lv
        out["control_" + key] = cv
        in_sync = in_sync and _close(lv, cv)
    out["control_in_sync"] = in_sync
    return out


def _owner_animset_name(c):
    shot = _current_shot()
    for a in _iter(_g(shot, "animationSets")):
        for cc in _iter(_g(a, "controls")):
            if _name(cc) == _name(c) and _type(cc) == _type(c):
                return _name(a)
    return None


def cmd_set_transform(animset, control, position=None, orientation=None, time=None, evaluate=True):
    """Key a transform control. position [x,y,z] (Source units), orientation quaternion
    [x,y,z,w]. time: SHOT-local seconds (None = current head time). The key is read back from the
    log (error if missing) and, with evaluate=True, the head is moved there and the control read."""
    vs, sfm, sfmApp = _mods()
    shot = _current_shot()
    a = _find_anim_set(animset)
    c = _find_control(a, control)
    t_shot = _head_shot_time(shot) if time is None else float(time)
    t_log, res = _key_report(shot, _name(a), t_shot)
    res.update({"control": _name(c), "type": _type(c)})
    if position is not None:
        v = vs.Vector(*[float(x) for x in position])
        res["position"] = _write_key(_g(c, "positionChannel"), v, t_log)
    if orientation is not None:
        q = vs.Quaternion(*[float(x) for x in orientation])
        res["orientation"] = _write_key(_g(c, "orientationChannel"), q, t_log)
    if evaluate:
        res["evaluated"] = _evaluate(shot, c, t_shot, ("valuePosition", "valueOrientation"), _name(a))
    return res


def cmd_set_control(animset, control, value, time=None, evaluate=True):
    """Key a scalar (flex/slider) control at SHOT-local `time` (None = head)."""
    vs, sfm, sfmApp = _mods()
    shot = _current_shot()
    a = _find_anim_set(animset)
    c = _find_control(a, control)
    t_shot = _head_shot_time(shot) if time is None else float(time)
    t_log, res = _key_report(shot, _name(a), t_shot)
    res["control"] = _name(c)
    res["value"] = _write_key(_g(c, "channel"), float(value), t_log)
    if evaluate:
        res["evaluated"] = _evaluate(shot, c, t_shot, ("value",), _name(a))
    return res


def _control_channels(c, channel="both"):
    out = []
    for label, attr in (("position", "positionChannel"), ("orientation", "orientationChannel"),
                        ("value", "channel")):
        if channel not in ("both", "all", label):
            continue
        ch = _g(c, attr)
        if ch is not None and _g(ch, "log") is not None:
            out.append((label, ch))
    return out


def cmd_get_keys(animset, control, channel="both", start_s=None, end_s=None, max_keys=400):
    """Dump keys of a control's channel logs as [shot_time, log_time, value] per layer."""
    shot = _current_shot()
    a = _find_anim_set(animset)
    c = _find_control(a, control)
    start, off, scale = _timeframe(_channels_clip(shot, _name(a)))
    res = {"control": _name(c), "channels_clip_start": start, "channels": {}}
    for label, ch in _control_channels(c, channel):
        layers_out = []
        for li, layer in enumerate(_layers(_g(ch, "log"))):
            keys, total = [], layer.GetKeyCount()
            for k in range(total):
                tl = _dmetime_s(layer.GetKeyTime(k))
                ts = (tl - off) / scale + start
                if start_s is not None and ts < float(start_s) - 1e-6:
                    continue
                if end_s is not None and ts > float(end_s) + 1e-6:
                    continue
                if len(keys) < int(max_keys):
                    keys.append([round(ts, 5), round(tl, 5), _plain(layer.GetKeyValue(k))])
            layers_out.append({"layer": li, "total_keys": total, "keys": keys})
        res["channels"][label] = {"channel": _name(ch), "layers": layers_out}
    return res


def cmd_remove_keys(animset, control, from_s=None, to_s=None, channel="both"):
    """Remove keys with shot time in [from_s, to_s] (None = open end) from every layer."""
    shot = _current_shot()
    a = _find_anim_set(animset)
    c = _find_control(a, control)
    start, off, scale = _timeframe(_channels_clip(shot, _name(a)))
    removed = {}
    for label, ch in _control_channels(c, channel):
        n = 0
        for layer in _layers(_g(ch, "log")):
            for k in range(layer.GetKeyCount() - 1, -1, -1):
                ts = (_dmetime_s(layer.GetKeyTime(k)) - off) / scale + start
                if (from_s is None or ts >= float(from_s) - 1e-6) and (to_s is None or ts <= float(to_s) + 1e-6):
                    layer.RemoveKey(k)
                    n += 1
        removed[label] = n
    return {"control": _name(c), "removed": removed}


def cmd_get_pose(animset, control, time=None):
    """Move the head to SHOT-local `time` (None = stay) and read the control's evaluated value."""
    shot = _current_shot()
    a = _find_anim_set(animset)
    c = _find_control(a, control)
    t_shot = _head_shot_time(shot) if time is None else float(time)
    return _evaluate(shot, c, t_shot, animset_name=_name(a))


def cmd_set_shot_camera(animset):
    """Make the shot render through this camera animation set's camera."""
    shot = _current_shot()
    a = _find_anim_set(animset)
    cam = _g(a, "camera")
    if cam is None:
        raise RuntimeError("animation set %s has no camera" % _name(a))
    shot.SetCamera(cam)
    now = _g(shot, "camera")
    return {"shot": _name(shot), "camera": _name(now) if now is not None else None}


def cmd_list_controls(animset, filter=None):
    a = _find_anim_set(animset)
    out = []
    for c in _iter(_g(a, "controls")):
        n = _name(c)
        if filter and filter.lower() not in n.lower():
            continue
        d = {"name": n, "type": _type(c)}
        for k in ("valuePosition", "valueOrientation", "value", "leftValue", "rightValue"):
            v = _g(c, k)
            if v is not None:
                vv = _vec(v)
                d[k] = vv if vv is not None else v
        out.append(d)
    return {"animation_set": _name(a), "count": len(out), "controls": out}


def _save_and_wait(path):
    """SaveDocument's return value is unreliable (0 even on success); check the file instead."""
    import sfmApp
    target = path or _session_file()

    def mtime():
        try:
            return os.path.getmtime(target)
        except Exception:
            return None
    before = mtime()
    ret = sfmApp.SaveDocument(path) if path else sfmApp.SaveDocument()
    end = time.time() + 10
    while mtime() == before and time.time() < end:
        _pump(100)
    after = mtime()
    if after is None or after == before:
        raise RuntimeError("session file %s was not written (SaveDocument returned %r)" % (target, ret))
    return target


def cmd_save_session(path=None, keep_current=True):
    """Save the session. With `path` and keep_current=True (default) the open session stays on
    its current file: it is saved there and the file is copied to `path`. keep_current=False is
    SFM's Save As: the open session is re-pointed to `path` and later saves go there."""
    import shutil
    current = _session_file()
    if path and keep_current and current:
        _save_and_wait(None)
        shutil.copyfile(current, path)
        return {"saved": current, "copied_to": path, "session_file": _session_file(),
                "bytes": os.path.getsize(path)}
    target = _save_and_wait(path)
    return {"saved": target, "session_file": _session_file(), "bytes": os.path.getsize(target),
            "note": "Save As: the open session now points to this file" if path else None}


def cmd_open_session(path):
    vs, sfm, sfmApp = _mods()
    # Passing forceSilent breaks SFM's binding ("more argument specifiers than keyword list
    # entries"), so path only; an error may show a modal dialog in SFM.
    ok = sfmApp.OpenDocument(path)
    return {"returned": ok, "session_file": _session_file(), "map": _session_map()}


def cmd_import_camera_animation(dmx_path, camera="camera1"):
    vs, sfm, sfmApp = _mods()
    for owner, n in ((sfm, "ImportAnimation"), (sfmApp, "ImportAnimation")):
        f = _g(owner, n)
        if f is not None:
            return {"via": "%s.%s" % (owner.__name__, n), "returned": f(dmx_path, camera)}
    raise RuntimeError("no scripted ImportAnimation API found yet; use run_python/probe to locate one")


def _main_window():
    best, area = None, -1
    for w in QtGui.QApplication.topLevelWidgets():
        if not w.isVisible():
            continue
        a = w.width() * w.height()
        if a > area:
            best, area = w, a
    return best


def _find_viewport(root):
    best, area = None, -1
    for w in root.findChildren(QtGui.QWidget):
        try:
            if not w.isVisible():
                continue
            cls = w.metaObject().className().lower()
            obj = (w.objectName() or "").lower()
        except Exception:
            continue
        if "viewport" in cls or "viewport" in obj or "engineview" in cls or "renderview" in cls:
            a = w.width() * w.height()
            if a > area:
                best, area = w, a
    return best


def cmd_widgets(depth=3):
    """Debug: describe the Qt widget tree (to find the viewport)."""
    def walk(w, d):
        node = {"class": w.metaObject().className(), "name": w.objectName(),
                "size": [w.width(), w.height()], "visible": w.isVisible()}
        if d > 0:
            kids = [k for k in w.children() if isinstance(k, QtGui.QWidget)]
            if kids:
                node["children"] = [walk(k, d - 1) for k in kids]
        return node
    return [walk(w, depth) for w in QtGui.QApplication.topLevelWidgets() if w.isVisible()]


def cmd_viewport_screenshot(target="viewport", max_width=1280, path=None, settle_ms=400):
    mw = _main_window()
    if mw is None:
        raise RuntimeError("no visible SFM window")
    if target == "viewport":
        _select_tab("Primary Viewport")
    elif target == "console":
        _select_tab("Console")
    _pump(int(settle_ms))  # let the engine draw a frame (after a tab switch or head move)
    w = _find_viewport(mw) if target == "viewport" else None
    used = "viewport" if w is not None else "main window"
    w = w or mw
    pm = QtGui.QPixmap.grabWindow(w.winId())
    if pm.isNull():
        raise RuntimeError("grabWindow returned an empty image")
    if max_width and pm.width() > int(max_width):
        pm = pm.scaledToWidth(int(max_width), QtCore.Qt.SmoothTransformation)
    path = path or os.path.join(os.environ.get("TEMP", HERE), "sfm_claude_screenshot.png")
    if not pm.save(path, "PNG"):
        raise RuntimeError("could not save %s" % path)
    return {"path": path, "captured": used, "size": [pm.width(), pm.height()],
            "note": "screen grab: the window must be visible and not covered"}


def cmd_render_sequence(out_dir, width=1280, height=720, start_s=None, end_s=None,
                        motion_blur=False, dof=False):
    vs, sfm, sfmApp = _mods()
    cands = [n for n in dir(sfmApp) if any(k in n.lower() for k in ("export", "render", "movie"))]
    raise RuntimeError("movie export is not scripted yet. sfmApp candidates: %s. "
                       "Use File > Export > Movie in SFM for now." % (cands or "none"))


def cmd_bridge_restart():
    # Reply first, then reload from disk once this request has finished.
    QtCore.QTimer.singleShot(200, restart)
    return {"restarting": True}


# Commands that may edit the datamodel run inside an undo scope (one Ctrl+Z each in SFM).
UNDO_COMMANDS = set(["run_python", "add_model", "set_transform", "set_control",
                     "import_camera_animation", "remove_keys", "set_shot_camera"])

COMMANDS = {
    "ping": cmd_ping,
    "probe": cmd_probe,
    "run_python": cmd_run_python,
    "console": cmd_console,
    "console_output": cmd_console_output,
    "get_scene": cmd_get_scene,
    "load_map": cmd_load_map,
    "add_model": cmd_add_model,
    "set_transform": cmd_set_transform,
    "set_control": cmd_set_control,
    "list_controls": cmd_list_controls,
    "get_keys": cmd_get_keys,
    "remove_keys": cmd_remove_keys,
    "get_pose": cmd_get_pose,
    "set_shot_camera": cmd_set_shot_camera,
    "save_session": cmd_save_session,
    "open_session": cmd_open_session,
    "import_camera_animation": cmd_import_camera_animation,
    "viewport_screenshot": cmd_viewport_screenshot,
    "widgets": cmd_widgets,
    "render_sequence": cmd_render_sequence,
    "bridge_restart": cmd_bridge_restart,
}
