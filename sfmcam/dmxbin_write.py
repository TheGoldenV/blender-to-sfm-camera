"""Writer for Valve binary DMX (encoding binary 5), the inverse of dmxbin.load.

load() returns (header, elements); each element keeps its attributes as
(name, type byte, value) in file order. write() rebuilds the file from that
structure, reusing the string table built from the element/attribute names
and scalar string values it contains.
"""
import struct

from dmxbin import SCALAR


def write(path, header, elements, strings=None):
    strings = list(strings or [])
    index = {}
    for i, x in enumerate(strings):
        index.setdefault(x, i)

    def sid(s):
        if s not in index:
            index[s] = len(strings)
            strings.append(s)
        return index[s]

    # String table order: element types and names, then attribute names and
    # scalar string values, in first-use order (matches what SFM writes).
    for el in elements:
        sid(el["_type"])
        sid(el["_name"])
    for el in elements:
        for an, t, v in el["_attrs"]:
            sid(an)
            if t == 5:
                sid(v)

    out = bytearray()
    out += header.encode() + b"\0"
    out += struct.pack("<i", len(strings))
    for s in strings:
        out += s.encode() + b"\0"
    out += struct.pack("<i", len(elements))
    for el in elements:
        out += struct.pack("<ii", sid(el["_type"]), sid(el["_name"]))
        out += bytes.fromhex(el["_guid"])

    def val(t, v, in_array):
        if t == 1:
            if v[0] == "stub":
                return struct.pack("<i", -2) + v[1].encode() + b"\0"
            return struct.pack("<i", v[1])
        if t in SCALAR:
            fmt, _ = SCALAR[t]
            return struct.pack(fmt, *(v if isinstance(v, tuple) else (v,)))
        if t == 4:
            return bytes([1 if v else 0])
        if t == 5:
            return (v.encode() + b"\0") if in_array else struct.pack("<i", sid(v))
        if t == 6:
            raw = bytes.fromhex(v[2]) if len(v) > 2 else b""
            return struct.pack("<i", len(raw)) + raw
        if t == 7:
            return struct.pack("<i", round(v[1] * 10000))
        if t == 8:
            return bytes(v[1])
        raise ValueError(t)

    for el in elements:
        out += struct.pack("<i", len(el["_attrs"]))
        for an, t, v in el["_attrs"]:
            out += struct.pack("<i", sid(an)) + bytes([t])
            if t >= 15:
                out += struct.pack("<i", len(v))
                for x in v:
                    out += val(t - 14, x, True)
            else:
                out += val(t, v, False)
    with open(path, "wb") as f:
        f.write(out)
