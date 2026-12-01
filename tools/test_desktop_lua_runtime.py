# SPDX-License-Identifier: MIT
"""Isolated Hydra module smoke test. No game files, game process or protobuf.

On macOS this compiles the tracked Lua runtime using NSD3Recomp's host libc
compatibility includes. Gameplay command *bodies* are replaced by functions
which fail if called, except the crafter boundary tested against a dummy player.
Pass Recomp's generated/mods directory as D3_PATCHED_DECOMP_DIR to test its
desktop-only guard on invalid crafter IDs as well.
The real class/property accessors, SWIG runtime and Hydra_Init execute unchanged.
"""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import desktop_lua_tables as d


class RuntimeTests(unittest.TestCase):
    def test_registration(self):
        root = Path(__file__).resolve().parents[1]
        default = root.parent / "NSD3Recomp"
        compat = Path(os.environ.get("D3_RECOMP_ROOT", default)) / "src/compat"
        if sys.platform != "darwin" or not (compat / "d3_host_prefix.h").is_file():
            self.skipTest("requires macOS and NSD3Recomp host headers (D3_RECOMP_ROOT)")
        cc, cxx = shutil.which("clang"), shutil.which("clang++")
        if not cc or not cxx:
            self.skipTest("requires clang and clang++")

        src = root / "src"
        lua = src / "Contrib/Contrib/lua/src"
        wrapper = (root / d.WRAPPER).read_text()
        overlay = os.environ.get("D3_PATCHED_DECOMP_DIR")
        script_path = ((Path(overlay) / Path(d.SCRIPT_UTIL).relative_to("src"))
                       if overlay else root / d.SCRIPT_UTIL)
        script_util = script_path.read_text()
        def section(a, b):
            return wrapper[wrapper.index(a):wrapper.index(b)]

        core = section("struct swig_type_info;", "// Original LuaScriptInterface_wrap.cpp:1390.")
        accessors = section("static int _wrap_LARGE_INTEGER_QuadPart_set(", "// Original LuaScriptInterface_wrap.cpp:1794.")
        start = wrapper.index("static int _wrap_MAX_AFFIX_ALLOWED_TYPES_get(")
        last = wrapper.index("static int _wrap_MAX_AFFIX_EXCLUDED_CATEGORIES_get(", start)
        accessors += wrapper[start:wrapper.index("\n}", last) + 2]
        start = wrapper.index("static int _wrap_UnlockCrafter(")
        accessors += "\n" + wrapper[start:wrapper.index("\n}", start) + 2]
        start = script_util.index("void UnlockCrafter(")
        accessors += "\n" + script_util[start:script_util.index("\n}", start) + 2]
        natives = set(d.wrappers(accessors))
        stubs = "\n".join(f'static int _wrap_{name}(lua_State* L) {{return luaL_error(L,"unexpected gameplay call");}}'
                          for name in d.wrappers(wrapper) if name not in natives)
        tail = wrapper[wrapper.index("static void SWIG_InitializeModule("):]
        checks = """
assert(type(Hydra.PowerSendOwnerCheatedDeath) == 'function')
assert(type(Hydra.ActorsLinkedByActor) == 'function')
assert(Hydra.SGAMEID_INVALID == -1)
assert(Hydra.MAX_AFFIX_ALLOWED_TYPES > 0)
assert(Hydra.GENERIC_PROJECTILE_COUNT == 0)
assert(Hydra.CHALLENGE_TYPE_GOBLIN_HUNT == 4)
assert(Hydra.DEFAULT_DESTINATION_SEARCH_RADIUS_MAX == 10)
assert(Hydra.INFINITE == 4294967295)
assert(Hydra.AISTATESET_GBID_TYPE_GUARD_OBJECT == Hydra.AIBEHAVIOR_TYPE_GUARD_OBJECT)
assert(Hydra.A39_CRAFTER_TYPE_DEVILS_HAND == Hydra.CRAFTER_TYPE_INVALID)
assert(Hydra.A39_CRAFTER_TYPE_MADE_TO_ORDER == Hydra.CRAFTER_TYPE_INVALID)
Hydra.UnlockCrafter(42, Hydra.A40_CRAFTER_TYPE_HORADRIM)
local invalid = Hydra.NAVMESH_HANDLE_NONE
assert(invalid.nSquareIndex == -1 and invalid.idSScene == -1)
assert(not Hydra.NavMeshHandle___eq(invalid, invalid))
assert(getmetatable(invalid) ~= nil)
"""
        if overlay:
            checks += """
Hydra.UnlockCrafter(42, Hydra.A39_CRAFTER_TYPE_DEVILS_HAND)
Hydra.UnlockCrafter(42, Hydra.A39_CRAFTER_TYPE_MADE_TO_ORDER)
Hydra.UnlockCrafter(42, Hydra.A40_CRAFTER_TYPE_COUNT)
"""
        header = """
#include <stdio.h>
#include <string.h>
#include "X/Common/CommonTypes.h"
#include "X/Common/Crafting/ItemCraftingSwig.h"
#include "X/Common/ItemsSwig.h"
typedef ACDID VACDID;
struct Player {};
static Player dummy_player;
static int craft_lookups = 0;
static int craft_unlocks = 0;
static CrafterType unlocked_type = CRAFTER_TYPE_INVALID;
static Player *PlayerGetByACD(ACDID actor) {
    ++craft_lookups;
    return actor == 42 ? &dummy_player : nullptr;
}
static void SCrafterUnlock(Player &, CrafterType type) {
    ++craft_unlocks;
    unlocked_type = type;
}
void UnlockCrafter(VACDID, CrafterType);
extern "C" {
#include "lua.h"
#include "lauxlib.h"
#include "lualib.h"
}
"""
        main = '''
int main() {
    lua_State *L = luaL_newstate();
    if (!L) return 2;
    luaL_openlibs(L);
    Hydra_Init(L);
    if (luaL_dostring(L, R"CHECKS(%s)CHECKS")) {
        fprintf(stderr, "Hydra registration test: %%s\\n", lua_tostring(L, -1));
        return 1;
    }
    if (craft_lookups != 1 || craft_unlocks != 1 || unlocked_type != CRAFTER_TYPE_HORADRIM)
        return 3;
    lua_close(L);
}
''' % checks
        generated = d.generate(root)["lua_tables.inc"]
        with tempfile.TemporaryDirectory(prefix="desktop-hydra-") as temp:
            work = Path(temp)
            (work / "smoke.cc").write_text("\n".join([header, core, accessors, stubs, generated, tail, main]))
            flags = ["-Wno-everything", "-fsigned-char", "-fno-strict-aliasing", "-DNON_MATCHING", "-DNDEBUG",
                     "-D_FORTIFY_SOURCE=0", "-I", str(compat), "-I", str(src), "-I", str(lua),
                     "-include", str(compat / "d3_host_prefix.h")]
            def run(argv):
                subprocess.run(argv, cwd=work, check=True)
            run([cc, "-std=gnu11", *flags, "-c", *sorted(lua.glob("*.c"))])
            run([cxx, "-std=c++11", *flags, "smoke.cc", *sorted(work.glob("*.o")), "-o", "smoke"])
            run([work / "smoke"])
