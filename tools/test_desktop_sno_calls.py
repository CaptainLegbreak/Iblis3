# SPDX-License-Identifier: MIT
"""Synthetic fixtures only; no installed game or external archive is required."""
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

import desktop_sno_calls as sno


def toc(groups, n=70):
    bodies, counts, starts = [], [], []
    size = 0
    for group in range(n):
        names = groups.get(group, [])
        directory, pool = bytearray(), bytearray()
        for guid, name in enumerate(names):
            directory += struct.pack("<III", group, guid, len(pool))
            pool += name.encode("latin1") + b"\0"
        starts.append(size)
        bodies.append(directory + pool)
        counts.append(len(names))
        size += len(bodies[-1])
    return struct.pack(f"<{3*n+1}I", *counts, *starts, *counts, 0) + b"".join(bodies)


def put(root, path, text):
    p = root / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


class DirectoryTests(unittest.TestCase):
    def test_typed_names_and_bad_boundaries(self):
        valid = toc({0: ["A b", "Café"], 2: ["A b"]}, 3)
        self.assertEqual(list(sno.read_toc(valid, 3)), [(0, "A b"), (0, "Café"), (2, "A b")])
        for offset, value in [(0, 4000), (12, 9), (16, 50000), (40, 1), (48, 500)]:
            wrong = bytearray(valid)
            struct.pack_into("<I", wrong, offset, value)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                list(sno.read_toc(wrong, 3))
        for wrong in [valid[:-1], valid[:39]]:
            with self.assertRaises(ValueError):
                list(sno.read_toc(wrong, 3))

    def test_match_ambiguity_stays_unregistered(self):
        groups = {1: "ACTOR_SNO", 2: "POWER_SNO"}
        data = [(1, "A-B"), (1, "A_B"), (1, "p2_Only"), (1, "x1_Twin"), (1, "p6_Twin"), (2, "A B")]
        a = sno.Catalog(data, groups)
        self.assertEqual(a.match("ACTOR_SNO", ["A B"]), (None, "ambiguous"))
        self.assertEqual(a.match("ACTOR_SNO", ["a-b"])[0], "A-B")
        self.assertEqual(a.match("ACTOR_SNO", ["Only"])[0], None)
        self.assertEqual(a.match("ACTOR_SNO", ["Only"], True)[0], "p2_Only")
        self.assertEqual(a.match("ACTOR_SNO", ["Twin"], True), (None, "ambiguous"))
        self.assertEqual(a.match("POWER_SNO", ["Only"], True)[0], None)
        for unsafe in ["A/B", "A\\B", "A\nB"]:
            with self.assertRaises(ValueError):
                sno.Catalog([(1, unsafe)], groups)

    def test_console_roles_and_types(self):
        groups = {1: "SOUND_SNO", 2: "WORLD_SNO", 3: "LEVELAREA_SNO", 4: "TEXTURE_SNO"}
        self.assertEqual(sno.group_and_spellings("WORLD_DUNGEON_FINDER_LEVEL_02", groups),
                         ("WORLD_SNO", ["X1_LR_Level_02"]))
        self.assertEqual(sno.group_and_spellings("LEVELAREA_DUNGEON_FINDER_LEVEL_02", groups),
                         ("LEVELAREA_SNO", ["X1_LR_Level_02"]))
        self.assertEqual(sno.group_and_spellings("TILEDWINDOW_SKILLTOOLTIP_BORDER_LEFT", groups),
                         ("TEXTURE_SNO", ["TiledWindow2_BorderLEFT"]))
        self.assertEqual(sno.group_and_spellings("SOUND_PANEL_GENERIC_OPEN", groups)[1][0],
                         "UI_Console_PANEL_GENERIC_OPEN")
        self.assertIsNone(sno.exclusion("SOUND_MENU_SELECT"))
        self.assertEqual(sno.exclusion("TUTORIAL_AMIIBO_USAGE"), "no desktop NFC reader")
        self.assertEqual(sno.exclusion("TUTORIAL_EVADE_JOYCON_NX64"), "no single-Joy-Con controls")

    def test_siegebreaker_clone_uses_an_actor_not_a_monster(self):
        groups = {1: "ACTOR_SNO", 2: "MONSTER_SNO"}
        group, candidates = sno.group_and_spellings("MONSTER_WIZARD_MIRROR_IMAGE", groups)
        self.assertEqual("ACTOR_SNO", group)
        self.assertIsNone(sno.Catalog([(2, candidates[0])], groups).match(group, candidates)[0])
        self.assertEqual(candidates[0], sno.Catalog([(1, candidates[0])], groups).match(group, candidates)[0])

    def test_item_powers_and_first_kill_monsters_are_not_generic_assets(self):
        self.assertEqual(sno.presentation_spellings("POWER", "HELLFIRE_AMULET_HEAVENLY_STRENGTH"),
                         ["ItemPassive_Unique_Ring_789_x1"])
        self.assertNotEqual(sno.presentation_spellings("POWER", "X1_CE_PET"),
                            sno.presentation_spellings("POWER", "SUMMON_COSMETIC_PET"))
        self.assertEqual(sno.progression_spellings("MONSTER", "UNIQUE_UNBURIED"), ["Unburied_A_Unique"])
        self.assertEqual(sno.progression_spellings("ACTOR", "UNIQUE_UNBURIED"), [])

    def test_portal_sound_and_necromancer_view_keep_the_console_roles(self):
        self.assertEqual(sno.presentation_spellings("SOUND", "PORTAL_HIGHLIGHT"),
                         ["Object_Portal_MouseOver"])
        self.assertEqual(sno.presentation_spellings("SOUND", "PORTAL_HIGHLIGHT_LOOP"),
                         ["Object_Portal_MouseOver_Loop"])
        necro = sno.group_and_spellings("OBSERVER_CONSOLE_INVENTORY_NECROMANCER", {})
        self.assertEqual(necro, sno.group_and_spellings("OBSERVER_CONSOLE_INVENTORY_CRUSADER", {}))
        self.assertNotEqual(necro, sno.group_and_spellings("OBSERVER_CONSOLE_INVENTORY_DEFAULT", {}))

    def test_status_effects_and_marker_resources_keep_their_type(self):
        self.assertEqual(sno.presentation_spellings("EFFECTGROUP", "ELECTRICEEL_ELECTRIC_BURST"),
                         ["ElectricEel_caster_lightNova"])
        self.assertEqual(sno.presentation_spellings("EFFECTGROUP", "LEADERBOARD_FANFARE_BACK"),
                         ["p1_Achievement_toast_back_UI_red"])
        self.assertEqual(sno.presentation_spellings("EFFECTGROUP", "SEASON_FANFARE_FRONT"),
                         ["p1_Achievement_toast_front_UI_Season"])
        groups = {1: "ACTOR_SNO", 2: "MONSTER_SNO"}
        group, candidates = sno.group_and_spellings("MONSTER_POWER_PROXY_SEEKER", groups)
        self.assertEqual(group, "ACTOR_SNO")
        self.assertIsNone(sno.Catalog([(2, candidates[0])], groups).match(group, candidates)[0])

    def test_pc_exclusions_keep_console_peers_and_brawling(self):
        for pc_slot in ("PARTICLE_CHALLENGE_RIFT_ORB_PICKUP_UI_FX_B",
                        "STRINGLIST_LOADSCREEN_TIPS_X1_MAX_LEVEL",
                        "TEXTURE_DEFAULT_CLASSIC_LARGE_CURSOR",
                        "OBSERVER_STORE_GRID_TALL_HERO", "OBSERVER_WHATSNEW_SMALL_PET",
                        "SOUND_PVP_CALLOUT_KILLSTREAK", "SHADER_DEBUG_ENVMAP",
                        "SCRIPT_PERFTESTBETA", "STRINGLIST_PLATINUM_GENERAL",
                        "ACTOR_CINEMATIC_MODEL_FINAL", "POWERS_DUNGEONFINDER_BUFF",
                        "TUTORIAL_ALT_LEVEL_ADVANCEMENT", "STRINGLIST_BNET_REWARDS",
                        "TEXTURE_NECRO_REVIVE_BILE_CRAWLER_CHINA",
                        "EFFECT_GROUP_INTERACT_ICON_LEFT", "EFFECT_GROUP_INTERACT_ICON_NEUTRAL",
                        "POWERS_PVP_ROUNDEND_BUFF", "WORLD_MARKERSET_TOOL", "SCRIPT_BOOST"):
            with self.subTest(pc_slot=pc_slot):
                self.assertIsNotNone(sno.exclusion(pc_slot))
        for keep in ("PARTICLE_CHALLENGE_RIFT_ORB_PICKUP_UI_FX_B_CONSOLE",
                     "STRINGLIST_LOADSCREEN_TIPS_CONSOLE_MAX_LEVEL",
                     "STRINGLIST_LOADSCREEN_TIPS_PVP", "OBSERVER_WHATSNEW_PET",
                     "TEXTURE_WAYPOINT_CURSOR", "SOUND_PVP_DUEL",
                     "ACTOR_HEALTH_GLYPH", "SHADER_DEBUG_GFX_PROG",
                     "POWERS_BANNER_DROP_PVP", "WORLD_BRAWLING",
                     "TUTORIAL_HEARTH_UNLOCKED", "EFFECT_GROUP_INTERACT_ICON",
                     "APPEARANCE_NECRO_REVIVE_BILE_CRAWLER"):
            with self.subTest(keep=keep):
                self.assertIsNone(sno.exclusion(keep))

    def test_localized_asset_names_keep_class_sex_and_difficulty(self):
        groups = {1: "STRINGLIST_SNO", 2: "TUTORIAL_SNO"}
        catalog = sno.Catalog([
            (1, "PlayerNames_Necromancer_Female"), (1, "PlayerNames_Necromancer_Male"),
            (1, "X1_ConsoleLoadscreenTips_LowLevel"), (1, "X1_ConsoleLoadscreenTips_HighLevel"),
            (1, "X1_ConsoleLoadscreenTips_Always"), (2, "p3_KCube_RecipesPrompt_Console"),
            (2, "p3_KCube_RecipesPrompt"),
        ], groups)
        roles = [
            ("STRINGLIST_CONSOLE_NECROMANCER_FEMALE_NAMES", "PlayerNames_Necromancer_Female"),
            ("STRINGLIST_LOADSCREEN_TIPS_CONSOLE_MAX_LEVEL", "X1_ConsoleLoadscreenTips_HighLevel"),
            ("TUTORIAL_CONSOLE_CUBE_RECIPE_PROMPT", "p3_KCube_RecipesPrompt_Console"),
            ("STRINGLIST_CONSOLE_BARBARIAN_FEMALE_NAMES", None),
        ]
        for key, expected in roles:
            with self.subTest(role=key):
                group, spellings = sno.group_and_spellings(key, groups)
                self.assertEqual(catalog.match(group, spellings, allow_version=True)[0], expected)

    def test_rift_and_menu_cues_respect_mode_and_variant(self):
        self.assertEqual(sno.presentation_spellings("PARTICLE", "CHALLENGE_RIFT_ORB_PICKUP_UI_FX_B_CONSOLE"),
                         ["Challenge_Rifts_ProgressBar_GetOrb_B_Con"])
        self.assertEqual(sno.presentation_spellings("PARTICLE", "CHALLENGE_RIFT_ORB_PICKUP_UI_FX_B"), [])
        self.assertEqual(sno.presentation_spellings("PARTICLE", "TIERED_RIFT_GEM_UPGRADE_FAILED_UI_FX_A"),
                         ["X1_Tiered_Rifts_Gem_UI_Upgrade_Fail_FX_A"])
        self.assertEqual(sno.presentation_spellings("PARTICLE", "TIERED_RIFT_GEM_UPGRADE_UI_FX_A"),
                         ["X1_Tiered_Rifts_Gem_UI_Upgrade_FX_A"])
        self.assertEqual(sno.presentation_spellings("SOUND", "CONSOLE_GAMESETTINGS_DIFFICULTY_CONFIRM"),
                         ["X1_UI_Console_GameSettings_ChooseDIFFICULTY"])

    def test_adventure_tutorial_does_not_mix_subtitles_or_ordinals(self):
        voiced = sno.group_and_spellings("SOUND_OPEN_WORLD_TUTORIAL_03", {})
        subtitle = sno.group_and_spellings("STRINGLIST_OPEN_WORLD_TUTORIAL_03", {})
        groups = {1: voiced[0], 2: subtitle[0]}
        catalog = sno.Catalog([(1, voiced[1][0].replace("03", "04")),
                               (1, subtitle[1][0]), (2, subtitle[1][0])], groups)
        self.assertEqual(voiced[0], "SOUND_SNO")
        self.assertEqual(subtitle[0], "STRINGLIST_SNO")
        self.assertIsNone(catalog.match(*voiced)[0])
        self.assertEqual(catalog.match(*subtitle)[0], subtitle[1][0])

    def test_filigree_requires_an_actor_and_pickup_is_not_attractor(self):
        groups = {1: "ACTOR_SNO", 2: "TEXTURE_SNO", 3: "EFFECTGROUP_SNO"}
        film = sno.group_and_spellings("ACTOR_CONSOLE_MENU_FILAGREE", groups)
        pickup = sno.group_and_spellings("EFFECT_GROUP_PICKUP_BLOODSHARD", groups)
        attractor = sno.group_and_spellings("EFFECT_GROUP_PICKUP_BLOODSHARD_ATTRACTOR", groups)
        catalog = sno.Catalog([(2, film[1][0]), (3, attractor[1][0])], groups)
        self.assertEqual(film[0], "ACTOR_SNO")
        self.assertIsNone(catalog.match(*film)[0])
        self.assertIsNone(catalog.match(*pickup)[0])
        self.assertEqual(catalog.match(*attractor)[0], attractor[1][0])

    def test_nephalem_glory_distinguishes_the_two_globe_powers(self):
        groups = {1: "POWER_SNO", 2: "ACTOR_SNO"}
        catalog = sno.Catalog([
            (1, "Console_PowerGlobe"), (1, "Console_PowerGlobe_v2_x1"),
            (2, "Console_PowerGlobe_v2_x1"),
        ], groups)
        for key, name in [
            ("POWERS_NEPHALEM_GLORY", "Console_PowerGlobe"),
            ("POWERS_NEPHALEM_GLORY_X1", "Console_PowerGlobe_v2_x1"),
        ]:
            group, spellings = sno.group_and_spellings(key, groups)
            self.assertEqual(group, "POWER_SNO")
            self.assertEqual(catalog.match(group, spellings)[0], name)
        missing_power = sno.Catalog([(2, "Console_PowerGlobe_v2_x1")], groups)
        self.assertIsNone(missing_power.match("POWER_SNO", ["Console_PowerGlobe_v2_x1"])[0])

    def test_hud_class_and_quest_number_are_preserved(self):
        self.assertEqual(sno.presentation_spellings("ACTOR", "CONSOLE_ARCANUM_BAR_REVERSED"),
                         ["ArcaneBarConsoleReversed"])
        self.assertEqual(sno.presentation_spellings("ACTOR", "CONSOLE_FAITH_BAR"),
                         ["WrathBarConsole"])
        self.assertEqual(sno.progression_spellings("QUEST", "BOUNTY_TURNIN_A3"),
                         ["X1_AdventureMode_BountyTurnIn_A3"])
        self.assertEqual(sno.progression_spellings("TREASURECLASS", "BOUNTY_REWARD_BONUS_ACT_3"),
                         ["X1_BountyRewardBonusA3"])
        self.assertEqual(sno.progression_spellings("TREASURECLASS", "CATCHUP_BOOST_9"),
                         ["X1_CatchupDrop09"])
        self.assertEqual(sno.progression_spellings("TREASURECLASS", "CATCHUP_BOOST_17"), [])

    def test_party_badges_same_basename_remain_typed(self):
        groups = {1: "EFFECTGROUP_SNO", 2: "TEXTURE_SNO", 3: "SHADER_SNO", 4: "SHADERMAP_SNO"}
        badges = sno.Catalog([(1, "Console_Player2Indicator"), (1, "Console_PlayerIndicator_P2"),
                              (1, "Console_PlayerIndicator_P2_2"), (2, "Console_PlayerIndicator_P2_2"),
                              (1, "Console_TargetLock_P3")], groups)
        for key, group, name in [
            ("EFFECT_GROUP_INDICATOR_PLAYER2", "EFFECTGROUP_SNO", "Console_Player2Indicator"),
            ("EFFECTGROUP_PLAYER_2", "EFFECTGROUP_SNO", "Console_PlayerIndicator_P2"),
            ("EFFECTGROUP_PLAYER_2_NUM", "EFFECTGROUP_SNO", "Console_PlayerIndicator_P2_2"),
            ("EFFECTGROUP_PLAYER_2_NUM_TEXT", "TEXTURE_SNO", "Console_PlayerIndicator_P2_2"),
            ("EFFECTGROUP_PLAYER_1_NUM_TEXT", "TEXTURE_SNO", None),
            ("EFFECT_GROUP_TARGET_LOCKED_P3", "EFFECTGROUP_SNO", "Console_TargetLock_P3"),
        ]:
            with self.subTest(role=key):
                actual_group, spellings = sno.group_and_spellings(key, groups)
                self.assertEqual(actual_group, group)
                self.assertEqual(badges.match(group, spellings)[0], name)
        for key, group in [("SUBOBJECT_PROJECTED_LAYER_SHADER", "SHADER_SNO"),
                           ("SUBOBJECT_PROJECTED_LAYER_SHADERMAP", "SHADERMAP_SNO")]:
            self.assertEqual(sno.group_and_spellings(key, groups), (group, ["Projected_Layer_PMA"]))

    def test_round_minimap_and_crafter_do_not_select_other_variants(self):
        groups = {1: "ACTOR_SNO", 2: "TEXTURE_SNO"}
        self.assertEqual(sno.group_and_spellings("MINIMAP_TEXTURE_SIDEBAR_MASK", groups),
                         ("TEXTURE_SNO", ["Minimap_Mask_Sidebar"]))
        self.assertEqual(sno.group_and_spellings("MINIMAP_TEXTURE_SIDEBAR_MASK_ROUND", groups),
                         ("TEXTURE_SNO", ["Minimap_Mask_Sidebar_Round"]))
        entries = [(1, "p2_HQ_ZoltunKulle"), (1, "p2_HQ_ZoltunKulle_NPC")]
        group, probes = sno.group_and_spellings("ACTOR_ZOLTUN_KULLE_ARTISAN", groups)
        self.assertEqual(sno.Catalog(entries, groups).match(group, probes)[0], "p2_HQ_ZoltunKulle")
        self.assertIsNone(sno.Catalog(entries[1:], groups).match(group, probes)[0])

    def test_linked_portals_and_chests_do_not_bind_similar_types(self):
        groups = {1: "WORLD_SNO", 2: "TREASURECLASS_SNO", 3: "ACTOR_SNO", 4: "MONSTER_SNO"}
        examples = [
            ("UBER_BOSS_WORLD_04", "WORLD_SNO", "A4dun_Uber_Diablo_ShadowRealm_01"),
            ("TREASURECLASS_RESPLENDENT_CHEST", "TREASURECLASS_SNO", "LootClicky_Type5_10_minute"),
            ("MONSTER_SPORE_POD", "ACTOR_SNO", "Spore"),
        ]
        catalog = sno.Catalog([(1, "Uber_BossWorld3"), (4, "SporePod")], groups)
        for key, group, name in examples:
            with self.subTest(role=key):
                actual_group, probes = sno.group_and_spellings(key, groups)
                self.assertEqual(actual_group, group)
                self.assertIn(name, probes)
                self.assertIsNone(catalog.match(group, probes, allow_version=True)[0])

    def test_set_item_twinkle_never_uses_primal_variant(self):
        groups = {1: "EFFECTGROUP_SNO"}
        group, probes = sno.group_and_spellings("EFFECTGROUP_TWINKLE_SET", groups)
        self.assertIsNone(sno.Catalog([(1, "ItemFlippy_Set_Med_Primal")], groups).match(group, probes, True)[0])
        self.assertEqual(sno.Catalog([(1, "ItemFlippy_Set_Med")], groups).match(group, probes, True)[0],
                         "ItemFlippy_Set_Med")

    def test_pickup_effects_select_the_matching_rift_and_phase(self):
        for key, name in [
            ("NORMAL_LOOT_RUN_ORB_PICKUP", "p1_Rifts_Orb_Pickup"),
            ("TIERED_LOOT_RUN_ORB_PICKUP_ATTRACTOR", "p1_Tiered_Rifts_Orb_Attract"),
            ("CHALLENGE_RIFT_ORB_PICKUP", "Challenge_Rifts_Orb_Pickup"),
        ]:
            self.assertEqual(sno.presentation_spellings("EFFECTGROUP", key), [name])
            self.assertEqual(sno.presentation_spellings("PARTICLE", key), [])
        groups = {1: "ACTOR_SNO", 29: "POWER_SNO"}
        self.assertEqual(sno.group_and_spellings("POWERS_BRICKHOUSE_EXPLOSION", groups),
                         ("ACTOR_SNO", ["Brickhouse_SmashDoor"]))

    def test_separate_shadow_and_projected_masks(self):
        groups = {37: "SHADER_SNO", 44: "TEXTURE_SNO"}
        c = sno.Catalog([(37, "PostFX ToneMap Gray"), (37, "v11 PostFX Desaturate"),
                         (44, "Default_PMA_Mask"), (44, "Shadow_Mask")], groups)
        for key, expected in [
            ("SUBOBJECT_SHADOW_MAP_MASK", "Shadow_Mask"),
            ("SUBOBJECT_PMA_MASK_TEXTURE", "Default_PMA_Mask"),
            ("POSTFX_GRAYSCALE_SHADER", "v11 PostFX Desaturate"),
        ]:
            group, spellings = sno.group_and_spellings(key, groups)
            self.assertEqual(c.match(group, spellings)[0], expected)

    def test_dense_slot_numbers_and_literals(self):
        with self.assertRaises(ValueError):
            sno.read_slots("GLOBALSNO_MISSING = 1,\nNUM_GLOBAL_SNOS = 2")
        self.assertEqual(sno.cpp_string('A"é'), '"A\\"\\351"')


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        groups = {1: ("ACTOR", ".acr"), 2: ("POWER", ".pow"), 3: ("EFFECTGROUP", ".efg"),
                  4: ("GLOBAL", ".glo"), 5: ("SHADER", ".shd")}
        self.group_rows = "\n".join(f"{g}_SNO = {i}," for i, (g, ext) in groups.items())
        put(self.root, "src/X/Common/SNO/SNOFiles.h", "enum { SNOGROUP_NONE = -1,\n" +
            self.group_rows + "\nMAX_SNO_GROUPS = 70, };\nenum {\nUNRELATED_FLAG_SNO = 4,\n};")
        exts = [groups.get(i, ("", ""))[1] for i in range(70)]
        put(self.root, "src/X/Common/SNO/SNOFiles.cpp", 'cgszSNOExtensions[70] = {' +
            ','.join(f'"{ext}"' for ext in exts) + '};')
        self.slot_rows = """GLOBALSNO_GLOBALS = 0,
GLOBALSNO_POWERS_TEST_BEAM = 1,
GLOBALSNO_UNK_2 = 2, // group 1 "Plain actor"
GLOBALSNO_SHADER_UNUSED_PS3 = 3,
GLOBALSNO_ACTOR_FRONTEND_NECROMANCER_MALE = 4,
GLOBALSNO_SHADER_SPRITE_DEFAULT = 5,
NUM_GLOBAL_SNOS = 6"""
        put(self.root, "src/X/Common/GlobalSNO.h", self.slot_rows)
        put(self.root, "src/X/Common/TagMaps/ActorTags.cpp",
            'ACTOR_DEFAULT_EFFECT_CLOUD_EFFECTGROUP = "Soft Light";')
        put(self.root, "src/X/Client/SNOPreload.cpp",
            '{ EFFECTGROUP_SNO, "soft light", SNO_NONE },\n'
            '{ ACTOR_SNO, "Plain actor", SNO_NONE },\n'
            '{ ACTOR_SNO, "New Friend", SNO_NONE },\n'
            '{ POWER_SNO, "Not Present", SNO_NONE },\n')
        self.groups = {4: ["globals"], 2: ["TestBeam"], 1: ["Plain actor", "New Friend", "p6_necro_male"],
                       3: ["Soft Light"]}
        self.paths = ["globals/globals.glo", "power/TestBeam.pow", "actor/Plain actor.acr",
                      "actor/New Friend.acr", "actor/p6_necro_male.acr", "effectgroup/Soft Light.efg"]

    def test_desktop_rules_and_gates(self):
        data = toc(self.groups)
        with self.assertRaisesRegex(sno.IncompleteSNO, "1 not in input under known spellings.*SPRITE_DEFAULT"):
            sno.generate(self.root, data)
        output = sno.generate(self.root, data, allow_partial=True)
        self.assertIn("4/6 fixed slots, 1 excluded", output)
        self.assertIn("1 unresolved, 2 typed extras", output)
        self.assertIn("GLOBALSNO_SHADER_SPRITE_DEFAULT: absent", output)
        self.assertIn("GLOBALSNO_UNK_2, ACTOR_SNO", output)
        self.assertIn("GLOBALSNO_SHADER_UNUSED_PS3: excluded", output)
        self.assertIn('GLOBALSNO_ACTOR_FRONTEND_NECROMANCER_MALE, ACTOR_SNO, "p6_necro_male"', output)
        self.assertLess(output.index('nExtrasIndex, EFFECTGROUP_SNO'), output.index('nExtrasIndex, ACTOR_SNO'))
        paths = self.paths + ["actor/TestBeam.pow", "actor/child/Fake.acr", "untyped/TestBeam.pow"]
        by_name = sno.generate_from_catalog(self.root, paths)
        self.assertEqual(by_name.splitlines()[1:], output.splitlines()[1:])
        self.assertEqual(by_name, sno.generate_from_catalog(self.root, reversed(paths)))
        with self.assertRaisesRegex(sno.IncompleteSNO, "membership"):
            sno.generate_from_catalog(self.root, paths, allow_partial=False)
        complete = sno.generate(self.root, toc({**self.groups, 5: ["Sprite_Default"]}))
        self.assertIn("0 unresolved", complete)
        substituted = sno.generate(self.root, toc({**self.groups, 5: ["Sprite_Transparent"]}))
        self.assertIn("Desktop substitute: standard transparent sprite shader", substituted)

    def test_optional_absence_is_not_a_blanket_pass(self):
        extra = 'GLOBALSNO_EFFECTGROUP_VACUUM_PICKUP = 6, // group 3 "Vacuum Pickup"'
        put(self.root, "src/X/Common/GlobalSNO.h",
            self.slot_rows.replace("NUM_GLOBAL_SNOS = 6", extra + "\nNUM_GLOBAL_SNOS = 7"))
        entries = {**self.groups, 5: ["Sprite_Default"]}
        output = sno.generate(self.root, toc(entries))
        self.assertIn("0 unresolved", output)
        self.assertIn("1 optional omission", output)
        self.assertIn("GLOBALSNO_EFFECTGROUP_VACUUM_PICKUP: optional omission", output)
        output = sno.generate(self.root, toc({**entries, 3: ["Soft Light", "vacuum_pickup"]}))
        self.assertIn("0 optional omissions", output)
        self.assertIn('GLOBALSNO_EFFECTGROUP_VACUUM_PICKUP, EFFECTGROUP_SNO, "vacuum_pickup"', output)
        with self.assertRaisesRegex(sno.IncompleteSNO, "1 ambiguous"):
            sno.generate(self.root, toc({**entries, 3: ["vacuum_pickup", "vacuum-pickup"]}))

    @unittest.skipUnless(shutil.which("c++"), "requires C++ compiler")
    def test_generated_calls_execute_with_two_console_masks_and_dense_extras(self):
        inc = sno.generate(self.root, toc(self.groups), allow_partial=True)
        put(self.root, "registration.inc", inc)
        code = """
#include <cassert>
#include <set>
using int32=int;
enum { SIGMAPLATFORM_PS4 = 3, SIGMAPLATFORM_NX64 = 4, BUCKET_MAIN = 0,
 GLOBALSNO_FLAG_DO_NOT_PRELOAD_BIT = 0, GLOBALSNO_FLAG_DO_NOT_TRAVERSE_IN_COMMON_CPK_BIT = 1,
 GLOBALSNO_FLAG_DO_NOT_TRAVERSE_IN_ACT_CPK_SPLIT_BIT = 2 };
enum {
""" + self.group_rows + "\n};\nenum {\n" + self.slot_rows + """
};
int platform; std::set<int> filled;
bool sLookupSNO(int mask, int, int slot, int type, const char*, int flags){
  if (!(mask & (1 << platform))) return false;
  assert(filled.insert(slot).second);
  assert((flags & 6) == 6);
  if (slot < NUM_GLOBAL_SNOS) assert(bool(flags & 1) == (type != GLOBAL_SNO));
  else assert(!(flags & 1));
  return true;
}
int run(){
#include "registration.inc"
 return nExtrasIndex;
}
int main(){
  for (int p : {0, 3, 4}){
    platform=p; filled.clear(); int end=run();
    if (!p) {assert(filled.empty()); assert(end == NUM_GLOBAL_SNOS);}
    else {const std::set<int> expected={0,1,2,4,6,7}; assert(filled == expected); assert(end == 8);}
  }
}
"""
        put(self.root, "probe.cpp", code)
        subprocess.run(["c++", "-std=c++17", "probe.cpp", "-o", "probe"], cwd=self.root, check=True)
        subprocess.run([str(self.root / "probe")], cwd=self.root, check=True)


if __name__ == "__main__":
    unittest.main()
