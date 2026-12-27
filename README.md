# Blender → Source Filmmaker camera bridge

![Blender track → CSV → DMX → SFM render](media/pipeline.svg)

Drive a **Source Filmmaker** camera with a camera **tracked from real footage in Blender**, so SFM scenes line up with phone or camera video. No SFM plugins, no hand-keyed cameras: export the solved camera from Blender, convert it, import it onto an SFM camera, render, composite.

<!-- Before/after GIFs: add them to media/ (see media/README.md), then delete this comment line and the closing one below.
| Footage | SFM render, same camera | Composite |
|---|---|---|
| ![footage](media/footage.gif) | ![sfm render](media/sfm_render.gif) | ![composite](media/composite.gif) |
-->

## What it does

1. **Blender → CSV.** A small script run inside Blender writes the camera's world transform, lens and sensor for every frame.
2. **CSV → SFM animation file.** `gen_sfm_anim.py` converts Blender's axes and metres to Source's axes and inches, places the path at a start point and heading in your SFM map, converts the field of view to SFM's convention and writes a native animation file.
3. **In SFM**, right-click the camera → *Import Animation*. The camera now moves exactly like the real one, frame for frame.
4. **Check the motion** of the render against the keys (`verify_render.py`), not just still frames.

The core scripts use only the Python 3 standard library. They include a reader and writer for Valve's binary DMX format (`dmxbin.py`, `dmxbin_write.py`), written from the format description.

## Why this is fiddly (and what the scripts handle for you)

- **Axes and units.** Blender is Z-up in metres and its camera looks down −Z. Source is X forward, Y left, Z up, in inches, and its camera looks down +X. See [docs/coordinates.md](docs/coordinates.md).
- **SFM's field of view is not the real horizontal FOV.** Source is "Hor+": `fieldOfView` is the horizontal FOV of a **4:3** frame with the render's height. A 60° horizontal FOV on a 16:9 render must be keyed as about 46.8°. The scripts convert this for you.
- **Portrait renders are not portrait cameras.** Ask SFM for 544×720 and it renders the 1280×720 frame and saves the *left* 544 columns, so the optical centre lands outside the image. Always render the full 16:9 frame and centre-crop afterwards.
- **Log time ≠ shot time.** An animation file's channel times are clip-local: shot time 0 is log time 5.0. Keys written without the offset land before the shot and the camera never moves.

More detail in [docs/sfm-notes.md](docs/sfm-notes.md).

## Requirements

- Blender (any recent version) with a tracked or animated camera.
- Source Filmmaker (free on Steam).
- Python 3.8+. `tools/bsp_floor.py` needs `numpy`; `tools/verify_render.py` needs `numpy` and `opencv-python`: `pip install -r requirements.txt`.

## Workflow

### 1. Solve the camera in Blender
Any solve works: Blender's motion tracker, COLMAP, or a hand-animated camera. Scale it to real metres and level the ground, so 1 Blender unit = 1 m and Z is up. Set the scene frame range and fps to the shot.

### 2. Export it to CSV
Open `blender/export_camera_csv.py` in Blender's *Scripting* tab, set `CAMERA_NAME` (empty = scene camera) and `OUT_PATH` (empty = next to the .blend), and run it. It writes:

```
frame, x_m, y_m, z_m, qw, qx, qy, qz, lens_mm, sensor_w_mm, sensor_h_mm, sensor_fit, res_x, res_y
```

One row per frame, from `matrix_world`, so parents and constraints are included. See [examples/dolly_pan_30fps.csv](examples/dolly_pan_30fps.csv).

### 3. Make the template (once)
SFM's import needs an animation file in its own layout, so the script patches one SFM exported itself instead of writing one from scratch:

1. In SFM, create a camera (Animation Set Editor → `+` → Create Animation Set for New Camera) and give it a key or two.
2. Right-click the camera → *Export Animation*, tick **Ascii**, save it as `cam_anim_ascii.dmx`.

### 4. Pick the start point in your map
Move an SFM camera to where the shot should start and note its position (inches) and heading (degrees counter-clockwise from +X seen from above; left is positive). Or save the session and let the script read it with `--marker session.dmx [--marker-camera camera1]`.

Camera height matters: use the floor under that point plus the real camera height from your solve. `tools/bsp_floor.py MAP.bsp X Y Z` reads the floor height straight from the map file.

### 5. Write the animation file

```bash
python3 sfmcam/gen_sfm_anim.py \
    --template cam_anim_ascii.dmx \
    --csv Camera_sfm.csv \
    --start 1024 -512 64 --yaw 90 \
    --fps 30 \
    --out my_shot_cam.dmx
```

| Option | Meaning |
|---|---|
| `--start X Y Z` | camera position at the first frame, Source units (inches) |
| `--yaw DEG` | heading at the first frame |
| `--marker FILE` | read `--start`/`--yaw` from a camera in a saved SFM session instead |
| `--fps` | shot frame rate (default 30) |
| `--fov DEG` | override the true horizontal FOV (default: from the Blender lens and sensor) |
| `--aspect W/H` | aspect the FOV refers to (default: the CSV's resolution). Use `1.7778` for a plain 16:9 render |
| `--sfm-fov` | `--fov` is already an SFM value; skip the conversion |
| `--scale K` | multiply travelled distance only (rotations are untouched) |

The path is made relative to its first frame, rotated so the first heading equals `--yaw`, and moved to `--start`. Only one FOV key is written, so zooms are not supported yet.

### 6. Import and render
1. Copy the file into `usermod/elements/sessions/`.
2. In SFM, right-click the shot camera → *Import Animation*. The import is absolute (world positions).
3. *File → Export → Movie*: image sequence, PNG, **1280×720**, Depth of Field off.
4. Centre-crop the frames to your footage's aspect before compositing.

### 7. Verify the motion

```bash
python3 tools/verify_render.py renders/my_shot/ Camera_sfm.csv --start 1024 -512 64 --yaw 90
```

For pairs of frames it recovers the camera's rotation and travel direction from the rendered images and compares them with the keys. On a 5 s handheld walking shot the render matched the solve within 0.1–0.4°.

## Live helpers inside SFM
`bridge/` is an MCP server plus a script inside SFM that together let an assistant run commands in SFM; setup is in [bridge/README.md](bridge/README.md). `sfm/claude_sfm_tools.py` runs on top of it (Python 2.7). The helpers:

- add models and cameras and remove them, with no clicks;
- read the Work Camera's position;
- apply a model's preset animations, or pose a model from one frame;
- key a tracked camera path (`sfmcam/camera_keys.py` makes the JSON);
- export the movie through SFM's own dialog.

SFM's right-click menus stay out of reach: opening them from a script crashed SFM.

## Repository layout

```
blender/export_camera_csv.py   run inside Blender: camera → CSV
sfmcam/gen_sfm_anim.py         CSV → SFM animation file (Import Animation)   ← main tool
sfmcam/gen_sfm_cam.py          conversion core (build_keys, sfm_fov); can also write keys into a binary session
sfmcam/camera_keys.py          CSV → JSON keys for the live import_camera()
sfm/claude_sfm_tools.py        helpers that run inside SFM through the bridge
bridge/                        SFM bridge: script inside SFM, MCP server, menu scripts, tests
sfmcam/dmxbin.py               binary DMX reader (python3 sfmcam/dmxbin.py file.dmx prints the element tree)
sfmcam/dmxbin_write.py         binary DMX writer
tools/bsp_floor.py             floor height under a point in a Source .bsp
tools/verify_render.py         render motion vs commanded keys
examples/                      a synthetic 3 s dolly-and-pan camera
tests/                         python3 -m unittest discover tests
```

### Other inputs
`gen_sfm_cam.build_keys` also reads an Unreal-convention CSV (`frame, PosX_cm, PosY_cm, PosZ_cm, Pitch_deg, Yaw_deg, Roll_deg[, FOV_h]`, X forward, Y right, centimetres), such as camera paths made for Unreal-based games.

## Limitations and roadmap
- One FOV key per shot (no zooms yet).
- The file route still ends with a manual *Import Animation* click. The live helpers key the camera and export the movie without it, through the bridge.
- `gen_sfm_cam.py`'s session-writer mode is less tested than the animation-file route.
- Planned: the reverse direction (SFM models composited into real footage with matched lighting).

## Prior art
`advancedfx`'s BVH importer brings camera motion (without FOV) into SFM, mostly for game-demo cameras. I haven't found another public pipeline that takes a camera solved from real footage into a native SFM camera animation.

## License
MIT, see [LICENSE](LICENSE). Source Filmmaker and the DMX format belong to Valve; this project contains no Valve code or game assets.
