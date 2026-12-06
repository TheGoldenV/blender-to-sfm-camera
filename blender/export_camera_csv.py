"""Run inside Blender: export a tracked camera's per-frame world transform to CSV for gen_sfm_cam.py.

Uses the scene camera (or the object named in CAMERA_NAME) over the scene frame range.
Writes next to the .blend as <camera>_sfm.csv unless OUT_PATH is set.
Columns: frame, x_m, y_m, z_m, qw, qx, qy, qz, lens_mm, sensor_w_mm, sensor_h_mm, sensor_fit, res_x, res_y
"""
import csv
import os

import bpy

CAMERA_NAME = ""   # empty = scene.camera
OUT_PATH = ""      # empty = next to the .blend

scene = bpy.context.scene
cam = bpy.data.objects[CAMERA_NAME] if CAMERA_NAME else scene.camera
out = OUT_PATH or os.path.join(bpy.path.abspath("//") or os.getcwd(), f"{cam.name}_sfm.csv")
scale = scene.unit_settings.scale_length or 1.0
rx = scene.render.resolution_x * scene.render.pixel_aspect_x
ry = scene.render.resolution_y * scene.render.pixel_aspect_y

frame_now = scene.frame_current
with open(out, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["frame", "x_m", "y_m", "z_m", "qw", "qx", "qy", "qz",
                "lens_mm", "sensor_w_mm", "sensor_h_mm", "sensor_fit", "res_x", "res_y"])
    for fr in range(scene.frame_start, scene.frame_end + 1):
        scene.frame_set(fr)
        m = cam.matrix_world
        loc = m.to_translation() * scale
        q = m.to_quaternion()
        d = cam.data
        w.writerow([fr, f"{loc.x:.6f}", f"{loc.y:.6f}", f"{loc.z:.6f}",
                    f"{q.w:.8f}", f"{q.x:.8f}", f"{q.y:.8f}", f"{q.z:.8f}",
                    f"{d.lens:.4f}", f"{d.sensor_width:.4f}", f"{d.sensor_height:.4f}",
                    d.sensor_fit, int(rx), int(ry)])
scene.frame_set(frame_now)
print(f"wrote {scene.frame_end - scene.frame_start + 1} frames to {out}")
