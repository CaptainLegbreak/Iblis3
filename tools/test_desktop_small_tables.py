import re
import struct
import unittest
from pathlib import Path

import desktop_small_tables as tables

ROOT = Path(__file__).resolve().parents[1]


def hud(buttons):
    # Entirely synthetic, including the parent paths. Deliberately non-sorted rows.
    body = bytearray(0x30 + 0x170 * len(buttons))
    struct.pack_into("<III", body, 16, len(buttons), 0x30, 0x170 * len(buttons))
    for i, button in enumerate(buttons):
        for field, text in ((0x10, f"game_skill_hotbar_{button}"), (0x28, "Fake.Dialog")):
            b = text.encode() + b"\0"
            struct.pack_into("<II", body, 0x30 + 0x170*i + field, len(body), len(b))
            body.extend(b)
    return b"\0"*16 + body


class SmallTablesTests(unittest.TestCase):
    def test_parent_and_slot_order_come_from_controls(self):
        result = tables.hotbar_anchors(hud([3, 2, 4, 1]))
        self.assertEqual(result.splitlines(), [
            f'    case {i+1}: return "Root.NormalLayer.Fake.Dialog.game_skill_hotbar_{i}";'
            for i in range(1, 5)])

    def test_missing_and_duplicate_slots_fail(self):
        for buttons in ([1, 2, 3], [1, 2, 3, 4, 2]):
            with self.assertRaises(ValueError):
                tables.hotbar_anchors(hud(buttons))

    def test_truncated_control_and_bad_string_fail(self):
        with self.assertRaises(ValueError):
            tables.hotbar_anchors(hud([1, 2, 3, 4])[:60])
        ui = bytearray(hud([1, 2, 3, 4]))
        struct.pack_into("<I", ui, 16 + 0x30 + 0x28, 0xffffffff)
        with self.assertRaises(ValueError):
            tables.hotbar_anchors(ui)

    def test_nvn_only_declared_vars_not_typedefs(self):
        header = """typedef void (*PhantomFunc)();
        extern nvn::DeviceGetProcAddressFunc pfncpp_nvnDeviceGetProcAddress;
        extern nvn::AlphaFunc pfncpp_nvnAlpha; // with a comment"""
        self.assertEqual(tables.nvn_entry_points(header), "NVN_ENTRY(Alpha)\nNVN_ENTRY(DeviceGetProcAddress)\n")
        for bad in ("extern AlphaFunc pfncpp_nvnBeta;", "extern AlphaFunc pfncpp_nvnAlpha;"):
            with self.assertRaises(ValueError):
                tables.nvn_entry_points(header + "\n" + bad)

    def test_complete_source_tables(self):
        out = tables.generate(ROOT, hud([1, 2, 3, 4]))
        self.assertEqual(len(out), 5)
        self.assertEqual(len(set(out["nvn_entry_points.inc"].splitlines())), 516)
        colors = out["font_colors.inc"].splitlines()
        self.assertEqual(len(colors), 40)
        self.assertTrue(all(line.endswith(", 0xff),") for line in colors))
        sounds = list(map(int, re.findall(r"\d+", out["error_sounds.inc"])))
        self.assertEqual(len(sounds), 196)
        self.assertEqual(sounds[195], 0xffffffff)
        self.assertNotEqual(sounds[5], 0xffffffff)  # mana
        self.assertNotEqual(sounds[5], sounds[10])  # discipline is secondary


if __name__ == "__main__":
    unittest.main()
