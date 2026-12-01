# SPDX-License-Identifier: MIT
import unittest
from pathlib import Path
import desktop_lua_tables as d


class DesktopLuaTests(unittest.TestCase):
    def test_commands_skip_only_numbered_overloads_and_require_definition(self):
        source = """
        static int _wrap_Foo__SWIG_0(lua_State *L) {}
        static int _wrap_Foo(lua_State *L) {}
        // static int _wrap_No(lua_State *L) {}
        static int _wrap_Prototype(lua_State *L);
        static int _wrap_Operand___eq(lua_State *L) {}
        """
        self.assertEqual(d.wrappers(source), ["Foo", "Operand___eq"])
        with self.assertRaisesRegex(ValueError, "no public dispatcher"):
            d.wrappers("static int _wrap_Only__SWIG_0(lua_State *L) {}")

    def test_enum_literals_and_fail_closed(self):
        self.assertEqual(dict(d.constants_from_header("enum Api { A=-1, B, C=0x20u, D };")),
                         {"A": -1, "B": 0, "C": 32, "D": 33})
        with self.assertRaisesRegex(ValueError, "unsupported script enum"):
            list(d.constants_from_header("enum { A=1<<2, B };"))

    def test_source_registration(self):
        root = Path(__file__).resolve().parents[1]
        result = d.generate(root)["lua_tables.inc"]
        self.assertIn('{"PowerSendOwnerCheatedDeath",_wrap_PowerSendOwnerCheatedDeath}', result)
        self.assertIn('{"QuadPart",_wrap_LARGE_INTEGER_QuadPart_get,_wrap_LARGE_INTEGER_QuadPart_set}', result)
        self.assertIn('{"__eq",_wrap_NavMeshHandle___eq}', result)
        self.assertIn('{"NAVMESH_HANDLE_NONE",_wrap_NAVMESH_HANDLE_NONE_get,0}', result)
        self.assertIn('("GENERIC_PROJECTILE_COUNT"),0,', result)
        self.assertIn('("CHALLENGE_TYPE_GOBLIN_HUNT"),4,', result)
        self.assertEqual(tuple(sorted(t[0] for t in d.TYPES)), tuple(t[0] for t in d.TYPES))
        self.assertEqual(len(d.TYPES), 12)
        self.assertNotIn("__SWIG_0", result)
        self.assertEqual(result, d.generate(root, allow_partial=True)["lua_tables.inc"])

    def test_desktop_compatibility_contract(self):
        root = Path(__file__).resolve().parents[1]
        vals = d.read_constants(root)
        self.assertEqual(len(vals), 3371)
        self.assertEqual(vals["AISTATESET_GBID_TYPE_COUNT"], vals["AIBEHAVIOR_TYPE_STATIONARY"])
        self.assertEqual(vals["AISTATE_GBID_SUBTYPE_ON_HIT"], vals["AIDECISION_TYPE_ON_HIT"])
        self.assertEqual(vals["A40_CRAFTER_TYPE_HORADRIM"], vals["CRAFTER_TYPE_HORADRIM"])
        self.assertEqual(vals["A39_CRAFTER_TYPE_DEVILS_HAND"], vals["CRAFTER_TYPE_INVALID"])
        self.assertEqual(vals["A39_CRAFTER_TYPE_MADE_TO_ORDER"], vals["CRAFTER_TYPE_INVALID"])
        self.assertEqual(vals["INFINITE"], 0xffffffff)
        self.assertEqual(vals["QUEST_STATUS_INVALID"], -1)
        self.assertGreater(vals["MAX_QUEST_SUBSTATES"], 0)
        self.assertEqual(vals["SCRIPT_REFERENCE_PC_AND_CONSOLE"], 0)
        self.assertNotEqual(vals["SCRIPT_SOFT_REFERENCE_PC_AND_CONSOLE"], 0)
