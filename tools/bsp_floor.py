"""Floor height under a point in a Source BSP (v19-21): vertical ray against solid brushes
and displacement surfaces.

Usage: python3 tools/bsp_floor.py MAP.bsp X Y Z   (X Y Z in Source units / inches)
Requires numpy.
Prints the highest solid surface below (X, Y, Z), what it is, and the gap in units / metres.
"""
import struct
import sys

import numpy as np

path = sys.argv[1]
X, Y, Z = (float(v) for v in sys.argv[2:5])
with open(path, "rb") as f:
    data = f.read()
ident, version = struct.unpack_from("<4si", data, 0)
assert ident == b"VBSP", ident
lumps = [struct.unpack_from("<iiii", data, 8 + 16 * i) for i in range(64)]   # ofs, len, ver, fourCC


def lump(i):
    o, n = lumps[i][0], lumps[i][1]
    return data[o:o + n]


planes = np.frombuffer(lump(1), dtype=np.dtype([("n", "<f4", 3), ("d", "<f4"), ("t", "<i4")]))
brushes = np.frombuffer(lump(18), dtype=np.dtype([("first", "<i4"), ("num", "<i4"), ("contents", "<i4")]))
bsides = np.frombuffer(lump(19), dtype=np.dtype([("plane", "<u2"), ("tex", "<i2"), ("disp", "<i2"), ("bevel", "<i2")]))
CONTENTS_SOLID, CONTENTS_GRATE = 0x1, 0x8
CONTENTS_PLAYERCLIP, CONTENTS_MONSTERCLIP = 0x10000, 0x20000

best = (-1e9, None)
for bi, b in enumerate(brushes):
    if not (b["contents"] & (CONTENTS_SOLID | CONTENTS_GRATE)):
        continue
    if b["contents"] & (CONTENTS_PLAYERCLIP | CONTENTS_MONSTERCLIP):
        continue
    lo, hi, ok = -1e9, 1e9, True
    for s in bsides[b["first"]:b["first"] + b["num"]]:
        p = planes[s["plane"]]
        nx, ny, nz = p["n"]
        rhs = p["d"] - nx * X - ny * Y            # constraint nz * z <= rhs
        if abs(nz) < 1e-6:
            if rhs < -0.01:
                ok = False
                break
        elif nz > 0:
            hi = min(hi, rhs / nz)
        else:
            lo = max(lo, rhs / nz)
    if ok and lo <= hi and hi <= Z + 0.01 and hi > best[0]:
        best = (hi, f"brush {bi} (contents 0x{int(b['contents']):x})")

# displacements: triangles from dispverts over the base face
faces = np.frombuffer(lump(7), dtype=np.dtype([("plane", "<u2"), ("side", "u1"), ("onnode", "u1"), ("firstedge", "<i4"),
                                               ("numedges", "<i2"), ("texinfo", "<i2"), ("dispinfo", "<i2"),
                                               ("fogid", "<i2"), ("styles", "u1", 4), ("lightofs", "<i4"),
                                               ("area", "<f4"), ("lmmins", "<i4", 2), ("lmsize", "<i4", 2),
                                               ("origface", "<i4"), ("numprims", "<u2"), ("firstprim", "<u2"),
                                               ("smooth", "<u4")]))
verts = np.frombuffer(lump(3), dtype="<f4").reshape(-1, 3)
edges = np.frombuffer(lump(12), dtype="<u2").reshape(-1, 2)
surfedges = np.frombuffer(lump(13), dtype="<i4")
DI = 176                                                      # sizeof(ddispinfo_t)
di_raw = lump(26)
dverts = np.frombuffer(lump(33), dtype=np.dtype([("vec", "<f4", 3), ("dist", "<f4"), ("alpha", "<f4")]))
for fi, fc in enumerate(faces):
    if fc["dispinfo"] < 0:
        continue
    o = int(fc["dispinfo"]) * DI
    start = np.array(struct.unpack_from("<3f", di_raw, o))
    vstart, = struct.unpack_from("<i", di_raw, o + 12)
    power, = struct.unpack_from("<i", di_raw, o + 20)
    se = surfedges[fc["firstedge"]:fc["firstedge"] + fc["numedges"]]
    corners = [verts[edges[e][0]] if e >= 0 else verts[edges[-e][1]] for e in se]
    if len(corners) != 4:
        continue
    k0 = int(np.argmin([np.linalg.norm(c - start) for c in corners]))
    c = [corners[(k0 + i) % 4] for i in range(4)]
    n = 2 ** power + 1
    bb = np.array(c)
    if not (bb[:, 0].min() - 600 <= X <= bb[:, 0].max() + 600 and bb[:, 1].min() - 600 <= Y <= bb[:, 1].max() + 600):
        continue
    P = np.zeros((n, n, 3))
    for i in range(n):          # row along c0->c3 ... standard Source ordering
        for j in range(n):
            u, v = j / (n - 1), i / (n - 1)
            a = c[0] + (c[1] - c[0]) * v
            b2 = c[3] + (c[2] - c[3]) * v
            base = a + (b2 - a) * u
            dv = dverts[vstart + i * n + j]
            P[i, j] = base + np.array(dv["vec"]) * dv["dist"]
    for i in range(n - 1):
        for j in range(n - 1):
            for tri in ((P[i, j], P[i + 1, j], P[i + 1, j + 1]), (P[i, j], P[i + 1, j + 1], P[i, j + 1])):
                A_, B_, C_ = tri
                # barycentric in XY
                den = (B_[1] - C_[1]) * (A_[0] - C_[0]) + (C_[0] - B_[0]) * (A_[1] - C_[1])
                if abs(den) < 1e-9:
                    continue
                w1 = ((B_[1] - C_[1]) * (X - C_[0]) + (C_[0] - B_[0]) * (Y - C_[1])) / den
                w2 = ((C_[1] - A_[1]) * (X - C_[0]) + (A_[0] - C_[0]) * (Y - C_[1])) / den
                w3 = 1 - w1 - w2
                if min(w1, w2, w3) < -1e-6:
                    continue
                z = w1 * A_[2] + w2 * B_[2] + w3 * C_[2]
                if z <= Z + 0.01 and z > best[0]:
                    best = (z, f"displacement on face {fi}")

floor, what = best
print(f"BSP v{version}; floor under ({X:.1f}, {Y:.1f}) at z = {floor:.2f} ({what})")
gap = Z - floor
print(f"marker z {Z:.2f} -> {gap:.1f} units above the floor = {gap * 0.0254:.3f} m")
