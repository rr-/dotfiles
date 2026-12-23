import struct

import capstone

md = capstone.Cs(
    capstone.CS_ARCH_MIPS,
    capstone.CS_MODE_MIPS32 + capstone.CS_MODE_LITTLE_ENDIAN,
)
# Steps over the GTE (cop2) instructions, which capstone cannot decode.
md.skipdata = True

# opcodes of the instructions that add an immediate to a lui'd register:
# addiu, lw, lbu, lb, lhu, lh, ori
LOW_HALF_OPS = (0x09, 0x23, 0x24, 0x20, 0x25, 0x21, 0x0D)
ORI = 0x0D
LUI = 0x0F


class Exe:
    def __init__(s, name):
        with open(name, "rb") as f:
            s.d = f.read()
        s.t = struct.unpack("<I", s.d[0x18:0x1C])[0]

    def off(s, va):
        return va - s.t + 0x800

    def va(s, off):
        return off - 0x800 + s.t

    def dis(s, va, n):
        o = s.off(va)
        for i in md.disasm(s.d[o : o + 4 * n], va):
            print("%08x  %s %s" % (i.address, i.mnemonic, i.op_str))

    def refs(s, lo, hi):
        """Addresses in [lo, hi) built by a lui and a following low half,
        as (where, address) pairs."""
        n = (len(s.d) - 0x800) // 4
        words = struct.unpack("<%dI" % n, s.d[0x800 : 0x800 + 4 * n])
        lui = {}
        out = []
        for k, x in enumerate(words):
            op = x >> 26
            rt = (x >> 16) & 31
            imm = x & 0xFFFF
            if op == LUI:
                lui[rt] = (imm, k)
            elif op in LOW_HALF_OPS:
                rs = (x >> 21) & 31
                if rs in lui and k - lui[rs][1] < 16:
                    low = (
                        imm
                        if op == ORI
                        else (imm - 0x10000 if imm & 0x8000 else imm)
                    )
                    v = ((lui[rs][0] << 16) + low) & 0xFFFFFFFF
                    if lo <= v < hi:
                        out.append((s.t + 4 * k, v))
        return out
