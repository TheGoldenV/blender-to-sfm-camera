"""Tests for sfm-mcp. Run: .venv\\Scripts\\python -m pytest tests -q

* Unit tests against a fake bridge (pure Python 3).
* Integration tests that host the REAL bridge in SFM's bundled Python 2.7 + PySide with stub
  SFM modules (skipped if SFM's Python isn't found).
* One stdio end-to-end test through the MCP client.
"""
import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sfm_mcp"))
import server  # noqa: E402

PY27 = ROOT.parent / "sdktools" / "python" / "2.7" / "win32" / "python.exe"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ----------------------------------------------------------------------------- fake bridge

class FakeBridge:
    def __init__(self, token="tok", delay=0.0):
        self.token, self.delay, self.seen = token, delay, []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            with c:
                req = json.loads(c.makefile("rb").readline())
                self.seen.append(req)
                time.sleep(self.delay)
                if req["token"] != self.token:
                    resp = {"ok": False, "error": "bad token"}
                elif req["cmd"] == "boom":
                    resp = {"ok": False, "error": "ZeroDivisionError: x", "traceback": "TB", "stdout": "hi\n"}
                else:
                    resp = {"ok": True, "result": {"cmd": req["cmd"], "args": req["args"]}, "stdout": ""}
                try:
                    c.sendall((json.dumps(resp) + "\n").encode())
                except OSError:
                    pass

    def close(self):
        self.sock.close()


@pytest.fixture
def fake(tmp_path, monkeypatch):
    tok = tmp_path / "token.txt"
    tok.write_text("tok")
    fb = FakeBridge()
    monkeypatch.setattr(server, "PORT", fb.port)
    monkeypatch.setattr(server, "TOKEN_FILE", tok)
    yield fb
    fb.close()


def test_call_roundtrip(fake):
    r = server.get_scene()
    assert r == {"cmd": "get_scene", "args": {}}
    assert fake.seen[0]["token"] == "tok" and fake.seen[0]["deadline"] > time.time()


def test_error_includes_traceback_and_stdout(fake):
    with pytest.raises(server.BridgeError) as e:
        server.call("boom")
    assert "ZeroDivisionError" in str(e.value) and "TB" in str(e.value) and "hi" in str(e.value)


def test_wrong_token(fake, tmp_path, monkeypatch):
    bad = tmp_path / "bad.txt"
    bad.write_text("nope")
    monkeypatch.setattr(server, "TOKEN_FILE", bad)
    with pytest.raises(server.BridgeError, match="bad token"):
        server.bridge_status()


def test_not_running(tmp_path, monkeypatch):
    tok = tmp_path / "t.txt"
    tok.write_text("x")
    monkeypatch.setattr(server, "TOKEN_FILE", tok)
    monkeypatch.setattr(server, "PORT", free_port())
    with pytest.raises(server.BridgeError, match="Start Claude Bridge"):
        server.get_scene()


def test_busy_timeout(fake):
    fake.delay = 2.0
    with pytest.raises(server.BridgeError, match="busy"):
        server.call("ping", timeout=0.5)


def test_add_model_converts_euler(fake):
    r = server.add_model("models/x.mdl", position=[1, 2, 3], orientation=[0, 90, 0])
    q = r["args"]["orientation"]
    assert q == pytest.approx([0, 0, 0.70710678, 0.70710678], abs=1e-6)


def test_euler_matches_source_convention():
    # pitch 90 (nose down) rotates about +Y
    assert server.euler_to_quat(90, 0, 0) == pytest.approx([0, 0.70710678, 0, 0.70710678], abs=1e-6)
    # roll 90 rotates about +X
    assert server.euler_to_quat(0, 0, 90) == pytest.approx([0.70710678, 0, 0, 0.70710678], abs=1e-6)


def test_tools_registered():
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert {"run_python", "console", "get_scene", "load_map", "add_model", "set_transform",
            "list_controls", "save_session", "import_camera_animation", "render_sequence",
            "viewport_screenshot", "get_keys", "remove_keys", "get_pose", "set_shot_camera"} <= names


# ----------------------------------------------------------------------------- real bridge in Py2.7

@pytest.fixture
def py27_bridge(monkeypatch):
    if not PY27.exists():
        pytest.skip("SFM's Python 2.7 not found")
    port = free_port()
    p = subprocess.Popen([str(PY27), str(ROOT / "tests" / "py27_host.py"), str(port)],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    line = p.stdout.readline()
    while line and b"READY" not in line:
        line = p.stdout.readline()
    assert b"READY" in line, "bridge host did not start"
    monkeypatch.setattr(server, "PORT", port)
    monkeypatch.setattr(server, "TOKEN_FILE", ROOT / "token.txt")
    yield p
    p.kill()


def test_py27_run_python_and_stdout(py27_bridge):
    assert server.run_python("1+2") == 3
    r = server.run_python("print 'hello'\nresult = sorted(['b','a'])")
    assert r == {"result": ["a", "b"], "stdout": "hello\n"}
    # persistent namespace
    server.run_python("x = 41")
    assert server.run_python("x + 1") == 42


def test_py27_errors_and_token(py27_bridge, tmp_path, monkeypatch):
    with pytest.raises(server.BridgeError, match="ZeroDivisionError"):
        server.run_python("1/0")
    bad = tmp_path / "bad.txt"
    bad.write_text("wrong")
    monkeypatch.setattr(server, "TOKEN_FILE", bad)
    with pytest.raises(server.BridgeError, match="bad token"):
        server.bridge_status()


def test_py27_scene_and_transform(py27_bridge):
    s = server.get_scene()
    assert s["fps"] == 30.0 and s["map"] == "maps/sfm_sp_a2_core.bsp"
    a = s["shots"][0]["animation_sets"][0]
    assert a["model"] == "models/npcs/glados/glados.mdl" and a["position"] == [1, 2, 3]
    r = server.set_transform("GLaDOS", position=[10, 20, 30], orientation=[0, 90, 0], time=1.5)
    # shot time 1.5 -> channels clip starts at -5 s -> log time 6.5
    assert r["shot_time"] == 1.5 and r["log_time"] == pytest.approx(6.5)
    assert r["channels_clip_start"] == -5.0
    assert r["position"]["stored"] == [10, 20, 30]
    assert r["orientation"]["stored_euler"] == pytest.approx([0, 90, 0], abs=1e-3)
    assert r["evaluated"]["valuePosition"] == [10, 20, 30]
    s = server.get_scene()
    assert s["shots"][0]["animation_sets"][0]["position"] == [10, 20, 30]
    assert server.console("fog_override 1", wait_ms=100)["ran"] == "fog_override 1"
    assert server.run_python("sfm.ran") == ["fog_override 1"]
    assert server.list_controls("glados")["controls"][0]["name"] == "rootTransform"


def test_py27_keys_time_conversion_and_tools(py27_bridge):
    ident = [0, 0, 0, 1]
    for t, x in ((0.0, 0), (2.0, 100), (4.0, 200)):
        r = server.set_transform("glados", position=[x, 0, 60], orientation=ident, time=t)
        assert r["log_time"] == pytest.approx(t + 5.0)
    k = server.get_keys("glados", "rootTransform")
    pos = k["channels"]["position"]["layers"][0]["keys"]
    assert [p[0] for p in pos] == [0.0, 2.0, 4.0] and [p[1] for p in pos] == [5.0, 7.0, 9.0]
    rot = k["channels"]["orientation"]["layers"][0]["keys"]
    assert len(rot) == 3 and rot[0][3] == pytest.approx([0, 0, 0])  # identical keys all kept
    # replacing a key at the same time keeps one key
    server.set_transform("glados", position=[111, 0, 60], time=2.0, evaluate=False)
    pos = server.get_keys("glados", "rootTransform", channel="position")["channels"]["position"]
    assert pos["layers"][0]["total_keys"] == 3
    assert server.get_pose("glados", "rootTransform", time=3.3)["valuePosition"] == [111, 0, 60]
    rm = server.remove_keys("glados", "rootTransform", from_s=1.0, to_s=5.0)
    assert rm["removed"] == {"position": 2, "orientation": 2}
    assert server.get_keys("glados", "rootTransform", channel="position")[
        "channels"]["position"]["layers"][0]["total_keys"] == 1
    assert server.set_shot_camera("camera2")["camera"] == "camera2"
    log = (ROOT / "bridge_requests.log").read_text()
    assert "REQ" in log and "set_shot_camera" in log and "END" in log


def test_euler_roundtrip():
    for e in ([10, 20, 30], [-45, 170, 5], [0, -90, 0], [30, 0, -60]):
        assert server.quat_to_euler(server.euler_to_quat(*e)) == pytest.approx(e, abs=1e-3)


def test_py27_busy_request_expires_and_is_not_run(py27_bridge):
    server.run_python("ran = 0")
    t = threading.Thread(target=lambda: server.run_python("import time; time.sleep(3)", timeout_s=10))
    t.start()
    time.sleep(0.5)
    with pytest.raises(server.BridgeError, match="busy"):
        server.run_python("ran = 1", timeout_s=1)
    t.join()
    time.sleep(0.3)
    assert server.run_python("ran") == 0  # the stale request was dropped, not executed late


def test_py27_restart_twice(py27_bridge):
    for _ in range(2):
        r = server.bridge_restart()
        assert r["after"]["pong"] is True
    assert server.run_python("2*2") == 4


# ----------------------------------------------------------------------------- stdio end-to-end

def test_stdio_end_to_end(fake):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def go():
        params = StdioServerParameters(
            command=sys.executable, args=[str(ROOT / "sfm_mcp" / "server.py")],
            env={**os.environ, "SFM_BRIDGE_PORT": str(fake.port),
                 "SFM_BRIDGE_TOKEN_FILE": str(server.TOKEN_FILE)})
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.call_tool("console", {"command": "path"})
                return res

    res = asyncio.run(go())
    assert not res.isError
    assert "path" in res.content[0].text
