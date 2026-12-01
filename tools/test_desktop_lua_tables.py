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
        with self.assertRaisesRegex(ValueError, "preview"):
            d.generate(root)
        result = d.generate(root, allow_partial=True)["lua_tables.inc"]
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
