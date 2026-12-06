# SFM notes and traps

What was learned getting a real tracked camera to line up in Source Filmmaker. Each item cost at least one wrong render.

## Field of view is "Hor+" on a 4:3 frame
SFM's `fieldOfView` is the horizontal FOV of a **4:3 frame with the render's height**. For a true horizontal FOV `h` on a frame of aspect `W/H`:

```
fov_sfm = 2 · atan( tan(h/2) · (4/3) / (W/H) )
```

For a 1280×720 render the focal length in pixels is then `f = (720 · 4/3 / 2) / tan(fov_sfm / 2)`.

This was confirmed with a calibration move: a camera keyed to pan, tilt, roll and slide 1 m, rendered, and the intrinsics fitted from feature matches against the commanded rotations. The fit gave f = 441.1 px, cx = 640.2, cy = 360.3 for 1280×720 with a 0.10 px residual, which matches the formula.

The sessions' `fieldOfView` control is normalised: raw value = `(fov − 10) / 110`.

## Render the full frame, crop later
A custom portrait size (for example 544×720) does **not** give a portrait camera. SFM renders the 16:9 frame at that height and writes only its **left** columns, so the optical centre (x = 640) ends up outside the saved image. The motion then looks "kind of similar" but is not tracked. Render 1280×720 and centre-crop `720 · W/H` columns for your footage's aspect.

Custom render widths must also be a multiple of 4, or the image comes out sheared.

## Time
Channel logs are clip-local, and the channels clip starts at −5 s. So shot time 0 = log time 5.0, and `gen_sfm_anim.py` writes key times as `5.0 + frame / fps`. Times are stored in units of 1/10000 s.

## Files
- Sessions: `<!-- dmx encoding binary 5 format sfm_session 20 -->`. In sessions, camera channels go through controls: `transform_pos` / `transform_rot` and a normalised `fieldOfView`.
- Ascii animation export: `<!-- dmx encoding keyvalues2 1 format model 18 -->`, CRLF line endings. Root → `exportTags`, `camera`, `animationList` → `DmeChannelsClip`. Channels: `fieldOfView` (degrees), `<transform>_p`, `<transform>_o`, `ShotBoundsChannel`.
- Element ids must be unique: `gen_sfm_anim.py` gives every element in the template a fresh UUID while keeping internal references intact.

## Checking your result
- **Check motion, not stills.** Stills can look right while the camera turns the wrong way. Use `tools/verify_render.py`.
- Compare the ground near your subject: the render's floor and the footage's ground should slide past at the same pixel speed.
- **Camera height:** an eyeballed start point was 57 cm too high once. Use `tools/bsp_floor.py` for the floor and add the solved camera height.
- Look at the centre crop for near geometry (tunnel mouths, rocks) that shows in the frame but not in the footage.

## Import behaviour
- *Import Animation* is absolute: the keys are world positions.
- Importing onto a camera that already has keys is untested; save a backup first.
