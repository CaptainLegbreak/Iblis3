# SPDX-License-Identifier: MIT
"""Synthetic PS4 messages, balance assets, and native gameplay-table smoke tests."""
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

import desktop_game_tables as tables

ROOT = Path(__file__).resolve().parents[1]


class Assets:
    def __init__(self, files=None):
        self.files = files or {}

    def names(self, prefix=''):
        return [path for path in self.files if path.startswith(prefix)]

    def read(self, path):
        return self.files[path]


def number(value):
    b = bytearray()
    while value >= 128:
        b.append(128 | (value & 127))
        value >>= 7
    return bytes((*b, value))


def field(n, value):
    if isinstance(value, int):
        return number(n << 3) + number(value)
    return number(n << 3 | 2) + number(len(value)) + value


def achievement_sample():
    # Unrelated top-level/sub-message IDs must not leak into the event table.
    criterion = field(1, 19001) + field(3, field(1, 1)) + field(4, field(1, 17000))
    criterion += field(5, field(1, 516)) + field(6, field(1, 19002))
    return field(3, criterion) + field(1, field(1, 19003))


def balance_sample(kind='GB_ITEMS', names=('unit_example',)):
    # Create only the public outer structure, range pairs and name fields.
    n, offset, stride = tables._BALANCE_LAYOUT[kind]
    head = struct.pack('<4I', 0xdeadbeef, 2466, 0, 0)
    body = bytearray(0x238 + len(names) * stride)
    struct.pack_into('<I', body, 12, n)
    struct.pack_into('<II', body, offset, 0x238, len(names) * stride)
    for i, name in enumerate(names):
        value = name.encode('ascii') + b'\0'
        struct.pack_into('<II', body, 0x238 + i*stride, len(body), len(value))
        body += value
    return head + body


class GameTables(unittest.TestCase):
    def test_achievement_wire_paths_and_set(self):
        self.assertEqual(tables.achievement_ids(achievement_sample()), {1, 516, 17000})
        with self.assertRaises(ValueError):
            tables.achievement_ids(field(3, field(4, field(1, 2) + field(1, 3))))
        with self.assertRaises(ValueError):
            tables.achievement_ids(field(3, field(3, field(1, 1 << 31))))

    def test_achievement_wire_bounds(self):
        for data in (b'', b'\x00', b'\xff' * 11, b'\x19\0', b'\x1aff', b'\x1e',
                     field(3, field(3, field(2, b'missing id')))):
            with self.subTest(data=data), self.assertRaises(ValueError):
                tables.achievement_ids(data)

    def test_balance_rows_and_bounds(self):
        for kind in tables._BALANCE_LAYOUT:
            data = balance_sample(kind, ('example_01', 'Example_02'))
            self.assertEqual(list(tables.balance_names(data)), [(kind, 'example_01'), (kind, 'Example_02')])
        for offset, value in [(0, 7), (4, 42), (16 + 0x28, 0xffffffff),
                              (16 + 0x2c, 3), (16 + 0x238, 0xffffffff)]:
            data = bytearray(balance_sample())
            struct.pack_into('<I', data, offset, value)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                list(tables.balance_names(data))
        data = bytearray(balance_sample())
        data[-1] = 65
        with self.assertRaises(ValueError):
            list(tables.balance_names(data))

    def test_catalog_coverage_and_ambiguity(self):
        # Synthesize a catalog spanning every semantic slot. No game data is a fixture.
        slots = tables._enum(ROOT / 'src/X/Common/GlobalSNO.h', 'GLOBALGBID_')
        wanted = {}
        for slot, ordinal in slots.items():
            if ordinal >= 0:
                kind, name = tables._gb_rule(slot.removeprefix('GLOBALGBID_'))
                wanted.setdefault(kind, set()).add(name.upper())
        assets = Assets({f'gamebalance/{kind}.gam': balance_sample(kind, sorted(names))
                         for kind, names in wanted.items()})
        output = tables.gbids(ROOT, assets)
        self.assertEqual(len(output.splitlines()), 123)
        self.assertIn('GLOBALGBID_PLAYER_DEFAULT, "BARBARIAN", GB_HEROS', output)
        self.assertIn('GLOBALGBID_ITEM_RUBY_MAX_RANK, "X1_RUBY_10", GB_ITEMS', output)
        duplicate = 'gamebalance/alt.gam'
        assets.files[duplicate] = balance_sample('GB_HEROS', ['BAR_BARIAN'])
        with self.assertRaisesRegex(ValueError, 'found 2'):
            tables.gbids(ROOT, assets)
        del assets.files[duplicate], assets.files['gamebalance/GB_HEROS.gam']
        with self.assertRaisesRegex(ValueError, 'found 0'):
            tables.gbids(ROOT, assets)

    def test_actor_key_count_and_sentinels(self):
        rows = [tuple(map(int, re.findall(r'-?\d+', row)))
                for row in tables.actor_particles(ROOT).splitlines()]
        self.assertEqual(len(rows), 51)
        self.assertEqual(len({(a, b) for a, b, _, _ in rows}), 51)
        self.assertTrue(all((sno == -1) != (tag == 0xffffffff) for _, _, sno, tag in rows))

    def test_preview_is_not_completion(self):
        self.assertEqual(set(tables.generate(ROOT, Assets(), allow_partial=True)),
                         {'actor_particles.inc', 'button_maps.inc'})
        with self.assertRaisesRegex(ValueError, 'not found'):
            tables.generate(ROOT, Assets())
        files = {'d3.achievements_console.pb.bin.achu': achievement_sample()}
        preview = tables.generate(ROOT, Assets(files), allow_partial=True)
        self.assertIn('Event 17000', preview['achievement_events.inc'])
        self.assertNotIn('gbid_rows.inc', preview)

    @unittest.skipUnless(shutil.which('c++'), 'requires a host C++ compiler')
    def test_desktop_overlay_bounded_lookup(self):
        overlay = os.environ.get("D3_PATCHED_DECOMP_DIR")
        if not overlay:
            self.skipTest("requires Recomp's generated/mods directory (D3_PATCHED_DECOMP_DIR)")
        source = (Path(overlay) / 'X/Client/Achievements/CAchievementUtils.cpp').read_text()
        start = source.index('const Event * EventGetByID(EventID eID)\n{')
        lookup = source[start:source.index('\n}', start) + 2]
        files = Assets({'d3.achievements_console.pb.bin.achu': achievement_sample()})
        events = tables.achievements(ROOT, files)
        self.run_native('''
#include <cassert>
#include <cstddef>
using EventID=int;
struct Event { int category; int eID; const char *label; int operand; };
static const Event gEvents[] = {
''' + events + '};\n' + lookup + '''
int main() {
    assert(EventGetByID(1) && EventGetByID(17000));
    assert(!EventGetByID(-1) && !EventGetByID(0) && !EventGetByID(987654));
}
''')

    @unittest.skipUnless(shutil.which('c++'), 'requires a host C++ compiler')
    def test_native_controller(self):
        self.run_native('''
#include <cassert>
#include <cstring>
enum { MAP_GAME, MAP_UI };
struct Mask { unsigned bits; };
struct Button { Mask test, mask; int action; const char *name, *icon; };
static Button NPAD_JOY_FULL_MAP[2][16];
int main() {
''' + tables.controller_map() + '''
    for (const auto &mode : NPAD_JOY_FULL_MAP) {
        assert(mode[0].test.bits == 1 && mode[1].test.bits == 2);
        unsigned used = 0;
        for (const auto &row : mode) {
            unsigned b = row.mask.bits;
            assert(b && b == row.test.bits && (b & (b - 1)) == 0 && !(used & b));
            assert(row.action == &row - mode && std::strlen(row.name) > 0);
            assert(std::strncmp(row.icon, "{icon:", 6) == 0);
            used |= b;
        }
        assert(used == 0xffff);
        // Same test/mask predicate as the game's sUpdateControllerButtons.
        for (unsigned state = 0; state <= 0xffff; ++state) {
            unsigned active = 0;
            for (const auto &row : mode)
                if ((state & row.mask.bits) == row.test.bits) active |= 1u << row.action;
            assert(__builtin_popcount(active) == __builtin_popcount(state));
        }
    }
}
''')

    def run_native(self, program):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / 'test.cpp', Path(tmp) / 'test'
            src.write_text(program)
            subprocess.run(['c++', '-std=c++11', '-O2', str(src), '-o', str(exe)], check=True)
            subprocess.run([str(exe)], check=True)


if __name__ == '__main__':
    unittest.main()
