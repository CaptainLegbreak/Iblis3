"""Recover the 96 NpadButtonMap assignments in the Switch 2.6.2 InputGfxInit."""
import json
import re
import subprocess

TABLES = ((0x17713a0, "NPAD_JOY_FULL_MAP"), (0x1771aa0, "NPAD_JOY_LEFT_MAP"),
          (0x17721a0, "NPAD_JOY_RIGHT_MAP"))
MEMORY = re.compile(r"\[(\w+)(?:, #(-?(?:0x[0-9a-f]+|\d+)))?\]")


def generate_buttons(image, nss, objdump):
    listing = subprocess.check_output([objdump, "-d", "--start-address=0xa0810",
                                       "--stop-address=0xa2a0c", str(nss)], text=True)
    return buttons_from_listing(listing, image.read_vaddr, TABLES)


def generate_buttons_version(root, version):
    """button_maps.inc for a version without its .nss: the whole of InputGfxInit in
    data/<version>/main.elf, decoded by tools/a64.py with the names functions.csv gives
    the calls. The three maps are found from the rows themselves (3 x 32 rows of 56
    bytes, in FULL / LEFT / RIGHT order) and checked against the named LEFT map."""
    import csv
    import a64
    from validation.elf import Elf

    base = 0x7100000000
    image = Elf(root / "data" / version / "main.elf")
    symbols, start, size = {}, None, None
    with (root / "data" / version / "functions.csv").open(newline="") as fh:
        for row in csv.DictReader(fh):
            address = int(row["Address"], 16) - base
            symbols[address] = row["Name"]
            if row["Name"] == "_Z12InputGfxInitv":
                start, size = address, int(row["Size"])
    listing = a64.objdump_text(image.read_vaddr, start, start + size, symbols, raw=True)
    rows = _rows(listing, image.read_vaddr)
    # The code assigns MAP_GAME of FULL, LEFT, RIGHT (16 rows each), then MAP_UI of each.
    # 2.7.7's linker does not keep the three maps adjacent (RIGHT sits apart, and
    # data_symbols.csv's NPAD_JOY_LEFT_MAP address is not where the code writes), so each
    # map's base is the first row the code writes into it.
    order = list(rows)
    if len(order) != 96:
        raise ValueError(f"{version} InputGfxInit assigns {len(order)} controller map rows, expected 96")
    tables = tuple((order[16 * i], name) for i, (_, name) in enumerate(TABLES))
    for i, (start_row, name) in enumerate(tables):
        expected = [start_row + 56 * k for k in range(32)]
        if order[16 * i:16 * i + 16] + order[48 + 16 * i:64 + 16 * i] != expected:
            raise ValueError(f"{version} {name}: rows are not 32 consecutive 56-byte entries")
    return _render(rows, tables)


def buttons_from_listing(listing, read_vaddr, tables):
    return _render(_rows(listing, read_vaddr), tables)


def _rows(listing, read_vaddr):
    # Model SP as zero. Only the temporary aggregate and static map stores are read.
    registers = {"sp": 0, "zr": 0}
    memory = {}
    rows = {}
    pending = None

    def key(reg):
        return reg[1:] if reg.startswith(("w", "x")) else reg

    def read(reg):
        return registers[key(reg)]

    def write(reg, value):
        registers[key(reg)] = value & ((1 << (32 if reg.startswith("w") else 64)) - 1)

    def string(address):
        data = read_vaddr(address, 128)
        return json.dumps(data[:data.index(0)].decode("ascii"))

    for line in listing.splitlines():
        match = re.match(r"\s*[0-9a-f]+:\s+(?:[0-9a-f]{8}|(?:[0-9a-f]{2}\s+){4})\s*(\w+)\s*(.*)", line)
        if not match:
            continue
        op, operands = match.groups()
        args = re.split(r",\s*(?![^\[]*\])", operands.partition("//")[0].strip())
        dest = args[0]
        if op == "mov":
            write(dest, int(args[1][1:], 0) if args[1].startswith("#") else read(args[1]))
        elif op == "orr" and args[1] in ("wzr", "xzr"):
            write(dest, int(args[2][1:], 0))
        elif op == "movk":
            shift = int(args[2].split("#")[1], 0) if len(args) == 3 else 0
            write(dest, (read(dest) & ~(0xffff << shift)) | (int(args[1][1:], 0) << shift))
        elif op == "adrp":
            write(dest, int(args[1].split()[0], 16))
        elif op == "add":
            write(dest, read(args[1]) + int(args[2][1:], 0))
        elif op in ("str", "stur", "stp", "ldr", "ldp"):
            base, offset = MEMORY.fullmatch(args[-1]).groups()
            address = read(base) + int(offset or "0", 0)
            for reg in args[:-1]:
                if op.startswith("ld"):
                    write(reg, memory[address])
                else:
                    # Callee-saved entry registers may be unknown in the prologue.
                    memory[address] = registers.get(key(reg), 0)
                address += 4 if reg.startswith("w") else 8
        elif op == "bl" and ("C2EPKc" in operands or "C1EPKc" in operands):
            pending = (memory[8], memory[16], memory[24], memory[32], read("x1"))
        elif op == "bl" and "aSERKS" in operands:
            dest_addr = read("x0") - 32
            if pending is None or dest_addr in rows:
                raise ValueError("unexpected controller map assignment")
            mask, test, index, label, icon = pending
            if tuple(memory[dest_addr + n] for n in (0, 8, 16, 24)) != pending[:4]:
                raise ValueError("controller map stores disagree with constructor arguments")
            rows[dest_addr] = f'{{ {{ {mask:#x} }}, {{ {test:#x} }}, {index}, {string(label)}, {string(icon)} }}'
            pending = None
        elif op in ("sub", "ret") or (op == "bl" and ("D2Ev" in operands or "D1Ev" in operands)):
            continue
        else:
            raise ValueError(f"unsupported instruction in InputGfxInit: {op} {operands}")
    if pending:
        raise ValueError("unexpected extra controller map rows")
    return rows


def _render(rows, tables):
    rows = dict(rows)
    lines = []
    for mode_index, mode in enumerate(("MAP_GAME", "MAP_UI")):
        for table_index, (base, table) in enumerate(tables):
            if lines:
                lines.extend([""] * (2 if mode_index and table_index == 0 else 1))
            for index in range(16):
                row = rows.pop(base + 56 * (16 * mode_index + index))
                lines.append(f"    {table}[{mode}][{index}] = {row};")
    if rows:
        raise ValueError("unexpected extra controller map rows")
    return "\n".join(lines) + "\n"
