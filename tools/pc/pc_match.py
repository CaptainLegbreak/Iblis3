#!/usr/bin/env python3
"""Strict byte matching against the Diablo III PC 99920 executables.

Standard library only. Reads the original executable you supply; never writes its bytes
anywhere, and prints offsets and verdicts rather than original code.

Commands
  verify EXE                      check EXE against data/pc-99920/original_inputs.json
  func EXE RVA [RVA ...]          x64 only: function extent from .pdata, chained fragments merged
  compare EXE OBJ SYMBOL --rva R  compare one compiled function with the original
          [--map data/pc-99920/functions.csv] [--json OUT]

Verdicts (compare)
  EXACT              every byte equal and every relocation resolves to the mapped original target
  EXACT_UNMAPPED     every non-relocation byte equal, but some relocation targets are not in
                     the map yet; the tool prints the original target of each so you can add it
  MISMATCH           a non-relocation byte differs, a relocation resolves to the wrong place,
                     or the sizes differ
Only EXACT counts as matched. Review promotion follows docs/pc_99920.md.
"""
import argparse
import csv
import hashlib
import json
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_INPUTS = os.path.join(ROOT, 'data', 'pc-99920', 'original_inputs.json')
DEFAULT_MAP = os.path.join(ROOT, 'data', 'pc-99920', 'functions.csv')

IMAGE_FILE_MACHINE_I386 = 0x14C
IMAGE_FILE_MACHINE_AMD64 = 0x8664


# ---------------------------------------------------------------------------- PE image
class PEImage:
    def __init__(self, path):
        with open(path, 'rb') as f:
            self.raw = f.read()
        raw = self.raw
        if raw[:2] != b'MZ':
            raise SystemExit(f'{path}: not a PE file')
        pe = struct.unpack_from('<I', raw, 0x3C)[0]
        if raw[pe:pe + 4] != b'PE\0\0':
            raise SystemExit(f'{path}: bad PE signature')
        self.machine, nsect, _, _, _, optsize, _ = struct.unpack_from('<HHIIIHH', raw, pe + 4)
        opt = pe + 24
        magic = struct.unpack_from('<H', raw, opt)[0]
        self.is64 = magic == 0x20B
        self.image_base = struct.unpack_from('<Q' if self.is64 else '<I', raw, opt + (24 if self.is64 else 28))[0]
        ddir = opt + (112 if self.is64 else 96)
        self.exception_dir = struct.unpack_from('<II', raw, ddir + 3 * 8)
        self.sections = []
        sh = opt + optsize
        for i in range(nsect):
            name, vsize, va, rsize, rptr = struct.unpack_from('<8sIIII', raw, sh + i * 40)
            self.sections.append((name.rstrip(b'\0').decode('ascii', 'replace'), va, vsize, rptr, rsize))

    def read(self, rva, size):
        for _, va, vsize, rptr, rsize in self.sections:
            if va <= rva < va + max(vsize, rsize):
                off = rva - va
                if off + size > rsize:
                    raise ValueError(f'RVA {rva:#x}+{size:#x} runs past raw data of its section')
                return self.raw[rptr + off:rptr + off + size]
        raise ValueError(f'RVA {rva:#x} is not in any section')

    def functions(self):
        """x64: list of (begin, end, primary_begin) from .pdata, chained fragments resolved."""
        rva, size = self.exception_dir
        if not self.is64 or not size:
            return []
        data = self.read(rva, size)
        out = []
        for i in range(0, size - size % 12, 12):
            b, e, u = struct.unpack_from('<III', data, i)
            if not b:
                continue
            out.append((b, e, u))
        result = []
        by_begin = {b: (b, e, u) for b, e, u in out}
        for b, e, u in out:
            primary = b
            seen = set()
            cur = (b, e, u)
            while True:
                flags_ver = self.read(cur[2], 4)
                flags = flags_ver[0] >> 3
                count = flags_ver[2]
                if not flags & 0x4 or cur[0] in seen:  # UNW_FLAG_CHAININFO
                    break
                seen.add(cur[0])
                n = count + (count & 1)
                parent = struct.unpack('<III', self.read(cur[2] + 4 + 2 * n, 12))
                primary = parent[0]
                cur = by_begin.get(parent[0], parent)
            result.append((b, e, primary))
        return sorted(result)

    def function_extent(self, rva):
        """(begin, end, fragments) for the function containing rva. Fragments of one function
        are its primary .pdata entry plus chained entries; end is the end of the last
        fragment that is contiguous with the primary."""
        funcs = self.functions()
        containing = [f for f in funcs if f[0] <= rva < f[1]]
        if not containing:
            return None
        primary = containing[0][2]
        frags = sorted((b, e) for b, e, p in funcs if p == primary)
        begin, end = frags[0][0], frags[0][1]
        for b, e in frags[1:]:
            gap = self.read(end, b - end) if b > end else b''
            if b >= end and all(x in (0xCC, 0x90) for x in gap) and b - end < 16:
                end = e
            elif b == end:
                end = e
        return begin, end, frags


# ---------------------------------------------------------------------------- COFF object
REL_AMD64 = {0x1: ('ADDR64', 8, None), 0x2: ('ADDR32', 4, None), 0x3: ('ADDR32NB', 4, None),
             0x4: ('REL32', 4, 0), 0x5: ('REL32_1', 4, 1), 0x6: ('REL32_2', 4, 2),
             0x7: ('REL32_3', 4, 3), 0x8: ('REL32_4', 4, 4), 0x9: ('REL32_5', 4, 5)}
REL_I386 = {0x6: ('DIR32', 4, None), 0x7: ('DIR32NB', 4, None), 0x14: ('REL32', 4, 0)}


class CoffObject:
    def __init__(self, path):
        with open(path, 'rb') as f:
            raw = f.read()
        self.raw = raw
        if raw[:4] == b'\0\0\xff\xff':
            raise SystemExit(f'{path}: anonymous/bigobj object; compile without /GL and /bigobj')
        (self.machine, nsect, _, symptr, nsym, optsize, _) = struct.unpack_from('<HHIIIHH', raw, 0)
        strtab = symptr + nsym * 18
        self.sections = []
        for i in range(nsect):
            name, vsize, va, rsize, rptr, relptr, _, nrel, _, chars = struct.unpack_from(
                '<8sIIIIIIHHI', raw, 20 + optsize + i * 40)
            name = self._name(name, strtab)
            relocs = []
            for r in range(nrel):
                off, sym, typ = struct.unpack_from('<IIH', raw, relptr + r * 10)
                relocs.append((off, sym, typ))
            self.sections.append(dict(name=name, data=raw[rptr:rptr + rsize], relocs=relocs, chars=chars))
        self.symbols = {}
        self.symbol_index = {}
        i = 0
        while i < nsym:
            ent = symptr + i * 18
            name, value, secnum, typ, sclass, naux = struct.unpack_from('<8sIhHBB', raw, ent)
            sname = self._name(name, strtab)
            self.symbol_index[i] = (sname, value, secnum, sclass)
            if secnum > 0 and sclass in (2, 3) and (typ >> 4) == 2:  # function symbols
                self.symbols[sname] = (secnum, value)
            i += 1 + naux

    def _name(self, name8, strtab):
        if name8[:4] == b'\0\0\0\0':
            off = struct.unpack_from('<I', name8, 4)[0]
            end = self.raw.index(b'\0', strtab + off)
            return self.raw[strtab + off:end].decode('ascii', 'replace')
        if name8[:1] == b'/' and name8[1:].rstrip(b'\0').isdigit():
            off = int(name8[1:].rstrip(b'\0'))
            end = self.raw.index(b'\0', strtab + off)
            return self.raw[strtab + off:end].decode('ascii', 'replace')
        return name8.rstrip(b'\0').decode('ascii', 'replace')

    def function(self, symbol):
        if symbol not in self.symbols:
            names = sorted(self.symbols)
            raise SystemExit(f'{symbol!r} not defined in object; functions: {", ".join(names)}')
        secnum, value = self.symbols[symbol]
        sec = self.sections[secnum - 1]
        # With /Gy each function has its own COMDAT section; otherwise stop at the next symbol.
        starts = sorted(v for s, v in self.symbols.values() if s == secnum and v > value)
        end = starts[0] if starts else len(sec['data'])
        relocs = [(off - value, sym, typ) for off, sym, typ in sec['relocs'] if value <= off < end]
        return sec['data'][value:end], relocs


# ---------------------------------------------------------------------------- map
def load_map(path):
    m = {}
    if path and os.path.exists(path):
        with open(path, newline='') as f:
            for row in csv.DictReader(f):
                rva = row.get('RVA_x64') or ''
                if rva and row.get('Symbol_msvc'):
                    m[row['Symbol_msvc']] = int(rva, 16)
    return m


def strip_trailing_padding(code):
    n = len(code)
    while n and code[n - 1] in (0xCC, 0x90):
        n -= 1
    return code[:n]


# ---------------------------------------------------------------------------- commands
def cmd_verify(args):
    with open(args.inputs) as f:
        spec = json.load(f)
    h = hashlib.sha256(open(args.exe, 'rb').read()).hexdigest()
    for item in spec['inputs']:
        if item['sha256'] == h:
            print(f"OK {item['id']}: {item['filename']} sha256 {h}")
            return 0
    print(f'UNKNOWN: sha256 {h} matches no input in {args.inputs}')
    return 1


def cmd_func(args):
    pe = PEImage(args.exe)
    for s in args.rva:
        r = int(s, 16)
        ext = pe.function_extent(r)
        if not ext:
            print(f'{r:#010x}: not covered by .pdata (leaf function, or x86 image)')
            continue
        b, e, frags = ext
        extra = '' if len(frags) == 1 else '  fragments: ' + ', '.join(f'{x:#x}-{y:#x}' for x, y in frags)
        print(f'{r:#010x}: function {b:#010x}-{e:#010x} ({e - b} bytes){extra}')
    return 0


def cmd_compare(args):
    pe = PEImage(args.exe)
    obj = CoffObject(args.obj)
    if obj.machine != pe.machine:
        raise SystemExit('object and executable architectures differ')
    rel_table = REL_AMD64 if obj.machine == IMAGE_FILE_MACHINE_AMD64 else REL_I386
    cand, relocs = obj.function(args.symbol)
    cand = strip_trailing_padding(cand)
    rva = int(args.rva, 16)
    if args.size:
        orig_size = int(args.size, 0)
    else:
        ext = pe.function_extent(rva)
        if not ext or ext[0] != rva:
            raise SystemExit(f'{rva:#x} is not a function start in .pdata; pass --size for leaf/x86 functions')
        orig_size = len(strip_trailing_padding(pe.read(ext[0], ext[1] - ext[0])))
    orig = pe.read(rva, orig_size)
    mapping = load_map(args.map)
    report = dict(symbol=args.symbol, rva=f'{rva:#x}', candidate_size=len(cand), original_size=orig_size,
                  relocations=[], first_difference=None)
    verdict = 'EXACT'
    if len(cand) != orig_size:
        verdict = 'MISMATCH'
        report['size_mismatch'] = True
    masked = set()
    for off, symi, typ in relocs:
        kind, width, extra = rel_table.get(typ, (f'type{typ:#x}', 4, None))
        masked.update(range(off, off + width))
        target_name = obj.symbol_index.get(symi, ('?',))[0]
        entry = dict(offset=off, kind=kind, target=target_name)
        if off + width <= orig_size and extra is not None:
            disp = struct.unpack_from('<i', orig, off)[0]
            addend = struct.unpack_from('<i', cand, off)[0]
            resolved = rva + off + 4 + extra + disp - addend
            entry['original_target'] = f'{resolved:#x}'
            want = mapping.get(target_name)
            if want is None:
                entry['status'] = 'unmapped'
                if verdict == 'EXACT':
                    verdict = 'EXACT_UNMAPPED'
            elif want == resolved:
                entry['status'] = 'ok'
            else:
                entry['status'] = f'wrong (map says {want:#x})'
                verdict = 'MISMATCH'
        elif off + width > orig_size:
            entry['status'] = 'outside original'
            verdict = 'MISMATCH'
        else:
            entry['status'] = 'absolute (not checked)'
            if verdict == 'EXACT':
                verdict = 'EXACT_UNMAPPED'
        report['relocations'].append(entry)
    for i in range(min(len(cand), orig_size)):
        if i not in masked and cand[i] != orig[i]:
            report['first_difference'] = i
            verdict = 'MISMATCH'
            break
    report['verdict'] = verdict
    print(f'{verdict}: {args.symbol} vs {rva:#x}  candidate {len(cand)} bytes, original {orig_size} bytes')
    if report['first_difference'] is not None:
        print(f'  first differing byte at +{report["first_difference"]:#x}')
    for r in report['relocations']:
        print(f"  +{r['offset']:#06x} {r['kind']:<8} {r['target']}  -> {r.get('original_target', '-')} [{r['status']}]")
    if args.json:
        with open(args.json, 'w') as f:
            json.dump(report, f, indent=2)
    return 0 if verdict == 'EXACT' else 1


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    v = sub.add_parser('verify')
    v.add_argument('exe')
    v.add_argument('--inputs', default=DEFAULT_INPUTS)
    fu = sub.add_parser('func')
    fu.add_argument('exe')
    fu.add_argument('rva', nargs='+')
    c = sub.add_parser('compare')
    c.add_argument('exe')
    c.add_argument('obj')
    c.add_argument('symbol')
    c.add_argument('--rva', required=True)
    c.add_argument('--size', help='original size, required where .pdata has no entry (leaf or x86)')
    c.add_argument('--map', default=DEFAULT_MAP)
    c.add_argument('--json')
    a = p.parse_args(argv)
    return {'verify': cmd_verify, 'func': cmd_func, 'compare': cmd_compare}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
