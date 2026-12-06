#!/usr/bin/env python3
"""Check that an SFM render really moves like the commanded camera.

Stills can look right while the motion is wrong, so this compares motion: for pairs of rendered
frames it recovers the relative rotation and travel direction from the images (SIFT + essential
matrix with the render's true intrinsics) and compares them with the keys gen_sfm_anim.py wrote.

  python3 tools/verify_render.py RENDER_DIR camera.csv --start X Y Z --yaw DEG
      [--fov SFM_FOV] [--size 1280 720] [--step 10]

RENDER_DIR   PNG sequence from File > Export > Movie (frame i = CSV row i), full 1280x720 frames
--fov        the SFM fieldOfView that was keyed (default: derived from the CSV like gen_sfm_anim)
Requires numpy and opencv-python (cv2.SIFT_create, OpenCV >= 4.4).
"""
import argparse
import glob
import math
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sfmcam"))
from gen_sfm_cam import build_keys, csv_aspect, quat_to_mat, sfm_fov  # noqa: E402

# Source camera axes (X forward, Y left, Z up) -> OpenCV camera axes (X right, Y down, Z forward).
SOURCE_TO_CV = np.array([[0, -1, 0], [0, 0, -1], [1, 0, 0]], float)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("render_dir")
    ap.add_argument("csv")
    ap.add_argument("--start", nargs=3, type=float, required=True)
    ap.add_argument("--yaw", type=float, required=True)
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--fov", type=float, default=None, help="SFM fieldOfView that was keyed")
    ap.add_argument("--size", nargs=2, type=int, default=[1280, 720])
    ap.add_argument("--step", type=int, default=10, help="frames between compared pairs")
    a = ap.parse_args()

    _, pos, rot, hfov = build_keys(a.csv, a.start, a.yaw, a.scale)
    pos = np.array(pos)
    fov = a.fov if a.fov is not None else sfm_fov(hfov, csv_aspect(a.csv))
    W, H = a.size
    # fieldOfView spans a 4:3 frame with the render's height.
    f = (H * 4 / 3 / 2) / math.tan(math.radians(fov) / 2)
    K = np.array([[f, 0, W / 2], [0, f, H / 2], [0, 0, 1.0]])
    print(f"SFM fov {fov:.2f} deg -> f {f:.1f} px at {W}x{H}")

    def r_world_to_cam(i):
        x, y, z, w = rot[i]
        return SOURCE_TO_CV @ np.array(quat_to_mat(w, x, y, z)).T

    files = sorted(glob.glob(os.path.join(a.render_dir, "*.png")))
    n = min(len(files), len(rot))
    if n < 2:
        sys.exit("need at least two rendered frames")
    sift, bf, cache = cv2.SIFT_create(6000), cv2.BFMatcher(), {}

    def features(i):
        if i not in cache:
            cache[i] = sift.detectAndCompute(cv2.cvtColor(cv2.imread(files[i]), cv2.COLOR_BGR2GRAY), None)
        return cache[i]

    idx = list(range(0, n, a.step))
    if idx[-1] != n - 1:
        idx.append(n - 1)
    worst = 0.0
    for i, j in zip(idx, idx[1:]):
        (k0, d0), (k1, d1) = features(i), features(j)
        m = [x for x, y in bf.knnMatch(d0, d1, k=2) if x.distance < 0.7 * y.distance]
        p0 = np.float32([k0[x.queryIdx].pt for x in m])
        p1 = np.float32([k1[x.trainIdx].pt for x in m])
        E, inl = cv2.findEssentialMat(p0, p1, K, cv2.RANSAC, 0.999, 0.7)
        _, R, t, _ = cv2.recoverPose(E, p0, p1, K, mask=inl.copy())
        r_cmd = r_world_to_cam(j) @ r_world_to_cam(i).T
        t_cmd = r_world_to_cam(j) @ (pos[i] - pos[j])
        moved = np.linalg.norm(t_cmd) > 1e-6
        d_rot = np.degrees(np.linalg.norm(cv2.Rodrigues(R @ r_cmd.T)[0]))
        d_dir = (np.degrees(np.arccos(np.clip(float(t.ravel() @ (t_cmd / np.linalg.norm(t_cmd))), -1, 1)))
                 if moved else float("nan"))
        worst = max(worst, d_rot)
        print(f"{i:4d}->{j:4d}: inliers {int(inl.sum()):4d}, commanded rot "
              f"{np.degrees(np.linalg.norm(cv2.Rodrigues(r_cmd)[0])):6.2f} deg, render vs keys: "
              f"rot {d_rot:5.2f} deg, travel dir {d_dir:5.1f} deg")
    print(f"worst rotation difference {worst:.2f} deg")


if __name__ == "__main__":
    main()
