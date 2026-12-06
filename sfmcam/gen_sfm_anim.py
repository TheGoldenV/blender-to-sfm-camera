"""Write an SFM camera animation file (for right-click camera -> Import Animation) from a tracked camera CSV.

Uses an animation file that SFM exported with "Ascii" ticked as the template (see README, "Make the template"):
the camera's position, orientation and fieldOfView channels get one key per frame, every element
id is replaced with a new one, and the export tags are updated.

Usage:
  python3 sfmcam/gen_sfm_anim.py --template cam_anim_ascii.dmx --csv Camera_sfm.csv --out car_cam_anim.dmx
      [--start X Y Z] [--yaw DEG] [--fps 30] [--fov DEG] [--scale K]
--start/--yaw place the first frame in the SFM map (inches; degrees CCW from +X).
--marker SESSION.dmx [--marker-camera NAME] takes --start and --yaw from a camera the user placed
  and saved in SFM (its current position and heading; its pitch and roll are ignored).
Input CSV formats: see gen_sfm_cam.py (Blender export or the FicsIt-Cam Unreal CSV).
"""
import argparse
import math
import os
import re
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dmxbin  # noqa: E402
from gen_sfm_cam import build_keys, csv_aspect, quat_to_mat, sfm_fov  # noqa: E402

CLIP_T0 = 5.0  # template channels clip starts at -5 s, so shot time 0 = log time 5


def fmt(v):
    return f"{v:.10g}"


def replace_array(text, start_at, attr, items):
    """Replace the [ ... ] block of `"attr" "<type>_array"` that follows position start_at."""
    m = re.compile(r'"%s" "\w+_array"\s*\n(\s*)\[' % re.escape(attr)).search(text, start_at)
    if not m:
        raise ValueError(f"{attr} array not found after {start_at}")
    indent = m.group(1)
    open_end = m.end()
    close = text.index("]", open_end)
    inner = ",\n".join(f'{indent}\t"{x}"' for x in items)
    body = f"\n{inner}\n{indent}" if items else f"\n{indent}"
    return text[:open_end] + body + text[close:]


def channel_pos(text, name):
    i = text.find(f'"name" "string" "{name}"')
    if i < 0:
        raise ValueError(f"channel {name} not found")
    return i


def marker_pose(session, camera_name=None):
    """Position (inches) and heading (deg) of a camera in a saved SFM session."""
    header, els, strings = dmxbin.load(session)
    attrs = [dict((an, v) for an, t, v in e["_attrs"]) for e in els]
    cams = [i for i, e in enumerate(els) if e["_type"] == "DmeCamera"
            and (camera_name is None or e["_name"] == camera_name)]
    if len(cams) != 1:
        names = [e["_name"] for e in els if e["_type"] == "DmeCamera"]
        sys.exit(f"pick a camera with --marker-camera; cameras in session: {names}")
    tr = attrs[cams[0]]["transform"][1]
    # The transform control whose position channel drives this camera's transform holds the current pose.
    a = attrs[tr]
    for e, ca in zip(els, attrs):
        if e["_type"] == "DmeTransformControl" and "positionChannel" in ca:
            ch = attrs[ca["positionChannel"][1]]
            if ch.get("toElement") == ("el", tr):
                a = ca
                break
    pos = a.get("valuePosition", a.get("position"))
    qx, qy, qz, qw = a.get("valueOrientation", a.get("orientation"))
    m = quat_to_mat(qw, qx, qy, qz)
    yaw = math.degrees(math.atan2(m[1][0], m[0][0]))  # heading of camera +X (forward)
    return tuple(pos), yaw, els[cams[0]]["_name"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--template", required=True)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--start", nargs=3, type=float, default=[0.0, 0.0, 0.0])
    ap.add_argument("--yaw", type=float, default=0.0)
    ap.add_argument("--fps", type=float, default=30.0)
    ap.add_argument("--fov", type=float, default=None, help="true horizontal FOV of the footage (deg)")
    ap.add_argument("--sfm-fov", action="store_true", help="--fov is already an SFM fieldOfView, no conversion")
    ap.add_argument("--aspect", type=float, default=None, help="render width/height (default: CSV res_x/res_y)")
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--marker", help="saved SFM session with the placed start camera")
    ap.add_argument("--marker-camera", help="name of the marker camera if the session has several")
    a = ap.parse_args()
    if a.marker:
        start, yaw, cam_name = marker_pose(a.marker, a.marker_camera)
        a.start, a.yaw = list(start), yaw
        print(f"marker {cam_name}: start {tuple(round(c, 2) for c in start)} in, heading {yaw:.2f} deg")

    frames, pos, rot, fov = build_keys(a.csv, a.start, a.yaw, a.scale, a.fov)
    if fov is not None and not a.sfm_fov:
        # SFM/Source defines fieldOfView as the horizontal FOV of a 4:3 frame with the render's height
        # (verified with a calibration render). Convert from the footage's true hFOV.
        fov = sfm_fov(fov, a.aspect or csv_aspect(a.csv))
    times = [f"{CLIP_T0 + fr / a.fps:.4f}" for fr in frames]
    with open(a.template, encoding="utf-8") as f:
        text = f.read()

    # Position and orientation channels (named "<transform>_p" / "_o" in SFM's export).
    p_name = re.search(r'"name" "string" "([^"]*_p)"', text).group(1)
    o_name = re.search(r'"name" "string" "([^"]*_o)"', text).group(1)
    for name, values in ((p_name, [" ".join(fmt(c) for c in p) for p in pos]),
                         (o_name, [" ".join(fmt(c) for c in q) for q in rot])):
        text = replace_array(text, channel_pos(text, name), "times", times)
        text = replace_array(text, channel_pos(text, name), "values", values)

    if fov is not None:
        text = replace_array(text, channel_pos(text, "fieldOfView"), "times", [times[0]])
        text = replace_array(text, channel_pos(text, "fieldOfView"), "values", [fmt(fov)])
        text = re.sub(r'("fieldOfView" "float" ")[^"]*"', rf'\g<1>{fmt(fov)}"', text)

    # Static camera transform = first key.
    text = re.sub(r'("position" "vector3" ")[^"]*"', rf'\g<1>{" ".join(fmt(c) for c in pos[0])}"', text)
    text = re.sub(r'("orientation" "quaternion" ")[^"]*"', rf'\g<1>{" ".join(fmt(c) for c in rot[0])}"', text)

    # Shot bounds and export tags cover exactly the tracked frames.
    n = frames[-1] + 1
    end_t = CLIP_T0 + n / a.fps
    text = replace_array(text, channel_pos(text, "ShotBoundsChannel"), "times",
                         [f"{CLIP_T0 - 0.0001:.4f}", f"{CLIP_T0:.4f}", f"{end_t:.4f}"])
    fps_txt = f"{a.fps:g}"
    text = re.sub(r'("frameCount" "int" ")[^"]*"', rf'\g<1>{n}"', text)
    text = re.sub(r'("frameRate" "string" ")[^"]*"', rf'\g<1>{fps_txt}fps"', text)
    text = re.sub(r'("frameRange" "string" ")[^"]*"', rf'\g<1>0-{n - 1}x1"', text)
    text = re.sub(r'("timeRange" "string" ")[^"]*"', rf'\g<1>0-{n / a.fps:g}"', text)
    text = re.sub(r'("frameRate" "float" ")[^"]*"', rf'\g<1>{fps_txt}"', text)

    # Fresh element ids, mapped consistently so internal references stay intact.
    ids = {}

    def new_id(m):
        old = m.group(0)
        if old not in ids:
            ids[old] = str(uuid.uuid4())
        return ids[old]

    text = re.sub(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", new_id, text)

    with open(a.out, "w", encoding="utf-8", newline="\r\n") as f:  # SFM writes CRLF
        f.write(text)
    print(f"wrote {len(frames)} keys ({n / a.fps:.3f} s at {a.fps:g} fps), fov {fov}, "
          f"first {tuple(round(c, 2) for c in pos[0])}, last {tuple(round(c, 2) for c in pos[-1])}, "
          f"{len(ids)} ids renewed")


if __name__ == "__main__":
    main()
