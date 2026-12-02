#!/usr/bin/env python3
"""Convert a Switch NSO (exefs/main) into the ELF the 2.7.7 tools read as data/<version>/main.elf.

A pure-Python stand-in for nx2elf, for machines without it. The output has the same
virtual addresses (module base 0), the three PT_LOAD segments plus PT_DYNAMIC and
PT_GNU_EH_FRAME, and the sections the tools look up by name: .text, .rodata, .data,
.bss, .dynamic, .dynsym, .dynstr, .rela.dyn, .rela.plt, .eh_frame_hdr. It is not
byte-identical to nx2elf's output, so its SHA-256 differs from the one the README pins.

  python3 tools/nso2elf.py /path/to/2.7.7/exefs/main data/2.7.7/main.elf
"""
import argparse
import hashlib
import struct
import sys
from pathlib import Path


def lz4_block(src, size):
    dst = bytearray()
    i = 0
    while i < len(src):
        token = src[i]
        i += 1
        length = token >> 4
        if length == 15:
            while True:
                b = src[i]
                i += 1
                length += b
                if b != 255:
                    break
        dst += src[i:i + length]
        i += length
        if i >= len(src):
            break
        offset = src[i] | src[i + 1] << 8
        i += 2
        match = token & 15
        if match == 15:
            while True:
                b = src[i]
                i += 1
                match += b
                if b != 255:
                    break
        match += 4
        start = len(dst) - offset
        if offset >= match:
            dst += dst[start:start + match]
        else:
            for k in range(match):
                dst.append(dst[start + k])
    if len(dst) != size:
        raise ValueError(f"LZ4 block decoded to {len(dst)} bytes, expected {size}")
    return bytes(dst)


def read_nso(data):
    if data[:4] != b"NSO0":
        raise ValueError("not an NSO0 file")
    flags, = struct.unpack_from("<I", data, 0xC)
    segments = []
    for n in range(3):
        file_off, mem_off, size = struct.unpack_from("<III", data, 0x10 + n * 0x10)
        csize, = struct.unpack_from("<I", data, 0x60 + n * 4)
        raw = data[file_off:file_off + csize]
        body = lz4_block(raw, size) if flags & (1 << n) else raw[:size]
        if flags & (1 << (n + 3)) and hashlib.sha256(body).digest() != data[0xA0 + n * 0x20:0xC0 + n * 0x20]:
            raise ValueError(f"segment {n} hash mismatch")
        segments.append((mem_off, body))
    bss_size, = struct.unpack_from("<I", data, 0x3C)
    return segments, bss_size


def convert(nso_bytes):
    ((text_va, text), (ro_va, ro), (data_va, rw)), bss_size = read_nso(nso_bytes)
    image = bytearray(data_va + len(rw))
    for va, body in ((text_va, text), (ro_va, ro), (data_va, rw)):
        image[va:va + len(body)] = body

    mod0, = struct.unpack_from("<I", image, 4)
    if image[mod0:mod0 + 4] != b"MOD0":
        raise ValueError("no MOD0 header")
    dyn_off, bss_start, bss_end, eh_start, eh_end, _ = struct.unpack_from("<iiiiii", image, mod0 + 4)
    dynamic, bss_start, bss_end = mod0 + dyn_off, mod0 + bss_start, mod0 + bss_end
    eh_start, eh_end = mod0 + eh_start, mod0 + eh_end

    tags, dyn_size, i = {}, 0, dynamic
    while True:
        tag, value = struct.unpack_from("<qQ", image, i)
        i += 16
        tags.setdefault(tag, value)
        if tag == 0:
            break
    dyn_size = i - dynamic

    # .dynsym size: DT_HASH nchain when present, else up to .dynstr (they are adjacent).
    symtab, strtab, strsz = tags[6], tags[5], tags[10]
    if 4 in tags:
        nsyms = struct.unpack_from("<I", image, tags[4] + 4)[0]
        symsz = nsyms * 24
    else:
        symsz = strtab - symtab if strtab > symtab else 0

    # ELF layout: headers, then each segment at file offset == vaddr + 0x1000 (keeps congruence).
    BASE = 0x1000
    sections = []          # (name, type, flags, addr, size, link, info, align, entsize)

    def sec(name, typ, flags, addr, size, link=0, info=0, align=8, entsize=0):
        sections.append([name, typ, flags, addr, size, link, info, align, entsize])

    A, W, X = 2, 1, 4
    sec(".text", 1, A | X, text_va, len(text), align=0x100)
    sec(".rodata", 1, A, ro_va, len(ro), align=0x100)
    sec(".data", 1, A | W, data_va, len(rw), align=0x100)
    sec(".bss", 8, A | W, bss_start, bss_end - bss_start, align=0x100)
    sec(".dynsym", 11, A, symtab, symsz, link=6, info=1, entsize=24)       # link -> .dynstr index below
    sec(".dynstr", 3, A, strtab, strsz, align=1)
    sec(".dynamic", 6, A | W, dynamic, dyn_size, link=6, entsize=16)
    if 7 in tags:
        sec(".rela.dyn", 4, A, tags[7], tags[8], link=5, entsize=24)
    if 23 in tags:
        sec(".rela.plt", 4, A, tags[23], tags[2], link=5, entsize=24)
    sec(".eh_frame_hdr", 1, A, eh_start, eh_end - eh_start, align=4)
    names = [s[0] for s in sections]
    dynstr_index = names.index(".dynstr") + 1        # +1 for the null section
    dynsym_index = names.index(".dynsym") + 1
    for s in sections:
        if s[0] in (".dynsym", ".dynamic"):
            s[5] = dynstr_index
        elif s[1] == 4:
            s[5] = dynsym_index

    # The symbols' section indices are the original link's, which this file's sections do not
    # follow; LLVM's tools refuse an index past the last section. Each defined symbol is given
    # the section holding its address (the four sections above, numbered from 1), as nx2elf
    # does; undefined and special (SHN_ABS and the like) symbols keep theirs.
    ranges = [(1, text_va, text_va + len(text)), (2, ro_va, ro_va + len(ro)),
              (3, data_va, data_va + len(rw)), (4, bss_start, bss_end)]
    for at in range(symtab + 24, symtab + symsz, 24):
        shndx, value = struct.unpack_from("<HQ", image, at + 6)
        if shndx == 0 or shndx >= 0xFF00:
            continue
        found = next((n for n, lo, hi in ranges if lo <= value < hi), 0xFFF1)
        struct.pack_into("<H", image, at + 6, found)

    shstr = bytearray(b"\0")
    name_off = {}
    for n in names + [".shstrtab"]:
        name_off[n] = len(shstr)
        shstr += n.encode() + b"\0"

    phdrs = [
        (1, 5, text_va, len(text), len(text)),
        (1, 4, ro_va, len(ro), len(ro)),
        (1, 6, data_va, len(rw), bss_end - data_va if bss_end > data_va else len(rw) + bss_size),
        (2, 6, dynamic, dyn_size, dyn_size),
        (0x6474E550, 4, eh_start, eh_end - eh_start, eh_end - eh_start),
    ]
    phoff = 0x40
    body_off = BASE
    shstr_off = body_off + len(image)
    shoff = (shstr_off + len(shstr) + 7) & ~7
    shnum = len(sections) + 2

    out = bytearray()
    out += b"\x7fELF" + bytes([2, 1, 1, 0]) + bytes(8)
    out += struct.pack("<HHIQQQIHHHHHH", 3, 183, 1, 0, phoff, shoff, 0, 64, 56, len(phdrs), 64, shnum, shnum - 1)
    for typ, flags, va, filesz, memsz in phdrs:
        align = 0x1000 if typ == 1 else 8
        out += struct.pack("<IIQQQQQQ", typ, flags, body_off + va, va, va, filesz, memsz, align)
    out += bytes(body_off - len(out))
    out += image
    out += shstr
    out += bytes(shoff - len(out))
    out += bytes(64)
    for name, typ, flags, addr, size, link, info, align, entsize in sections:
        off = body_off + addr if typ != 8 else body_off + min(addr, len(image))
        out += struct.pack("<IIQQQQIIQQ", name_off[name], typ, flags, addr, off, size, link, info, align, entsize)
    out += struct.pack("<IIQQQQIIQQ", name_off[".shstrtab"], 3, 0, 0, shstr_off, len(shstr), 0, 0, 1, 0)
    return bytes(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("nso", type=Path)
    ap.add_argument("elf", type=Path)
    a = ap.parse_args()
    elf = convert(a.nso.read_bytes())
    a.elf.parent.mkdir(parents=True, exist_ok=True)
    a.elf.write_bytes(elf)
    print(f"{a.elf}: {len(elf)} bytes, sha256 {hashlib.sha256(elf).hexdigest()}")


if __name__ == "__main__":
    sys.exit(main())
