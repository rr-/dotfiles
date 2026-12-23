# Extracts the PlayStation executable (the PS-X EXE in the root directory)
# from a raw MODE2/2352 disc image.
#
# usage: python3 isoex.py <disc.bin> <out.exe>

import struct
import sys


def extract(binpath, out):
    f = open(binpath, "rb")

    def sec(n):
        f.seek(n * 2352 + 24)
        return f.read(2048)

    pvd = sec(16)
    assert pvd[1:6] == b"CD001", "not an ISO 9660 MODE2/2352 image"
    root = pvd[156:190]
    lba = struct.unpack("<I", root[2:6])[0]
    size = struct.unpack("<I", root[10:14])[0]
    d = b"".join(sec(lba + k) for k in range((size + 2047) // 2048))
    i = 0
    while i < len(d):
        if d[i] == 0:
            i = (i // 2048 + 1) * 2048
            continue
        rec_len = d[i]
        extent = struct.unpack("<I", d[i + 2 : i + 6])[0]
        sz = struct.unpack("<I", d[i + 10 : i + 14])[0]
        nl = d[i + 32]
        name = d[i + 33 : i + 33 + nl].decode("latin1")
        if name.startswith(("SLUS", "SLES", "SLPS", "PSX")) or name.endswith(
            ".EXE;1"
        ):
            data = b"".join(
                sec(extent + k) for k in range((sz + 2047) // 2048)
            )[:sz]
            if data[:8] == b"PS-X EXE":
                open(out, "wb").write(data)
                print(name, len(data))
                return
        i += rec_len
    sys.exit("no PS-X EXE in " + binpath)


extract(sys.argv[1], sys.argv[2])
