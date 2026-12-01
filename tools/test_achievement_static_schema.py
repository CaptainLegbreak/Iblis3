"""Test the authored achievement asset schema without requiring any game files."""
from pathlib import Path
import os
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "tools/desktop-save-v1"
SCHEMA = SCHEMAS / "AchievementsStaticData.proto"
MESSAGE = "D3.AchievementsStaticData.AchievementFile"


def varint(number):
    result = bytearray()
    while number >= 128:
        result.append((number & 127) | 128)
        number >>= 7
    result.append(number)
    return bytes(result)


def integer(tag, value):
    return varint(tag << 3) + varint(value)


def fixed(tag, value):
    return varint((tag << 3) | 5) + value


def block(tag, value):
    return varint((tag << 3) | 2) + varint(len(value)) + value


class AchievementStaticSchemaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.protoc = os.environ.get("D3_TEST_PROTOC") or shutil.which("protoc")
        if not cls.protoc or subprocess.check_output([cls.protoc, "--version"]).strip() != b"libprotoc 2.6.0":
            raise unittest.SkipTest("set D3_TEST_PROTOC to protoc 2.6.0")

    def process(self, action, data):
        return subprocess.check_output([self.protoc, "-I", SCHEMAS, f"--{action}={MESSAGE}", SCHEMA],
                                       input=data)

    def test_consumer_fields_and_wire_kinds(self):
        attr = block(1, b"test") + block(2, b"fixture")
        first = 1 << 44
        second = first + 1
        category = integer(1, 17) + integer(2, 9) + integer(4, 3) + block(5, attr)
        achievement = (integer(1, first) + integer(2, second) + integer(3, 17)
                       + integer(4, 2) + integer(5, 15) + integer(6, 256) + integer(7, 3)
                       + block(9, attr))
        modifier = (integer(1, 1) + fixed(2, b"test") + integer(3, 1) + integer(4, second))
        start = integer(1, 172) + integer(2, second) + block(3, modifier) + integer(4, 60)
        criteria = (integer(1, first + 2) + integer(2, first) + block(3, start)
                    + block(4, integer(1, 173)) + block(5, integer(1, 174))
                    + integer(6, 12) + integer(7, 3) + fixed(8, b"eval")
                    + integer(9, 1024) + block(10, attr))
        wire = block(1, category) + block(2, achievement) + block(3, criteria) + block(4, attr)
        decoded = self.process("decode", wire)
        for expected in (
            b'parent_id: 9', b'minimum_criteria: 2', b'points_value: 15', b'order_hint: 3',
            b'superseding_achievement_id: 17592186044417', b'category_id: 17',
            b'criteria_id: 17592186044418', b'parent_achievement_id: 17592186044416',
            b'start_event {', b'advance_event {', b'fail_event {', b'id: 172', b'id: 173',
            b'id: 174', b'necessary_condition: 1', b'target: 1953719668', b'operand: 1',
            b'comparand: 17592186044417', b'timer_duration: 60', b'necessary_quantity: 12',
            b'evalutation_class: 1818326629', b'flags: 1024', b'key: "test"', b'value: "fixture"',
        ):
            self.assertIn(expected, decoded)
        self.assertNotIn(b"criteria_shared_with_achievement_id:", decoded)
        self.assertEqual(self.process("encode", decoded), wire)

    def test_private_ps4_achu_if_provided(self):
        assets = os.environ.get("D3_TEST_ACHU_DIR")
        if not assets:
            self.skipTest("set D3_TEST_ACHU_DIR to private readable PS4 metadata to verify assets")
        paths = [Path(assets) / f"d3.achievements{s}.pb.bin.achu" for s in ("", "_console")]
        for path in paths:
            with self.subTest(asset=path.name):
                wire = path.read_bytes()
                self.assertTrue(wire, "empty metadata fixture")
                decoded = self.process("decode", wire)
                self.assertIn(b"start_event {", decoded)
                self.assertIn(b"advance_event {", decoded)
                self.assertIn(b"fail_event {", decoded)
                self.assertEqual(self.process("encode", decoded), wire)


if __name__ == "__main__":
    unittest.main()
