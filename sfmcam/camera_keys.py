#!/usr/bin/env python3
"""Camera CSV (Blender or Unreal) -> JSON keys for import_camera() in sfm/claude_sfm_tools.py.

    python3 sfmcam/camera_keys.py path.csv out.json --start X Y Z --yaw DEG
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gen_sfm_cam import build_keys, csv_aspect, sfm_fov  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("csv")
    ap.add_argument("out")
    ap.add_argument("--start", nargs=3, type=float, default=[0.0, 0.0, 0.0])
    ap.add_argument("--yaw", type=float, default=0.0)
    ap.add_argument("--fps", type=float, default=30.0)
    ap.add_argument("--fov", type=float, default=None, help="true horizontal FOV in degrees (default: from the CSV)")
    ap.add_argument("--aspect", type=float, default=None, help="render width/height (default: CSV res_x/res_y)")
    ap.add_argument("--scale", type=float, default=1.0, help="multiplies travelled distance only")
    a = ap.parse_args()

    frames, pos, rot, fov = build_keys(a.csv, a.start, a.yaw, a.scale, a.fov)
    if fov is not None:
        fov = sfm_fov(fov, a.aspect or csv_aspect(a.csv))  # SFM's fieldOfView refers to a 4:3 frame
    keys = [[f / a.fps, list(p), list(q)] for f, p, q in zip(frames, pos, rot)]
    with open(a.out, "w") as fh:
        json.dump({"fov": fov, "keys": keys}, fh)
    print(f"wrote {len(keys)} keys, SFM fov {fov}")


if __name__ == "__main__":
    main()
