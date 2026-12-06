"""Minimal reader for Valve binary DMX (encoding binary 5), written from the format description.

Usage: python3 -I dmxbin.py <file.dmx>   -> prints the element tree
"""
import struct
import sys

SCALAR = {
    2: ("<i", 4), 3: ("<f", 4), 9: ("<2f", 8), 10: ("<3f", 12), 11: ("<4f", 16),
    12: ("<3f", 12), 13: ("<4f", 16), 14: ("<16f", 64),
}


class Reader:
    def __init__(self, data):
        self.d = data
        self.p = 0

    def take(self, n):
        b = self.d[self.p:self.p + n]
        self.p += n
        return b

    def i32(self):
        return struct.unpack("<i", self.take(4))[0]

    def cstr(self):
        e = self.d.index(b"\0", self.p)
        s = self.d[self.p:e].decode("utf-8", "replace")
        self.p = e + 1
        return s


def load(path):
    with open(path, "rb") as f:
        data = f.read()
    r = Reader(data)
    header = r.cstr()  # ends with "\n"
    nstr = r.i32()
    strings = [r.cstr() for _ in range(nstr)]
    nel = r.i32()
    elements = []
    for _ in range(nel):
        t = strings[r.i32()]
        name = strings[r.i32()]
        guid = r.take(16).hex()
        elements.append({"_type": t, "_name": name, "_guid": guid, "_attrs": []})

    def value(t, in_array):
        if t == 1:
            idx = r.i32()
            if idx == -2:
                return ("stub", r.cstr())
            return ("el", idx)
        if t in SCALAR:
            fmt, n = SCALAR[t]
            v = struct.unpack(fmt, r.take(n))
            return v[0] if len(v) == 1 else v
        if t == 4:
            return bool(r.take(1)[0])
        if t == 5:
            return r.cstr() if in_array else strings[r.i32()]
        if t == 6:
            raw = r.take(r.i32()).hex()
            return ("bin", raw[:40], raw)
        if t == 7:
            return ("time", r.i32() / 10000.0)
        if t == 8:
            return ("rgba", tuple(r.take(4)))
        raise ValueError(f"unknown type {t} at {r.p}")

    for el in elements:
        for _ in range(r.i32()):
            an = strings[r.i32()]
            t = r.take(1)[0]
            if t >= 15:
                bt = t - 14
                v = [value(bt, True) for _ in range(r.i32())]
            else:
                v = value(t, False)
            el["_attrs"].append((an, t, v))
    return header, elements, strings


def dump(header, elements, out=sys.stdout):
    print(header.strip(), file=out)
    seen = set()

    def show(i, ind, label):
        el = elements[i]
        pad = "  " * ind
        if i in seen:
            print(f'{pad}{label} -> <ref #{i} {el["_type"]} "{el["_name"]}">', file=out)
            return
        seen.add(i)
        print(f'{pad}{label}: #{i} {el["_type"]} "{el["_name"]}"', file=out)
        for an, t, v in el["_attrs"]:
            if t == 1 and isinstance(v, tuple) and v[0] == "el":
                if v[1] >= 0:
                    show(v[1], ind + 1, an)
                else:
                    print(f"{pad}  {an} = null", file=out)
            elif t == 15:
                print(f"{pad}  {an}: [{len(v)}]", file=out)
                for k, x in enumerate(v):
                    if x[0] == "el" and x[1] >= 0:
                        show(x[1], ind + 2, f"[{k}]")
            else:
                s = repr(v)
                print(f"{pad}  {an} = {s[:200]}", file=out)

    show(0, 0, "root")


if __name__ == "__main__":
    h, els, _ = load(sys.argv[1])
    dump(h, els)
