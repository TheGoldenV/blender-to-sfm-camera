"""Run with:  python3 -m unittest discover tests"""
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "sfmcam"))

import dmxbin  # noqa: E402
import dmxbin_write  # noqa: E402
from gen_sfm_cam import build_keys, quat_to_mat, sfm_fov  # noqa: E402

EXAMPLE = os.path.join(ROOT, "examples", "dolly_pan_30fps.csv")


def heading(q):
    x, y, z, w = q
    m = quat_to_mat(w, x, y, z)
    return math.degrees(math.atan2(m[1][0], m[0][0])), m[2][0]  # heading, forward z


class BuildKeys(unittest.TestCase):
    def setUp(self):
        self.frames, self.pos, self.rot, self.hfov = build_keys(EXAMPLE, (100.0, -50.0, 64.0), 30.0)

    def test_frames_relative(self):
        self.assertEqual(self.frames[0], 0)
        self.assertEqual(self.frames[-1], 89)

    def test_start_pose(self):
        for a, b in zip(self.pos[0], (100.0, -50.0, 64.0)):
            self.assertAlmostEqual(a, b, places=6)
        h, fz = heading(self.rot[0])
        self.assertAlmostEqual(h, 30.0, places=4)
        self.assertAlmostEqual(fz, 0.0, places=6)  # level camera stays level

    def test_pan_left_is_positive_yaw(self):
        h, _ = heading(self.rot[-1])
        self.assertAlmostEqual(h, 50.0, places=3)  # 20 deg pan left in Blender

    def test_travel_in_inches_along_heading(self):
        dx = [b - a for a, b in zip(self.pos[0], self.pos[-1])]
        self.assertAlmostEqual(math.hypot(dx[0], dx[1]), 3.0 / 0.0254, places=3)
        self.assertAlmostEqual(math.degrees(math.atan2(dx[1], dx[0])), 30.0, places=4)
        self.assertAlmostEqual(dx[2], 0.0, places=6)

    def test_quaternions_sign_continuous(self):
        for a, b in zip(self.rot, self.rot[1:]):
            self.assertGreater(sum(x * y for x, y in zip(a, b)), 0)

    def test_blender_fov(self):
        self.assertAlmostEqual(self.hfov, math.degrees(2 * math.atan(18 / 35)), places=6)


class Fov(unittest.TestCase):
    def test_four_by_three_is_identity(self):
        self.assertAlmostEqual(sfm_fov(70.0, 4 / 3), 70.0, places=9)

    def test_sixteen_by_nine(self):
        self.assertAlmostEqual(sfm_fov(60.0, 16 / 9), 46.83, places=2)


class DmxRoundTrip(unittest.TestCase):
    def test_write_then_load(self):
        header = "<!-- dmx encoding binary 5 format test 1 -->\n"
        els = [
            {"_type": "DmElement", "_name": "root", "_guid": "00" * 16,
             "_attrs": [("child", 1, ("el", 1)), ("label", 5, "hello"), ("n", 2, 7)]},
            {"_type": "DmeLog", "_name": "log", "_guid": "11" * 16,
             "_attrs": [("times", 7 + 14, [("time", 5.0), ("time", 5.0333)]),
                        ("values", 10 + 14, [(1.0, 2.0, 3.0), (4.0, 5.0, 6.0)]),
                        ("on", 4, True)]},
        ]
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "t.dmx")
            dmxbin_write.write(p, header, els)
            h2, els2, _ = dmxbin.load(p)
        self.assertEqual(h2, header)
        self.assertEqual(els2[0]["_attrs"], els[0]["_attrs"])
        times = els2[1]["_attrs"][0][2]
        self.assertEqual([t for _, t in times], [5.0, 5.0333])
        self.assertEqual(els2[1]["_attrs"][1][2], [(1.0, 2.0, 3.0), (4.0, 5.0, 6.0)])


# Minimal stand-in with the fields gen_sfm_anim.py patches. Not a real SFM export:
# use a template exported from your own SFM (see README) for actual imports.
FAKE_TEMPLATE = """<!-- dmx encoding keyvalues2 1 format model 18 -->
"DmElement"
{
\t"id" "elementid" "0b1a3c2e-0000-4000-8000-000000000001"
\t"frameCount" "int" "1"
\t"frameRate" "string" "24fps"
\t"position" "vector3" "0 0 0"
\t"orientation" "quaternion" "0 0 0 1"
\t"fieldOfView" "float" "30"
\t"name" "string" "transform_p"
\t"times" "time_array"
\t[
\t\t"5.0000"
\t]
\t"values" "vector3_array"
\t[
\t\t"0 0 0"
\t]
\t"name" "string" "transform_o"
\t"times" "time_array"
\t[
\t\t"5.0000"
\t]
\t"values" "quaternion_array"
\t[
\t\t"0 0 0 1"
\t]
\t"name" "string" "fieldOfView"
\t"times" "time_array"
\t[
\t]
\t"values" "float_array"
\t[
\t]
\t"name" "string" "ShotBoundsChannel"
\t"times" "time_array"
\t[
\t]
}
"""


class AnimFile(unittest.TestCase):
    def test_writes_one_key_per_frame(self):
        with tempfile.TemporaryDirectory() as d:
            tpl, out = os.path.join(d, "tpl.dmx"), os.path.join(d, "out.dmx")
            with open(tpl, "w") as f:
                f.write(FAKE_TEMPLATE)
            subprocess.run([sys.executable, os.path.join(ROOT, "sfmcam", "gen_sfm_anim.py"),
                            "--template", tpl, "--csv", EXAMPLE, "--out", out,
                            "--start", "0", "0", "64", "--yaw", "90"], check=True, capture_output=True)
            with open(out, "rb") as f:
                data = f.read()
        self.assertIn(b"\r\n", data)                    # SFM expects CRLF
        text = data.decode()
        self.assertIn('"frameRate" "string" "30fps"', text)
        self.assertIn('"frameCount" "int" "90"', text)
        self.assertIn('"5.0000"', text)                 # shot t=0 is log time 5.0
        self.assertIn('"7.9667"', text)                 # frame 89 at 30 fps
        self.assertNotIn("0b1a3c2e-0000-4000-8000-000000000001", text)  # ids renewed

class CameraKeys(unittest.TestCase):
    def test_json_has_one_key_per_frame_and_sfm_fov(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "keys.json")
            subprocess.run([sys.executable, os.path.join(ROOT, "sfmcam", "camera_keys.py"), EXAMPLE, out,
                            "--start", "0", "0", "64", "--yaw", "90"], check=True, capture_output=True)
            with open(out) as f:
                data = json.load(f)
        self.assertEqual(len(data["keys"]), 90)
        self.assertEqual(data["keys"][0][1], [0.0, 0.0, 64.0])
        self.assertAlmostEqual(data["keys"][-1][0], 89 / 30.0)
        hfov = math.degrees(2 * math.atan(18 / 35))
        self.assertLess(data["fov"], hfov)  # wider than 4:3, so SFM needs a smaller value


if __name__ == "__main__":
    unittest.main()
