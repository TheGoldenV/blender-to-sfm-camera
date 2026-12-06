"""Write a Source Filmmaker session whose shot camera follows the solved camera path.

Takes a base session saved by SFM (one camera animation set, set as the shot camera)
and fills the camera's transform_pos / transform_rot logs with one key per frame.

Input CSV (format detected from the header):
  Blender  (blender_export_cam.py): frame, x_m, y_m, z_m, qw, qx, qy, qz, lens_mm, sensor_w_mm, ...
           Blender world (Z up, right-handed, metres); camera looks along local -Z, +Y up.
  Unreal   (FicsIt-Cam CSV): frame, PosX_cm, PosY_cm, PosZ_cm, Pitch_deg, Yaw_deg, Roll_deg [, FOV_h]
           (X forward, Y right, Z up, centimetres, UE FRotator degrees)
The path is made relative to its first frame, then placed with --start/--yaw.

Source/SFM: X forward, Y left, Z up, 1 unit = 1 inch; camera looks along local +X.

Usage:
  python3 sfmcam/gen_sfm_cam.py --base base_session.dmx --csv path.csv --out cam_path.dmx
      [--start X Y Z] [--yaw DEG] [--fps 30] [--fov DEG] [--aspect W/H] [--scale K]
--start   SFM world position (inches) of the camera at the first frame
--yaw     SFM world heading (deg, counter-clockwise from +X seen from above) at the first frame
--fov     true horizontal FOV override (default: from the Blender lens/sensor, or the CSV's FOV_h)
--aspect  aspect (W/H) the FOV refers to (default: the CSV's res_x/res_y, else 16:9)

The FOV is converted to SFM's fieldOfView convention (see sfm_fov). This route edits a whole
binary session; the animation-file route (gen_sfm_anim.py) is the one used for finished shots.
"""
import argparse
import csv
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dmxbin  # noqa: E402
import dmxbin_write  # noqa: E402

CM_PER_UNIT = 2.54


def ue_axes(pitch, yaw, roll):
    """Unreal FRotationMatrix axes (forward, right, up) in Unreal world coordinates."""
    p, y, r = (math.radians(v) for v in (pitch, yaw, roll))
    sp, cp, sy, cy, sr, cr = math.sin(p), math.cos(p), math.sin(y), math.cos(y), math.sin(r), math.cos(r)
    fwd = (cp * cy, cp * sy, sp)
    right = (sr * sp * cy - cr * sy, sr * sp * sy + cr * cy, -sr * cp)
    up = (-(cr * sp * cy + sr * sy), cy * sr - cr * sp * sy, cr * cp)
    return fwd, right, up


def sfm_fov(hfov_deg, aspect):
    """True horizontal FOV of a frame with width/height = aspect -> SFM fieldOfView.

    Source cameras are "Hor+": fieldOfView is the horizontal FOV of a 4:3 frame with the
    render's height, so the same value shows more on the sides of a wider render.
    """
    t = math.tan(math.radians(hfov_deg) / 2)
    return math.degrees(2 * math.atan(t * (4.0 / 3.0) / aspect))


def csv_aspect(csv_path):
    """Aspect (res_x / res_y) stored in a Blender CSV, or 16:9 if the CSV has none."""
    with open(csv_path) as f:
        r = next(csv.DictReader(f))
    return float(r["res_x"]) / float(r["res_y"]) if "res_x" in r else 16 / 9


def quat_to_mat(w, x, y, z):
    """Quaternion (w, x, y, z) -> rotation matrix (rows)."""
    return (
        (1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
        (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
        (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)),
    )


def blender_hfov(r):
    """Horizontal FOV (deg) of a Blender camera row from blender_export_cam.py."""
    lens, sw, sh = float(r["lens_mm"]), float(r["sensor_w_mm"]), float(r["sensor_h_mm"])
    rx, ry = float(r["res_x"]), float(r["res_y"])
    fit = r["sensor_fit"]
    if fit == "AUTO":
        fit = "HORIZONTAL" if rx >= ry else "VERTICAL"
    if fit == "HORIZONTAL":
        return math.degrees(2 * math.atan(sw / 2 / lens))
    # Vertical fit: sensor height spans the image height.
    return math.degrees(2 * math.atan((sh / 2 / lens) * rx / ry))


def mat_to_quat(m):
    """Rotation matrix (rows) -> quaternion (x, y, z, w)."""
    (m00, m01, m02), (m10, m11, m12), (m20, m21, m22) = m
    t = m00 + m11 + m22
    if t > 0:
        s = math.sqrt(t + 1.0) * 2
        return ((m21 - m12) / s, (m02 - m20) / s, (m10 - m01) / s, 0.25 * s)
    if m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2
        return (0.25 * s, (m01 + m10) / s, (m02 + m20) / s, (m21 - m12) / s)
    if m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2
        return ((m01 + m10) / s, 0.25 * s, (m12 + m21) / s, (m02 - m20) / s)
    s = math.sqrt(1.0 + m22 - m00 - m11) * 2
    return ((m02 + m20) / s, (m12 + m21) / s, 0.25 * s, (m10 - m01) / s)


def build_keys(csv_path, start=(0.0, 0.0, 0.0), yaw=0.0, scale=1.0, fov=None):
    """Read a Blender or Unreal camera CSV and return (frames, positions, quaternions, hfov).

    frames are relative to the first row; positions in Source inches placed at `start`
    with the first frame's heading turned to `yaw`; quaternions (x, y, z, w).
    """
    with open(csv_path) as fh:
        rows = list(csv.DictReader(fh))
    samples = []  # (frame, position in Source units, (fwd, left, up)) before placement
    if "qw" in rows[0]:
        # Blender: same world handedness and Z-up as Source; metres -> inches.
        x0, y0, z0 = (float(rows[0][k]) for k in ("x_m", "y_m", "z_m"))
        f0 = int(rows[0]["frame"])
        for r in rows:
            p = tuple((float(r[k]) - o) * scale * 100.0 / CM_PER_UNIT
                      for k, o in (("x_m", x0), ("y_m", y0), ("z_m", z0)))
            m = quat_to_mat(float(r["qw"]), float(r["qx"]), float(r["qy"]), float(r["qz"]))
            col = lambda j: (m[0][j], m[1][j], m[2][j])  # noqa: E731
            cx, cy, cz = col(0), col(1), col(2)
            fwd = tuple(-v for v in cz)   # Blender camera looks down -Z
            left = tuple(-v for v in cx)  # Blender camera +X is screen right
            samples.append((int(r["frame"]) - f0, p, (fwd, left, cy)))
        if fov is None:
            fov = blender_hfov(rows[0])
    else:
        for r in rows:
            X, Y, Z = (float(r[k]) * scale / CM_PER_UNIT for k in ("PosX_cm", "PosY_cm", "PosZ_cm"))
            fwd, right, up = ue_axes(float(r["Pitch_deg"]), float(r["Yaw_deg"]), float(r["Roll_deg"]))
            # UE (left-handed, Y right) -> Source (right-handed, Y left): flip Y.
            samples.append((int(r["frame"]), (X, -Y, Z),
                            ((fwd[0], -fwd[1], fwd[2]), (-right[0], right[1], -right[2]), (up[0], -up[1], up[2]))))
        p0 = samples[0][1]
        samples = [(fr, tuple(v - o for v, o in zip(p, p0)), ax) for fr, p, ax in samples]
        if fov is None and "FOV_h" in rows[0]:
            fov = float(rows[0]["FOV_h"])

    # Rotate about Z so the first frame's heading becomes --yaw, then translate to --start.
    f0 = samples[0][2][0]
    h = math.radians(yaw) - math.atan2(f0[1], f0[0])
    ch, shh = math.cos(h), math.sin(h)

    def rz(v):
        return (v[0] * ch - v[1] * shh, v[0] * shh + v[1] * ch, v[2])

    sx, sy, sz = start
    frames, pos, rot = [], [], []
    for fr, p, (f, left, u) in samples:
        q = rz(p)
        f, left, u = rz(f), rz(left), rz(u)
        m = ((f[0], left[0], u[0]), (f[1], left[1], u[1]), (f[2], left[2], u[2]))
        frames.append(fr)
        pos.append((sx + q[0], sy + q[1], sz + q[2]))
        rot.append(mat_to_quat(m))

    # Keep quaternion signs continuous so interpolation never takes the long way.
    for i in range(1, len(rot)):
        if sum(x * y for x, y in zip(rot[i], rot[i - 1])) < 0:
            rot[i] = tuple(-x for x in rot[i])

    return frames, pos, rot, fov


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--start", nargs=3, type=float, default=[0.0, 0.0, 0.0])
    ap.add_argument("--yaw", type=float, default=0.0)
    ap.add_argument("--fps", type=float, default=30.0)
    ap.add_argument("--fov", type=float, default=None, help="true horizontal FOV in degrees (default: from the CSV)")
    ap.add_argument("--sfm-fov", action="store_true", help="--fov is already an SFM fieldOfView, no conversion")
    ap.add_argument("--aspect", type=float, default=None, help="aspect W/H of the FOV (default: CSV res_x/res_y)")
    ap.add_argument("--scale", type=float, default=1.0, help="multiplies travelled distance only")
    a = ap.parse_args()

    header, els, strings = dmxbin.load(a.base)
    by_index = {i: e for i, e in enumerate(els)}

    def attr(el, name):
        for an, t, v in el["_attrs"]:
            if an == name:
                return t, v
        raise KeyError(name)

    def set_attr(el, name, value):
        for k, (an, t, v) in enumerate(el["_attrs"]):
            if an == name:
                el["_attrs"][k] = (an, t, value)
                return
        raise KeyError(name)

    def ref(el, name):
        t, v = attr(el, name)
        return by_index[v[1]]

    def channel(name):
        hits = [e for e in els if e["_type"] == "DmeChannel" and e["_name"] == name]
        if len(hits) != 1:
            sys.exit(f"expected one channel '{name}', found {len(hits)}")
        return hits[0]

    def layer(ch):
        log = ref(ch, "log")
        t, layers = attr(log, "layers")
        return log, by_index[layers[0][1]]

    # Clip-local time offset: log time = shot time - channels clip start.
    clip = [e for e in els if e["_type"] == "DmeChannelsClip"]
    if len(clip) != 1:
        sys.exit(f"expected one channels clip, found {len(clip)}")
    tf = ref(clip[0], "timeFrame")
    t0 = -attr(tf, "start")[1][1]

    frames, pos, rot, fov = build_keys(a.csv, a.start, a.yaw, a.scale, a.fov)
    if fov is not None and not a.sfm_fov:
        fov = sfm_fov(fov, a.aspect or csv_aspect(a.csv))
    times = [("time", round(t0 + fr / a.fps, 4)) for fr in frames]

    for name, values in (("transform_pos", pos), ("transform_rot", rot)):
        log, lay = layer(channel(name))
        set_attr(lay, "times", times)
        set_attr(lay, "values", values)

    # Field of view (normalised control 0..1 over lerp lo..hi) as a single key.
    if fov is not None:
        ch = channel("fieldOfView")
        ctl = ref(ch, "fromElement")
        op = ref(ch, "toElement")
        lo, hi = attr(op, "lo")[1], attr(op, "hi")[1]
        norm = (fov - lo) / (hi - lo)
        set_attr(ctl, "value", norm)
        set_attr(op, "value", norm)
        set_attr(op, "result", fov)
        log, lay = layer(ch)
        set_attr(lay, "times", [times[0]])
        set_attr(lay, "values", [norm])

    # Session frame rate.
    for e in els:
        for an, t, v in e["_attrs"]:
            if an == "frameRate":
                set_attr(e, "frameRate", float(a.fps))

    dmxbin_write.write(a.out, header, els, strings)
    print(f"wrote {len(times)} keys, log time {times[0][1]}..{times[-1][1]} s, fov {fov}, "
          f"start {pos[0]}, end {pos[-1]}")


if __name__ == "__main__":
    main()
