"""Minimal AArch64 disassembler for the game-data tools when llvm-objdump is not installed.

It renders the instructions the tools model (mov/movk/orr, adrp/add/sub, ldr/str/ldp/stp/ldur/stur,
b/bl, ret) in llvm-objdump's syntax. Every other instruction is printed with its mnemonic class
and, when it writes a general register, that register first, so a caller that forgets
registers on unknown instructions stays conservative. It is not a general disassembler.

  objdump_text(elf_bytes_reader, start, stop, symbols)  -> text like `llvm-objdump -d --no-show-raw-insn`
"""
import struct


def _sext(value, bits):
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


def _reg(n, wide, sp=False):
    if n == 31:
        return ("sp" if wide else "wsp") if sp else ("xzr" if wide else "wzr")
    return f"{'x' if wide else 'w'}{n}"


def _bitmask(n, imms, immr, width):
    """DecodeBitMasks for logical immediates."""
    combined = (n << 6) | (~imms & 0x3F)
    length = combined.bit_length() - 1
    if length < 1:
        return None
    size = 1 << length
    levels = size - 1
    s, r = imms & levels, immr & levels
    if s == levels:
        return None
    pattern = (1 << (s + 1)) - 1
    pattern = ((pattern >> r) | (pattern << (size - r))) & ((1 << size) - 1)
    out = 0
    for i in range(0, width, size):
        out |= pattern << i
    return out


def _hex(v):
    return f"#{v:#x}" if v >= 0 else f"#-{-v:#x}"


def decode(w, pc, symbols=None):
    """(mnemonic, operand text) for one instruction word at pc."""
    sf = bool(w >> 31)
    rd, rn = w & 31, (w >> 5) & 31

    # --- branches ---
    if w & 0x7C000000 == 0x14000000:
        target = pc + 4 * _sext(w & 0x3FFFFFF, 26)
        name = (symbols or {}).get(target)
        return ("bl" if w >> 31 else "b"), f"{target:#x}" + (f" <{name}>" if name else "")
    if w == 0xD65F03C0:
        return "ret", ""
    if w & 0xFF000010 == 0x54000000:
        target = pc + 4 * _sext((w >> 5) & 0x7FFFF, 19)
        conds = ["eq", "ne", "hs", "lo", "mi", "pl", "vs", "vc", "hi", "ls", "ge", "lt", "gt", "le", "al", "nv"]
        return f"b.{conds[w & 15]}", f"{target:#x}"
    if w & 0x7E000000 == 0x34000000:
        return ("cbnz" if w & 0x01000000 else "cbz"), _reg(rd, sf)
    if w & 0x7E000000 == 0x36000000:
        return ("tbnz" if w & 0x01000000 else "tbz"), _reg(rd, sf)
    if w & 0xFE000000 == 0xD6000000:
        return "br.reg", _reg(rn, True)          # br/blr/ret xN: writes no GPR we model

    # --- data processing, immediate ---
    if w & 0x1F000000 == 0x10000000:            # ADR / ADRP
        imm = ((w >> 29) & 3) | (((w >> 5) & 0x7FFFF) << 2)
        if w >> 31:
            return "adrp", f"{_reg(rd, True)}, {(pc & ~0xFFF) + (_sext(imm, 21) << 12):#x}"
        return "adr", f"{_reg(rd, True)}, {pc + _sext(imm, 21):#x}"
    if w & 0x1F000000 == 0x11000000:            # ADD/SUB immediate
        op, setflags = (w >> 30) & 1, (w >> 29) & 1
        imm = ((w >> 10) & 0xFFF) << (12 if w & (1 << 22) else 0)
        if setflags and rd == 31:
            return ("cmn" if op == 0 else "cmp"), f"{_reg(rn, sf, True)}, #{imm:#x}"
        dst, src = _reg(rd, sf, not setflags), _reg(rn, sf, True)
        if not op and not setflags and imm == 0 and (rd == 31 or rn == 31):
            return "mov", f"{dst}, {src}"
        return ("sub" if op else "add") + ("s" if setflags else ""), f"{dst}, {src}, #{imm:#x}"
    if w & 0x1F800000 == 0x12000000:            # logical immediate
        opc = (w >> 29) & 3
        imm = _bitmask((w >> 22) & 1, (w >> 10) & 0x3F, (w >> 16) & 0x3F, 64 if sf else 32)
        name = ["and", "orr", "eor", "ands"][opc]
        if opc == 3 and rd == 31:
            return "tst", f"{_reg(rn, sf)}, #{imm:#x}"
        return name, f"{_reg(rd, sf, opc != 3)}, {_reg(rn, sf)}, #{imm if imm is not None else 0:#x}"
    if w & 0x1F800000 == 0x12800000:            # MOVN / MOVZ / MOVK
        opc, hw, imm16 = (w >> 29) & 3, (w >> 21) & 3, (w >> 5) & 0xFFFF
        if opc == 3:
            return "movk", f"{_reg(rd, sf)}, #{imm16:#x}" + (f", lsl #{16 * hw}" if hw else "")
        value = imm16 << (16 * hw)
        if opc == 0:
            value = ~value & ((1 << (64 if sf else 32)) - 1)
            value = _sext(value, 64 if sf else 32)
        return "mov", f"{_reg(rd, sf)}, {_hex(value) if value < 0 else f'#{value:#x}'}"

    # --- loads and stores ---
    if w & 0x0A000000 == 0x08000000:
        return _loadstore(w)

    # --- data processing, register ---
    if w & 0x1F000000 == 0x0A000000:            # logical shifted register
        opc, nbit, rm, shift = (w >> 29) & 3, (w >> 21) & 1, (w >> 16) & 31, (w >> 10) & 0x3F
        if opc == 1 and not nbit and rn == 31 and shift == 0 and not (w >> 22) & 3:
            return "mov", f"{_reg(rd, sf)}, {_reg(rm, sf)}"
        if opc == 3 and rd == 31:
            return "tst", f"{_reg(rn, sf)}, {_reg(rm, sf)}"
        return "logic.reg", _reg(rd, sf)
    if w & 0x1F000000 == 0x0B000000:            # add/sub (shifted/extended) register
        if (w >> 29) & 1 and rd == 31:
            return "cmp", f"{_reg(rn, sf)}"
        return "arith.reg", _reg(rd, sf)
    if w & 0x0E000000 == 0x0A000000 or w & 0x0F000000 == 0x1B000000 or w & 0x1FE00000 == 0x1A000000 \
            or w & 0x1FE00000 == 0x1A800000 or w & 0x1FE00000 == 0x1AC00000:
        return "dp.reg", _reg(rd, sf)
    if w & 0x1F800000 == 0x13000000:            # bitfield
        return "bitfield", _reg(rd, sf)
    if w & 0x1F800000 == 0x13800000:            # extract
        return "extr", _reg(rd, sf)
    if w & 0x1FE00000 == 0x1A400000:            # conditional compare
        return "ccmp", ""
    if w & 0x0E000000 == 0x0E000000 or w & 0x1F000000 == 0x1E000000:
        # SIMD & FP: a few move to a GPR (fmov/umov/fcvtzs ...). Report the GPR as written.
        return "simd", _reg(rd, sf)
    if w & 0xFFC00000 == 0xD5000000:
        return "system", ""
    return "unknown", _reg(rd, sf)


def _loadstore(w):
    rt, rn = w & 31, (w >> 5) & 31
    size, v = w >> 30, (w >> 26) & 1
    base = _reg(rn, True, True)
    if w & 0x3A000000 == 0x28000000:            # load/store pair
        opc, mode, load = w >> 30, (w >> 23) & 3, (w >> 22) & 1
        rt2 = (w >> 10) & 31
        scale = (2 + opc) if v else (3 if opc & 2 else 2)
        wide = bool(opc & 2) if not v else None
        imm = _sext((w >> 15) & 0x7F, 7) << scale
        regs = (f"q{rt}, q{rt2}" if v and opc == 2 else f"d{rt}, d{rt2}" if v and opc == 1 else
                f"s{rt}, s{rt2}" if v else f"{_reg(rt, wide)}, {_reg(rt2, wide)}")
        name = ("ldp" if load else "stp") + ("sw" if not v and opc == 1 else "")
        if mode == 1:
            return name, f"{regs}, [{base}], {_hex(imm)}"
        if mode == 3:
            return name, f"{regs}, [{base}, {_hex(imm)}]!"
        return name, f"{regs}, [{base}" + (f", {_hex(imm)}" if imm else "") + "]"
    if w & 0x3B000000 == 0x39000000:            # unsigned immediate
        opc = (w >> 22) & 3
        imm = ((w >> 10) & 0xFFF) << (4 if v and opc & 2 else size)
        name, reg = _ls_name(size, v, opc, rt)
        return name, (reg, f"[{base}" + (f", #{imm:#x}" if imm else "") + "]")
    if w & 0x3B200000 == 0x38000000:            # unscaled / pre / post index
        opc, mode = (w >> 22) & 3, (w >> 10) & 3
        imm = _sext((w >> 12) & 0x1FF, 9)
        name, reg = _ls_name(size, v, opc, rt, unscaled=mode == 0)
        if mode == 1:
            return name, (reg, f"[{base}], {_hex(imm)}")
        if mode == 3:
            return name, (reg, f"[{base}, {_hex(imm)}]!")
        return name, (reg, f"[{base}" + (f", {_hex(imm)}" if imm else "") + "]")
    if w & 0x3B200C00 == 0x38200800:            # register offset
        opc = (w >> 22) & 3
        name, reg = _ls_name(size, v, opc, rt)
        return name, (reg, f"[{base}, regoff]")
    if w & 0x3B000000 == 0x18000000:            # literal
        return "ldr", (_reg(rt, bool(w >> 30)) if not v else f"d{rt}", "literal")
    return "ls.other", (_reg(rt, True), "")


def _ls_name(size, v, opc, rt, unscaled=False):
    prefix = "ldur" if unscaled else "ldr"
    sprefix = "stur" if unscaled else "str"
    if v:
        kind = "bhsdq"[size if not opc & 2 else 4]
        return (prefix if opc & 1 else sprefix), f"{kind}{rt}"
    if opc == 0:
        return sprefix + ["b", "h", "", ""][size], _reg(rt, size == 3)
    if opc == 1:
        return prefix + ["b", "h", "", ""][size], _reg(rt, size == 3)
    if size == 3:
        return "prfm", ""
    return prefix + ["sb", "sh", "sw", ""][size], _reg(rt, opc == 2)


def objdump_text(read, start, stop, symbols=None, raw=False):
    """Text in the shape of `llvm-objdump -d --no-show-raw-insn` for [start, stop)
    (with raw, of `llvm-objdump -d`: the instruction bytes after the address).

    read(vaddr, size) returns bytes; symbols maps address -> name for branch targets."""
    code = read(start, stop - start)
    lines = []
    for i in range(0, len(code) - 3, 4):
        pc = start + i
        w, = struct.unpack_from("<I", code, i)
        op, rest = decode(w, pc, symbols)
        if isinstance(rest, tuple):
            rest = ", ".join(x for x in rest if x)
        raw_bytes = " ".join(f"{b:02x}" for b in code[i:i + 4]) + " " if raw else ""
        lines.append(f"{pc:8x}: {raw_bytes}\t{op}\t{rest}".rstrip())
    return "\n".join(lines) + "\n"
