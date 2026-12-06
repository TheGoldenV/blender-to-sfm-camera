# Coordinates and conversion

## Conventions

| | Blender | Source / SFM |
|---|---|---|
| Up axis | +Z | +Z |
| Handedness | right-handed | right-handed |
| Units | metres (× scene unit scale) | inches (1 m = 39.37 units) |
| Camera looks along | local −Z, +Y up, +X right | local +X, +Z up, +Y left |
| Quaternion order | (w, x, y, z) | (x, y, z, w) |

Both worlds are right-handed and Z-up, so world positions convert with a plain scale. Only the camera's local axes need remapping:

```
Source forward = −Z_blender
Source left    = −X_blender
Source up      = +Y_blender
```

`build_keys` builds a rotation matrix from those three columns and turns it into a Source quaternion. Consecutive quaternions are sign-flipped where needed so SFM's slerp never goes the long way round.

## Placement

The solved path is made relative to its first frame, then:

1. rotated about Z so the first frame's heading equals `--yaw`;
2. translated so the first frame sits at `--start`.

Heading is measured counter-clockwise from +X seen from above, so a positive yaw turns **left**. From a quaternion (x, y, z, w) the forward vector is

```
fwd = (1 − 2(y² + z²),  2(xy + wz),  2(xz − wy))
heading = atan2(fwd.y, fwd.x)
```

`gen_sfm_anim.py --marker session.dmx` uses this to read the start pose of a camera you placed and saved in SFM. Its pitch and roll are ignored; the solve supplies those.

## Unreal-convention input

The Unreal CSV path (X forward, Y right, Z up, centimetres, FRotator degrees) is left-handed. It is converted by flipping Y on positions and on each camera axis, then placed the same way.
