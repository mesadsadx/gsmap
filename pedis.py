#!/usr/bin/env python3
"""dis.py - offline PE RVA reader + disassembler for GenshinImpact.exe.

Maps an il2cpp RVA (as printed by Il2CppDumper) to file offset using the PE
section table, then disassembles the slice with objdump. No running process.

  python3 dis.py rva 0x8D981C0 [len]
  python3 dis.py bytes 0x8D981C0 [len]
Validation: 0x8D981C0 must print 48 8b 81 00 01 00 00 c3 (BaseEntity transform getter).
"""
import struct
import subprocess
import sys
import tempfile
import os

EXE = ("/home/metal/.local/share/twintaillauncher/games/hk4e_global/"
       "01a1f471-98f9-75e1-bf8b-979a2337a66b/GenshinImpact.exe")


class PE:
    def __init__(self, path):
        self.f = open(path, "rb")
        self.data = self.f
        if self.f.read(2) != b"MZ":
            raise RuntimeError("not MZ")
        self.f.seek(0x3C)
        e_lfanew = struct.unpack("<I", self.f.read(4))[0]
        self.f.seek(e_lfanew)
        if self.f.read(4) != b"PE\0\0":
            raise RuntimeError("not PE")
        self.machine, nsec = struct.unpack("<HH", self.f.read(4))
        self.f.read(12)
        self.size_opt = struct.unpack("<H", self.f.read(2))[0]
        self.f.read(2)
        opt_off = self.f.tell()
        self.f.seek(opt_off)
        magic = struct.unpack("<H", self.f.read(2))[0]
        if magic == 0x20b:
            self.f.seek(opt_off + 24)
            self.image_base = struct.unpack("<Q", self.f.read(8))[0]
        elif magic == 0x10b:
            self.f.seek(opt_off + 28)
            self.image_base = struct.unpack("<I", self.f.read(4))[0]
        else:
            raise RuntimeError("bad optional magic")
        sec_off = opt_off + self.size_opt
        self.sections = []
        self.f.seek(sec_off)
        for _ in range(nsec):
            name = self.f.read(8).rstrip(b"\0").decode(errors="replace")
            vsize, va, rawsize, rawptr = struct.unpack("<IIII", self.f.read(16))
            self.f.read(16)
            self.sections.append((name, va, vsize, rawptr, rawsize))
        self.full = open(path, "rb").read()

    def rva2off(self, rva):
        for name, va, vsize, rawptr, rawsize in self.sections:
            if va <= rva < va + max(vsize, rawsize):
                return rawptr + (rva - va)
        return None

    def read(self, rva, n):
        off = self.rva2off(rva)
        if off is None:
            raise RuntimeError(f"rva {rva:#x} not in any section")
        return self.full[off:off + n]


def run(pe, rva, n):
    b = pe.read(rva, n)
    print(f"RVA {rva:#x} -> file off {pe.rva2off(rva):#x}, {len(b)} bytes")
    print(" ".join(f"{x:02x}" for x in b[:64]) + (" ..." if len(b) > 64 else ""))
    with tempfile.NamedTemporaryFile("wb", suffix=".bin", delete=False) as t:
        t.write(b)
        tmp = t.name
    try:
        out = subprocess.run(
            ["objdump", "-D", "-b", "binary", "-m", "i386:x86-64",
             f"--adjust-vma={rva}", tmp], capture_output=True, text=True)
        lines = out.stdout.splitlines()
        for ln in lines:
            if ":" in ln and not ln.startswith("Disassembly"):
                print(ln.split("\t", 1)[-1] if "\t" in ln else ln)
    finally:
        os.unlink(tmp)


if __name__ == "__main__":
    pe = PE(EXE)
    mode = sys.argv[1]
    rva = int(sys.argv[2], 16)
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 64
    if mode == "bytes":
        b = pe.read(rva, n)
        print(" ".join(f"{x:02x}" for x in b))
    else:
        run(pe, rva, n)
