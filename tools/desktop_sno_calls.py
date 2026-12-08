# SPDX-License-Identifier: MIT
"""Build the desktop global-SNO registration list from typed names, not code addresses.

Supply a loose PS4 CoreTOC.dat. The optional catalog preview consumes *names* from
plaintext archive directories; membership in a directory does not guarantee CoreTOC
registered that name. Nothing here opens an archive, executable or generated include.

GlobalSNO.h assigns slots, NOT filenames. Only join names within an identified group;
keep absent, unknown or ambiguous slots at GlobalSNOListRefresh's built-in SNO_NONE.
These holes are useful in a preview but must not pass the normal bootstrap.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
import re
import struct


class IncompleteSNO(ValueError):
    pass


def read_toc(data: bytes, n: int = 70):
    """Read SNOTOC::ReadTOC layout. All offsets are relative to their own group or table."""
    header = 12 * n + 4
    if len(data) < header:
        raise ValueError("CoreTOC header truncated")
    counts = struct.unpack_from(f"<{n}I", data)
    starts = (*struct.unpack_from(f"<{n}I", data, n * 4), len(data) - header)
    if starts[0] or any(a > b for a, b in zip(starts, starts[1:])):
        raise ValueError("CoreTOC group offsets invalid")
    for group, count in enumerate(counts):
        base = header + starts[group]
        end = header + starts[group + 1]
        pool = base + count * 12
        if pool > end:
            raise ValueError(f"CoreTOC truncated group {group}")
        for i in range(count):
            row_group, _, name_off = struct.unpack_from("<III", data, base + i * 12)
            start = pool + name_off
            if row_group != group or start >= end:
                raise ValueError(f"CoreTOC invalid record in group {group}")
            stop = data.find(b"\0", start, end)
            if stop < 0:
                raise ValueError(f"CoreTOC unterminated name in group {group}")
            if stop > start:
                yield group, data[start:stop].decode("latin1")


@dataclass(frozen=True)
class Slot:
    symbol: str
    index: int
    hint_group: int | None = None
    hint_name: str | None = None


def read_slots(text):
    size = int(re.search(r'\bNUM_GLOBAL_SNOS\s*=\s*(\d+)', text)[1])
    slots = []
    for symbol, raw, comment in re.findall(r'^\s*(GLOBALSNO_\w+)\s*=\s*(\d+)\s*,([^\n]*)', text, re.M):
        if symbol.startswith("GLOBALSNO_FLAG_"):
            continue
        # Some new enum entries have a typed 2.7.7 name documented in the tracked header.
        hint = re.search(r'\bgroup\s+(\d+)\s+"([^"]+)"', comment)
        slots.append(Slot(symbol, int(raw), int(hint[1]) if hint else None, hint[2] if hint else None))
    slots.sort(key=lambda slot: slot.index)
    if [s.index for s in slots] != list(range(size)):
        raise ValueError("GlobalSNO.h slot numbering is missing, duplicated or out of range")
    return slots


def group_names(root):
    text = (root / "src/X/Common/SNO/SNOFiles.h").read_text()
    # SNOFiles.h contains unrelated flag enums with names ending in _SNO.
    # Reading all integer declarations can overwrite a real group (e.g. AISTATE).
    block = re.search(r'\bSNOGROUP_NONE\s*=\s*-1\s*,([^}]+?)\bMAX_SNO_GROUPS\s*=\s*(\d+)', text, re.S)
    if not block:
        raise ValueError("SNOFiles.h group enumeration missing")
    pairs = re.findall(r'^\s*([A-Z][A-Z_0-9]*_SNO)\s*=\s*(\d+),', block[1], re.M)
    groups = {int(i): name for name, i in pairs}
    if not groups or len(groups) != len(pairs) or max(groups) >= int(block[2]):
        raise ValueError("invalid SNO group enumeration")
    return groups


def from_catalog(root, group_by_id, lines):
    """Accept only top-level <typed group>/<name>.<that group's extension>, never child payloads."""
    src = (root / "src/X/Common/SNO/SNOFiles.cpp").read_text()
    match = re.search(r'cgszSNOExtensions\[(\d+)\]\s*=\s*\{([^}]+)\}', src)
    if not match:
        raise ValueError("SNO filename extensions missing")
    extensions = re.findall(r'"([^"]*)"', match[2])
    if len(extensions) != int(match[1]):
        raise ValueError("SNO filename extensions incomplete")
    dir_alias = {"ANIMATION": "anim", "ANIMATION2D": "anim2d", "TEXTURE": "textures",
                 "SHADER": "shaders", "WORLD": "worlds", "GLOBAL": "globals",
                 "SHAKE": "shakes", "VIBRATION": "vibrations", "HERO": "hero"}
    directories = {dir_alias.get(g[:-4], g[:-4].replace("_", "").lower()): (i, extensions[i])
                   for i, g in group_by_id.items()}
    for path in lines:
        bits = path.strip().replace("\\", "/").split("/")
        if len(bits) != 2 or "." not in bits[1]:
            continue
        folder, (stem, _, ext) = bits[0].casefold(), bits[1].rpartition(".")
        if folder in directories and stem and "." + ext.lower() == directories[folder][1]:
            yield directories[folder][0], stem


def normal(s):
    # Case and the separators used in enum spellings are the only generic equivalences.
    return re.sub(r'[ _-]+', '', s).casefold()


class Catalog:
    def __init__(self, entries, groups):
        self.groups = groups
        self.names = defaultdict(dict)
        self.variants = defaultdict(set)
        for i, name in entries:
            if i not in groups:
                continue
            if any(ord(c) < 32 or c in "/\\" for c in name):
                raise ValueError("invalid character in SNO basename")
            g, lower = groups[i], name.casefold()
            previous = self.names[g].get(lower)
            if previous is not None and previous != name:
                # Distinct records cannot be chosen by differing only in case.
                raise ValueError(f"case-ambiguous SNO name in {g}: {name}")
            self.names[g][lower] = name
            self.variants[g, normal(name)].add(name)
            # Expansion/patch prefixes only when the remaining spelling is unique.
            unversioned = re.sub(r'^(?:x1|p[0-9]+|v[0-9]+)[_ ]', '', name, flags=re.I)
            if unversioned != name:
                self.variants[g, "version:" + normal(unversioned)].add(name)

    def match(self, group, candidates, allow_version=False):
        # Earlier candidate sets may have semantic priority; ambiguous sets fail closed.
        for candidate in candidates:
            direct = self.names[group].get(candidate.casefold())
            if direct is not None:
                return direct, "exact"
            found = self.variants.get((group, normal(candidate)), set())
            if len(found) > 1:
                return None, "ambiguous"
            if found:
                return next(iter(found)), "normalized"
        if allow_version:
            found = set().union(*(self.variants.get((group, "version:" + normal(c)), ()) for c in candidates))
            if len(found) > 1:
                return None, "ambiguous"
            if found:
                return next(iter(found)), "version spelling"
        return None, "absent"


# Spelling families, not a registration table from any console. Names must exist
# in the input even for an authored alias. Treat no other group as a fallback.
GROUP_TOKENS = {
    "EFFECT_GROUP": "EFFECTGROUP", "CONVERSATION_LIST": "CONVERSATIONLIST",
    "TEXURE": "TEXTURE", "POWERS": "POWER", "GB": "GAMEBALANCE",
    "ANIM2D": "ANIMATION2D", "DUNGEON_FINDER_ENGINE": "DUNGEONFINDER",
}
# Authored roles for desktop boot and ordinary play. Each name must also appear
# in its typed group in the input; a role is never a registration by numeric ID.
ROLE_ALIASES = {
    # Roles whose role label also fits a different typed name in the catalog. The
    # console client registers these spellings for its fixed slots (PS4 included);
    # the near-miss spellings are other assets with other behaviour (NSD3Recomp issue 144:
    # G_Gold_Pickup is a falling 2.25x particle, not the floating pickup text).
    "PARTICLE_GOLD_PICKUP": ("PARTICLE", "G_GoldPickup"),
    "SHADER_FULLSCREEN_DISTORTION": ("SHADER", "Particle_Fullscreen_Distortion_AM4x"),
    "ACTOR_CONSOLE_BNET_HERO_WAYPOINT": ("ACTOR", "Battlenet_Waypoint_Muted"),
    "ACTOR_CONSOLE_BNET_HERO_WAYPOINT_HC": ("ACTOR", "Battlenet_Waypoint_HC_Muted"),
    "OBSERVER_CONSOLE_SEASON_JOURNEY_PENNANT": ("OBSERVER", "Battlenet_SeasonJourney_Pennant_Observer"),
    "OBSERVER_CONSOLE_SEASON_JOURNEY_WINGS": ("OBSERVER", "Battlenet_SeasonJourney_Wings_Observer"),
    # Boss fixed slots name the loot-dropping monster variants.
    "MONSTER_MALTHAEL": ("MONSTER", "X1_Malthael_Boss_Loot"),
    "MONSTER_GREED": ("MONSTER", "p1_Greed_Boss_Loot"),
    "MONSTER_ADRIA": ("MONSTER", "X1_Adria_Boss"),
    "TREASURECLASS_BOUNTY_REWARD_ACT_1": ("TREASURECLASS", "X1_BountyRewardA1"),
    "TREASURECLASS_BOUNTY_REWARD_ACT_2": ("TREASURECLASS", "X1_BountyRewardA2"),
    "TREASURECLASS_BOUNTY_REWARD_ACT_3": ("TREASURECLASS", "X1_BountyRewardA3"),
    "TREASURECLASS_BOUNTY_REWARD_ACT_4": ("TREASURECLASS", "X1_BountyRewardA4"),
    "TREASURECLASS_BOUNTY_REWARD_ACT_5": ("TREASURECLASS", "X1_BountyRewardA5"),
    # Menu display-list, lighting and input cues. Hero select/create spawn the
    # background as an Actor; the light and irradiance are separate resources.
    "ACTOR_CONSOLE_MENU_FILAGREE": ("ACTOR", "UI_characterSelect_BackgroundFX"),
    "LIGHT_3DCHARACTER": ("LIGHT", "Battlenet_FriendInfoPanel_Light"),
    "LIGHT_3DCHARACTER_RETRO": ("LIGHT", "Battlenet_FriendInfoPanel_Light_retro"),
    "RACTOR_HARDCORE_IRRADIANCE_TEXTURE": ("TEXTURE", "BattleNet_MainScreen_Irradiance_HC"),
    "BANNER_TINT_RAMP": ("TEXTURE", "Banner_Dye_Master"),
    "PLAYER_BANNER_DIFFUSE_SHADER": ("SHADER", "banner"),
    "SHADER_TRI_OVERLAY": ("SHADER", "mesh_overlay"),
    "MUSIC_SPLASHSCREEN": ("MUSIC", "music_titlescreen"),
    "OBSERVER_START_WORLD": ("OBSERVER", "SplashScreen"),
    "SOUND_CONFIRMATION_OPEN": ("SOUND", "UI_popup_warning"),
    "SOUND_CONSOLE_TOGGLE_STATS": ("SOUND", "x1_console_ui_mystic_transmogStats_click"),
    "SOUND_CALLOUT_CONSOLE_REPORT_INTRO": ("SOUND", "x1_soundGroup_console_massacreLevel_whooshOn"),
    "SOUND_CALLOUT_CONSOLE_REPORT_OUTRO": ("SOUND", "x1_soundGroup_console_massacreLevel_whooshOff"),
    # Use the interaction glyph effects from the selected PS4 asset profile;
    # these are effects, not the UI's texture or controller binding tables.
    "EFFECT_GROUP_INTERACT_ICON": ("EFFECTGROUP", "console_Button_PS3_X"),
    "EFFECT_GROUP_INTERACT_ICON_ALT": ("EFFECTGROUP", "console_Button_PS3_O"),
    "EFFECTGROUP_QUEST_GIZMO": ("EFFECTGROUP", "actor_storyTrigger"),
    "EFFECTGROUP_QUEST_COMPLETED": ("EFFECTGROUP", "Player_completedQuest"),
    "BLOODSHARD_VENDOR": ("ACTOR", "X1_RandomItemNPC"),
    # RActors plays the pickup on receipt; ActorInventory uses the attractor
    # while collecting. These effects are distinct, just as with Rift orbs.
    "EFFECT_GROUP_PICKUP_BLOODSHARD": ("EFFECTGROUP", "BloodShard_pickup_Bloop"),
    "EFFECT_GROUP_PICKUP_BLOODSHARD_ATTRACTOR": ("EFFECTGROUP", "BloodShard_pickup"),
    "POWERS_WIZARD_TORNADO": ("POWER", "Wizard_EnergyTwister"),
    "LEVELAREA_WEEPING_HOLLOW": ("LEVELAREA", "A1_trOut_TristramWilderness"),
    # Marker models and summoned proxies instantiate actors. Do not bind a
    # same-named Monster or Particle definition for these slots.
    "MARKER_ACTOR_MINIMAP": ("ACTOR", "minimapMarker_model"),
    "MARKER_ACTOR_PARTICLE": ("ACTOR", "Particle_emitter"),
    "MONSTER_FALLEN_GRUNT": ("ACTOR", "FallenGrunt_A"),
    "MONSTER_POWER_PROXY_SEEKER": ("ACTOR", "Power_Proxy_Seeker"),
    # Siegebreaker's grab immediately swaps the summoned Mirror Image for
    # the victim's actor/model. PS4 lacks the neutral prototype; start with
    # the regular male Mirror Image Actor, never the same-named Monster.
    "MONSTER_WIZARD_MIRROR_IMAGE": ("ACTOR", "Wizard_MirrorImage_Male"),
    "MONSTER_TRIUNE_SUMMONER_CLONE": ("ACTOR", "TriuneSummonerClone"),
    "MONSTER_ZOMBIE_GHOULSPAWN": ("ACTOR", "Zombie_GhoulSpawn"),
    "EFFECTGROUP_REINCARNATION_BUFF": ("PARTICLE", "master_enhancedDamage_fxSwitch"),
    "HORADRIC_CACHE": ("ACTOR", "HoradricCacheA1"),
    # Typed UI roles whose labels do not match the underlying asset family.
    "MUSIC_RETRO": ("MUSIC", "Music_P43_Tristram_Ext_01"),
    "TEXTURE_SAVING_ICON": ("TEXTURE", "UI_d3RoS_Icon_512_Black"),
    "TEXTURE_SAVING_BACKGROUND": ("TEXTURE", "UI_BattleNetLoadingScreen_RoSArrow"),
    "TEXTURE_COLORBLIND_ICON_BACKGROUND": ("TEXTURE", "ConsoleMarkerDot"),
    "TEXTURE_CONV_DLG_MIDDLE": ("TEXTURE", "TopMenuTile_Middle"),
    "TEXTURE_FOLLOWER_MIDDLE": ("TEXTURE", "FollowerSwap_Tile_Middle"),
    "TEXTURE_BANNER_NAMEPLATE_SHAPE": ("TEXTURE", "Banner_Nameplate_Shape_01"),
    # CPlayer uses an independent blank pattern for nameplates. PS4 has
    # the blank banner pattern without the original _main variant.
    "TEXTURE_BANNER_NAMEPLATE_PATTERN": ("TEXTURE", "Banner_Basic_Pattern_Empty"),
    "OBSERVER_BATTLENET_MAINSCREEN_BLIZZCON": ("OBSERVER", "BattleNet_MainScreen_Demo_Observer"),
    "PLAYER_TITLES": ("STRINGLIST", "PlayerTitles"),
    # The generic emitter is an Actor; the Tyrael hub dialogue entry is
    # a list, not a single conversation asset.
    "HOLODECK_PARTICLE_EMITTER": ("ACTOR", "Particle_emitter"),
    "SUCCUBUS_ROPE": ("ROPE", "Succubus_Stun_NPC"),
    "CONVERSATION_LIST_TYRAEL_ACT3": ("CONVERSATIONLIST", "x1_AdventureMode_Tyrael_A3"),
    "GLOBALS": ("GLOBAL", "globals"),
    "GB_EXPERIENCE": ("GAMEBALANCE", "ExperienceTable"),
    "GB_EXPERIENCE_ALT": ("GAMEBALANCE", "ExperienceTableAlt"),
    "GB_MONSTER_LEVEL": ("GAMEBALANCE", "MonsterLevels"),
    "GB_ENCHANT_ITEM_USE_COUNT_COST_SCALARS": ("GAMEBALANCE", "x1_EnchantItemAffixUseCountCostScalars"),
    "FLAT_NORMALMAP_TEXTURE": ("TEXTURE", "flat_nm"),
    "SCENE_FADE_ZPASS": ("SHADER", "scene_fade_zpass"),
    "OBSERVER_DEFAULT": ("OBSERVER", "observer"),
    "OBSERVER_CONSOLE_DEFAULT": ("OBSERVER", "ConsoleObserver"),
    "OBSERVER_ZOOMED": ("OBSERVER", "zoom"),
    "OBSERVER_CONSOLE_ZOOMED": ("OBSERVER", "Console_zoom"),
    "OBSERVER_CONSOLE_RETRO": ("OBSERVER", "ConsoleObserverRetro"),
    "CONSOLE_EVADE": ("POWER", "Console_Prototype_Evade"),
    "CONSOLE_WARP": ("POWER", "Console_Teleport"),
    # The PS4 normal and X1 globe actors each name their own power in
    # TAG_ACTOR_POWERUP_POWER. Power_ItemUse checks the X1 buff separately.
    "POWERS_NEPHALEM_GLORY": ("POWER", "Console_PowerGlobe"),
    "POWERS_NEPHALEM_GLORY_X1": ("POWER", "Console_PowerGlobe_v2_x1"),
    # Client StringListFetch callers use decorated H2OLayout: and Errors:
    # labels for the same UI and game-error families as these global slots.
    "STRINGLIST_UILAYOUT": ("STRINGLIST", "H2OLayout"),
    "STRINGLIST_GAME_ERRORS": ("STRINGLIST", "Errors"),
    "STRINGLIST_ITEM_TYPES": ("STRINGLIST", "ItemTypeNames"),
    "STRINGLIST_LEVEL_AREAS": ("STRINGLIST", "LevelAreaNames"),
    "STRINGLIST_MONSTER_AFFIXES": ("STRINGLIST", "MonsterAffixNames"),
    "STRINGLIST_BUFFS": ("STRINGLIST", "BuffTooltips"),
    "BOSS_STRINGLIST": ("STRINGLIST", "Boss_Strings"),
    "QUEST_DUNGEONFINDER": ("QUEST", "x1_LR_DungeonFinder"),
    "DUNGEON_FINDER_ENGINE": ("DUNGEONFINDER", "X1_DungeonFinderEngine"),
    "DUNGEON_FINDER_ENGINE_BLIZZCON": ("DUNGEONFINDER", "DungeonFinderEngine_Blizzcon2017"),
    "DUNGEON_FINDER_ENGINE_TIERED": ("DUNGEONFINDER", "X1_DungeonFinderEngine_GreaterRift"),
    # SpellEffect.cpp spawns the wall as an actor; ActorCommonCollision
    # compares against ActorCommonData::snoActor.
    "MONSTER_WALLER_MODEL": ("ACTOR", "MonsterAffix_Waller_Model"),
    # Representative console cues for distinct interaction roles. Do not
    # substitute the PC panel effects when the desktop has a console cue.
    "SOUND_SELECT_GENERIC": ("SOUND", "UI_Console_Generic_Select"),
    "SOUND_CLICK_GENERIC": ("SOUND", "UI_Console_ButtonClick_Generic"),
    "SOUND_GENERIC_FOCUS_SWITCH": ("SOUND", "UI_Console_Mouseover_Light"),
    "SOUND_GENERIC_MENU_CLICK": ("SOUND", "UI_Console_Mainmenu_Click"),
    "SOUND_SKILLS_SELECT_SLOT": ("SOUND", "UI_Console_Skill_TypeSelect"),
    "SOUND_FOCUS_BACK": ("SOUND", "UI_Console_FocusBack"),
    "SOUND_PICKUP": ("SOUND", "UI_Pickup_Generic"),
    "SOUND_SALVAGE_OPERATE": ("SOUND", "UI_Salvage"),
    "SOUND_ACHIEVEMENT_FANFARE": ("SOUND", "UI_AchieveFanfare"),
    "SOUND_CRAFT": ("SOUND", "UI_Panel_Crafting_CraftItem"),
    "SOUND_TRAIN": ("SOUND", "UI_Panel_Crafting_Train"),
    "SOUND_ITEM_COMPLETE": ("SOUND", "UI_Panel_Crafting_ItemComplete"),
    "SOUND_LORE_LISTEN": ("SOUND", "UI_Panel_QuestsAndLore_Journal_Listen"),
    "SOUND_LORE_STOP": ("SOUND", "UI_Panel_QuestsAndLore_Journal_Stop"),
    "SOUND_TUTORIAL_PLAYED": ("SOUND", "UI_TutorialPopup"),
    "SOUND_KEY_BOUND": ("SOUND", "UI_Key_Binded"),
    "SOUND_STASH_BUY_SLOTS": ("SOUND", "UI_Stash_BuySlots"),
    # Script/power data retain the Axe label even for built-in console interactions.
    "POWERS_OPERATE_GIZMO": ("POWER", "Axe_Operate_Gizmo"),
    "POWERS_OPERATE_NPC": ("POWER", "Axe_Operate_NPC"),
    "POWERS_BARBARIAN_FURY": ("POWER", "Trait_Barbarian_Fury"),
    "POWERS_ALT_LEVELUP": ("POWER", "G_LevelUp_AA"),
    "POWERS_ANNIVERSARY_XPMF": ("POWER", "Anniversary_Buff_ExpMF"),
    "POWERS_COMMUNITY_EVENT_XPMF": ("POWER", "Community_Event_Buff_ExpMF"),
    "POWERS_INVULNERABLE_BUFF": ("POWER", "Generic_SetInvulnerable"),
    "POWERS_CANNOT_BE_ADDED_TO_AI_TARGET_LIST_BUFF": ("POWER", "Generic_SetCannotBeAddedToAITargetList"),
    "POWERS_TAKES_NO_DAMAGE_BUFF": ("POWER", "Generic_SetTakesNoDamage"),
    "TEXTURE_TUTORIAL_MIDDLE": ("TEXTURE", "TutorialTooltip_Middle"),
    "TEXURE_MARKER_DEST_ICON": ("TEXTURE", "MapIconMarkerDestination"),
    "RACTOR_NEUTRAL_IRRADIANCE_TEXTURE": ("TEXTURE", "Neutral_Unlit_Irradiance"),
    "RING_IRRADIANCE_TEXTURE": ("TEXTURE", "Irradiance_RingHUD"),
    "MINIMAP_SHADERMAP_MARKER": ("SHADERMAP", "Minimap_Marker"),
    # UIMinimap branches explicitly on the round-rendering flag.
    "MINIMAP_TEXTURE_SIDEBAR_MASK": ("TEXTURE", "Minimap_Mask_Sidebar"),
    "MINIMAP_TEXTURE_SIDEBAR_MASK_ROUND": ("TEXTURE", "Minimap_Mask_Sidebar_Round"),
    # The server validates this slot against the declared available skill kits.
    "CONSOLE_UTILITY_KIT": ("SKILLKIT", "ConsoleUtility"),
    # WorldDefinition's blank environment and GfxShader's projected terrain
    # consume these typed default textures and shaders.
    "SUBOBJECT_IRRADIANCE_TEXTURE": ("TEXTURE", "Irradiance"),
    "SUBOBJECT_VIGNETTE_TEXTURE": ("TEXTURE", "Vignette"),
    "SUBOBJECT_PROJECTED_LAYER_SHADERMAP": ("SHADERMAP", "Projected_Layer_PMA"),
    "GEOMETRIC_SHAPES_NORMALMAP_TEXTURE": ("TEXTURE", "Geometric_Shapes_NM"),
    # GfxShader's SHADERTEX_DYE_TINT_RAMP is distinct from the banner lookup.
    "DYE_TINT_RAMP": ("TEXTURE", "Dye_Ramp"),
    "RACTOR_DEAD_IRRADIANCE_TEXTURE": ("TEXTURE", "Dead_Irradiance"),
    "OPAQUE_BLACK_TEXTURE": ("TEXTURE", "Black"),
    "OPAQUE_GRAY_TEXTURE": ("TEXTURE", "Crayons_Grey"),
    "DEFAULT_HERO_LOOKS_APPEARANCE": ("APPEARANCE", "Default_Character_Looks"),
    "DEFAULT_NECRO_REVIVE_APPEARANCE": ("APPEARANCE", "p6_Necro_Revive_Default"),
    "SCENE_SELECTED_SHADER": ("SHADER", "Scene_Edit_Selected"),
    "POSTFX_DEBUG_SIM_COLORBLIND_SHADER": ("SHADER", "postfx colorblind sim"),
    # DRM_GRAYSCALE uses the standalone desaturation pass, not gray tonemap.
    "POSTFX_GRAYSCALE_SHADER": ("SHADER", "v11 PostFX Desaturate"),
    "POSTFX_DEBUG_DALTONIZE_COLORBLIND_SHADER": ("SHADER", "postfx colorblind daltonize"),
    "POSTFX_FSAA_FXAA_AMD_SHADER": ("SHADER", "postfx fsaa amd fxaa"),
    "POSTFX_VSM_CONSOLE_PPC_SHADER": ("SHADER", "vsm filter_con_ppc"),
    "HORADRIC_CACHE_BONUS": ("ACTOR", "HoradricCacheBonusAct"),
    # Despite the POWERS prefix, SpellEffect supplies this as snoExplosionActor
    # to PowerAPI_DoExplosion while destroying a door.
    "POWERS_BRICKHOUSE_EXPLOSION": ("ACTOR", "Brickhouse_SmashDoor"),
    # Both Hooded Nightmare slots are effects, not the same-named power.
    "HOODEDNIGHTMARE_LIGHNING_IMPACT": ("EFFECTGROUP", "HoodedNightmare_LightningAtk_Impact"),
    "HOODEDNIGHTMARE_CURSES": ("EFFECTGROUP", "HoodedNightmare_Curse_Cast_Bolt"),
    "SEASON_CACHE": ("ACTOR", "SeasonCache"),
    "HORADRIC_CACHE_GREATER": ("ACTOR", "GreaterHoradricCache"),
    "CHALLENGE_RIFTS_REWARD_TREASURE_CLASS": ("TREASURECLASS", "ChallengeRiftTreasure"),
    "CHALLENGE_RIFTS_REWARD_BAG": ("ACTOR", "ChallengeRiftCache"),
    "ZK_CUBE_INTRO_CONVERSATION": ("CONVERSATION", "p3_ZoltunKulle_Intro"),
    "END_GAME_CONVERSATION_VANILLA": ("CONVERSATION", "Heaven_AurielTyrael_End"),
    "END_GAME_CONVERSATION_X1": ("CONVERSATION", "X1_Fortress_MalthaelDead"),
    # Unlike Uber_Portal0–2, Portal3's actor boss-encounter tag is Uber_Diablo.
    # Its BossEncounterDefinition.arrWorlds names the separate Diablo arena.
    "UBER_BOSS_WORLD_04": ("WORLD", "A4dun_Uber_Diablo_ShadowRealm_01"),
    "SUBOBJECT_LIGHTMAP_TEXTURE": ("TEXTURE", "Default_Lightmap"),
    "SUBOBJECT_PMA_MASK_TEXTURE": ("TEXTURE", "Default_PMA_Mask"),
    # Redraw passes bind alpha/shadow and PMA masks separately.
    "SUBOBJECT_SHADOW_MAP_MASK": ("TEXTURE", "Shadow_Mask"),
    "SUBOBJECT_PROJECTED_LAYER_SHADER": ("SHADER", "Projected_Layer_PMA"),
    "SUBOBJECT_PROJECTED_LAYER__ALTERNATE_SHADER": ("SHADER", "Projected_Layer_PMA_Alternate"),
    "MARKER_ACTOR_CAMERA": ("ACTOR", "MarkerLocation_Camera"),
    "MARKER_ACTOR_CHEST": ("ACTOR", "MarkerLocation_BossChest"),
    "EFFECTGROUP_QUEST_MOB": ("EFFECTGROUP", "Actor_QuestMob_Indicator"),
    "EFFECT_GROUP_RESURRECTION": ("EFFECTGROUP", "Actor_Resurrection_Buff"),
    "EFFECT_GROUP_LOW_HEALTH": ("EFFECTGROUP", "Actor_LowHealth"),
    "TUTORIAL_FIRST_PASSIVE": ("TUTORIAL", "NewPassiveSlotAvailable"),
    "TUTORIAL_FIRST_ACTIVE": ("TUTORIAL", "NewActiveSkillAvailable"),
    "TUTORIAL_FIRST_ITEM": ("TUTORIAL", "NewItem"),
    "TUTORIAL_FIRST_MAGIC_ITEM": ("TUTORIAL", "NewMagicItem"),
    "TUTORIAL_EQUIP_ITEM": ("TUTORIAL", "EquipNewItem"),
    "TUTORIAL_EQUIP_MAGIC_ITEM": ("TUTORIAL", "EquipNewMagicItem"),
    "TUTORIAL_CRAFTING_MATS": ("TUTORIAL", "NewCraftingMats"),
    "TUTORIAL_SKILLS_CHANGE": ("TUTORIAL", "HowToChangeAnActiveSkill"),
    "TUTORIAL_PASSIVE_SKILL_READY": ("TUTORIAL", "PassiveSkillEnabled"),
    "TUTORIAL_HOTBAR_SKILL_READY": ("TUTORIAL", "ActiveSkillReady"),
}
# Asset spelling dialects for the localized UI and tutorial roles. These are
# names, not IDs; Catalog.match still requires each typed file to exist.
LOCALIZED_ROLE_NAMES = {
    "STRINGLIST": {
        "BNET_TOASTS": "Bnet_Toast",
        "BNET_BNETSTORE": "Bnet_Store",
        "BNET_BNETSTORE_ITEMDESCRIPTIONS": "BnetStore_ItemDescriptions",
        "BNET_CONTEXTMENU": "Bnet_ContextMenus",
        "BNET_PUBLIC_MATCHMAKING": "Bnet_Matchmaking",
        "CREDITS": "CreditsConsole",
        "CREDITS_X1": "X1_CreditsUI",
        "CREDITS_X1_CONSOLE": "X1_CreditsConsole",
        "CREDITS_2017_CONSOLE": "2017_CreditsConsole",
        "CREDITS_ETERNAL_CONSOLE": "Eternal_CreditsConsole",
        "MAIL_UI": "Mail",
        "LOADSCREEN_TIPS_PVP": "PvPLoadscreenTips",
        "CONSOLE_PARAGON_UI": "X1_ConsoleParagon",
    },
    "TUTORIAL": {
        # Enchanting uses separate property-list, confirm, and repeat tutorials.
        "HEARTH_UNLOCKED": "StoneOfRecallCollected",
        "ENCHANT_ITEM_AFFIX_LIST": "X1_EnchantHelpProperty",
        "ENCHANT_ITEM_BUTTON": "X1_EnchantHelpPay",
        "ENCHANT_ITEM_REPLACE": "X1_EnchantPropertyRepeat",
        "MINIMAP_PING": "MinimapQuestMarker",
        "CLICK_TO_MOVE": "LeftClickToMove",
        "PASSIVE_SKILLS": "PassiveSkillList",
        "CRAFTING": "CraftItems",
        "TRAINING": "TrainArtisan",
        "REPAIRS": "RepairItems",
        "SELL": "SellItem",
        "DUAL_WIELD": "DualWielding",
        "HIRELING_TRAINING": "FollowerTraining",
        "EQUIP_HIRELING": "FollowerItems",
        "MAP": "FullScreenMap",
        "INVENTORY_NEAR_FULL": "Inventory",
        "ACQUIRED_DYE": "DyeCollected",
        "UNIDENTIFIED_ITEM_ACQUIRED": "ItemIdentify",
        "ALT_LEVEL_BUTTON": "ParagonButton",
        "ALT_LEVEL": "X1_Paragon",
        "ALT_LEVEL_INVENTORY": "X1_ParagonUI",
        "RESOURCE_ARCANE": "Resource_ArcanePower",
        "EVENT_QUEUE": "ItemEventQueue",
        "FAST_EQUIP": "QuickEquipScroll",
        "LEVEL2_SKILL_UNLOCK": "Lvl2SkillUnlock",
        "LEVEL3_SKILL_UNLOCK": "Lvl3SkillUnlock",
        "BANNER": "BannersEncountered",
        "HEALTHPOTIONUSE": "HealthPotionsUse",
        "OPEN_WORLD_QUEST_OBJECTIVE": "Bounty",
        "OPEN_WORLD_QUEST_COMPLETE": "BountyComplete",
        "LOOT_RUN_KEY_ENTRY": "X1_RiftKeyEntry",
        "TIERED_LOOT_RUN_KEY_INVENTORY": "X1_GreaterRiftKeystoneInventory",
        "TIERED_LOOT_RUN_KEY_ENTRY": "X1_GreaterRiftKeyEntry",
        "TIERED_LOOT_RUN_INVENTORY_LOCKED": "X1_GreaterRift_Inventory_Locked",
        "TIERED_LOOT_RUN_TIMER": "X1_GreaterRiftTimer",
        "TIERED_LOOT_RUN_EMPOWER": "EmpoweredRift",
        "IDENTIFY_ALL": "ItemIdentifyAll",
        "DIFFICULTY_LOWERING": "X1_LowerDifficulty",
        "GAME_SETTINGS": "X1_BnetGameSettings",
        "COMMUNITY": "X1_Communities",
        "CURRENCY": "X1_Bloodshard",
        "CURRENCY_INVENTORY": "X1_BloodshardInventory",
        "CRAFTINGMATS": "X1_SpecialCraftingMats",
        "NEW_HEALTH_POTION": "X1_NewPotion",
        "HORADRIC_CACHE": "X1_FindingCache",
        "HORADRIC_CACHE_INVENTORY": "X1_UsingCache",
        "TRANSMOGRIFY": "X1_Transmog",
        "REST_XP": "X1_PoolsOfReflection_2",
        "NECRO_STORE": "p6_Necro_Cosmetic_Store",
        "X1_SIDEKICK": "X1_ApprenticeMode",
        "X1_ELECTIVE_MODE_SET_BONUS": "ElectiveMode_X1_2",
        "X1_STASH_SEASON_ENDS": "X1_StashSeasonEnd",
        "X1_SEASON_JOURNEY_REWARD": "ConsoleSeasonJourney",
        "X1_UPGRADEABLE_JEWEL_INVENTORY": "X1_LegendaryGemInventory",
        "CUBE_CUBE_POWER_DETAILS": "p3_KCube_PowerDetails",
        "CUBE_ESSENCE_OF_GEM": "EssenceOfGem",
        "CUBE_FILL_MATS": "p5_KCube_Fill_Button",
        "CONSOLE_CUBE_RECIPE_PROMPT": "p3_KCube_RecipesPrompt_Console",
        "CHALLENGE_RIFT_GENERAL": "X1_ChallengeRift",
        "CHALLENGE_RIFT_GENERAL_2": "X1_ChallengeRift_2",
        "CHALLENGE_RIFT_SKILL": "X1_ChallengeRift_Skills",
        "CONSOLE_LEADERBOARDS_1": "ConsoleLeaderboard01",
        "CONSOLE_LEADERBOARDS_2": "ConsoleLeaderboard02",
    },
}


def localized_spellings(group, role):
    if group == "STRINGLIST":
        # Editor banner fields use the same StringList whether prepared through
        # Battle.net or the controller shell.
        if role.startswith("BNET_BANNER_"):
            return [role.removeprefix("BNET_")]
        if names := re.fullmatch(
                r"CONSOLE_(BARBARIAN|CRUSADER|DEMONHUNTER|MONK|NECROMANCER|WITCHDOCTOR|WIZARD)"
                r"_(FEMALE|MALE)_NAMES", role):
            # The character creator supplies one table per (class, sex).
            return [f"PlayerNames_{names[1]}_{names[2]}"]
        if platform_tip := re.fullmatch(r"LOADSCREEN_TIPS_CONSOLE_(MICROSOFT|SONY)", role):
            return ["ConsoleLoadscreenTips_" + platform_tip[1]]
        if game_tip := re.fullmatch(r"LOADSCREEN_TIPS_CONSOLE_(ALWAYS|LOW_LEVEL|MAX_LEVEL)", role):
            kind = {"ALWAYS": "Always", "LOW_LEVEL": "LowLevel", "MAX_LEVEL": "HighLevel"}[game_tip[1]]
            return ["X1_ConsoleLoadscreenTips_" + kind]
    name = LOCALIZED_ROLE_NAMES.get(group, {}).get(role)
    return [name] if name else []


# Typed presentation roles where asset names describe the actual cue rather than
# the symbol's subsystem. In particular, power, actor and particle effects with
# similar English names are deliberately kept separate.
PRESENTATION_ROLE_NAMES = {
    "SOUND": {
        # Local hit outcomes, item actions and UI feedback have separate cues.
        "BLOCKED_LOCAL": "Character_Global_Block",
        "DODGED_LOCAL": "Character_Global_Dodge",
        "HEAL": "Well_Heal",
        "POTION_AUTOPICKUP": "INV_HealthPotion",
        "ENCHANT_ITEM_FINISH": "UI_Panel_Crafter_Mystic_ItemComplete",
        "WAYPOINTS_OPERATE": "UI_Waypoint_Transport",
        "RETRIEVE_ITEM_FROM_SEASON_STASH": "X1_UI_Console_Mailbox_ClaimItem",
        "GENERIC_SCREEN_MODE_SWITCH": "UI_Console_Mouseover",
        "LOOTRUN_APPEARED": "UI_Elite_Engaged_Alert",
        "MAIL_GIFT_RECEIVED": "X1_Console_UI_Gift_Created",
        "SOCKET_MAKER_FAIL": "p1_UI_SocketMaker_Whoosh",
        "CALLOUT_CONSOLE_DESTRUCTION_REPORT": "X1_Console_UI_ObjectMassacre_01",
        "CALLOUT_CONSOLE_MASSACRE_REPORT": "X1_Console_UI_MonsterMassacre_Finale_Large",
        "BUTTON_PUSHED_DEFAULT": "Button_Window",
        "JOINPARTY_CONFIRMATION": "UI_NewPlayerJoinsParty",
        "PARTY_INVITE": "UI_Panel_Invite",
        "SKILL_DRAG_START": "UI_Hotbar_Select",
        "WORLD_FIRST_CONQUEST": "p1_UI_Seasons_First",
        "ITEM_SOLD": "UI_Sell",
        "SHRINE": "Well_Experience",
        "SKILL_POINT_SENT": "UI_Skill_PointSpent",
        "BLIZZCON_GAMEOVER": "Blizzcon2014_GameOver",
        "BLIZZCON_PLUSHIE": "Blizzcon2014_Plushie",
        "BLIZZCON_POSTER": "Blizzcon2014_Poster",
        "FIRESHIELD_HIT": "Skill_FireShield_Hit",
        "INTERACTION_CLOSE": "UI_Follower_Menu_Cancel",
        "MYSTIC_CRAFT_SCROLL": "X1_UI_Panel_Mystic_CreateScroll",
        "REFORGE_ITEM": "X1_UI_Panel_Mystic_Reforge",
        "TRANSMOG_ITEM": "X1_UI_Panel_Mystic_Transmog",
        "CONSOLE_MYSTIC_PROGRESS_BAR": "X1_Console_UI_Mystic_ProgressBar",
        "CONSOLE_SHARD_VENDOR_PROGRESS_BAR": "X1_Console_UI_ShardMerchant_ProgressBar",
        "CONSOLE_JEWEL_UPGRADE_SELECT_GEM": "p1_Console_UI_Urshi_SelectGem",
        "CONSOLE_GAMESETTINGS_BACK": "X1_UI_Console_GameSettings_FocusBack",
        "CONSOLE_GAMESETTINGS_SHOULDER": "X1_UI_Console_GameSettings_ShoulderButtons",
        "CHAT_MESSAGE": "UI_Chat_Whisper_Alert",
        "CHAT_INVITE": "UI_Chat_Invite_Alert",
        "QUESTS_OPEN": "UI_Panel_QuestsAndLore_Open",
        "QUESTS_CLOSE": "UI_Panel_QuestsAndLore_Close",
        "SELECT_RUNE": "UI_Click_SelectRune",
        "WAYPOINTS_OPEN": "UI_Panel_Waypoint_Open",
        "WAYPOINTS_CLOSE": "UI_Panel_Waypoint_Close",
        "WAYPOINTS_DISCOVER": "UI_Waypoint_Discover",
        "CALLOUT_MASSACRE": "UI_Massacre",
        "CALLOUT_MASSACRE_RECORD": "UI_Massacre_Large",
        "CALLOUT_CONSOLE_PULVERIZED": "X1_Console_UI_TrapMassacre",
        "UI_STACK_ITEMS": "UI_CombineItems",
        "IDENTIFY_START": "UI_Identify_RightClick",
        "IDENTIFY_OPERATE": "UI_Identify_Identifying",
        "HIRELING_CONFIRMATION": "UI_Follower_JoinConfirmation_Popup",
        "SKILL_DRAG_DROP": "UI_Hotbar_Drop",
        "SKILL_PLACE": "UI_Panel_AvailableSkills_Select",
        "PLAYER_JOINED": "UI_PlayerEnterGame",
        "PLAYER_LEFT": "UI_PlayerLeaveGame",
        "BROADCAST_RECEIVED": "UI_BNet_Broadcast_Send",
        "GAME_SAVED": "UI_CheckpointSaved",
        "INTERACTION_OPEN": "UI_Follower_Menu_Open",
        "INTERACTION_SELECT": "UI_Follower_Menu_Click",
        "INTERACTION_HIRE_FOLLOWER": "UI_Follower_Hire",
        "STACKSPLIT_OPEN": "UI_Split_Button_GenericClick",
        "PUBLICGAMES_COUNTDOWN": "UI_Countdown",
        "SCROLLBAR_BUTTON": "UI_Button_UpDownScrollArrow",
        "CRAFT_ITEM": "UI_Panel_Crafting_CraftItem",
        "MYSTIC_ENCHANT": "X1_UI_Panel_Mystic_Enchant",
        "SAVE_LOADOUT": "UI_EquipmentManager_Save",
        "EQUIP_LOADOUT": "UI_EquipmentManager_Equip",
        "DYE_ITEM": "UI_Dye",
        "CLICK_OBELISK": "p1_UI_TieredRift_ClickObelisk",
        "TIERED_RIFT_SOCKET_KEY": "p1_UI_TieredRift_KeyIntoSkull_Sizzle",
        "TIERED_RIFT_GEM_UPGRADE_SUCCESS": "p1_UI_LegendaryGem_Upgrade",
        "TIERED_RIFT_GEM_UPGRADE_FAILED": "p1_UI_LegendaryGem_Upgrade_Fail",
        "TIERED_RIFT_GEM_UPGRADE": "p1_UI_LegendaryGem_Upgrade_Warmup",
        "MONSTER_ENGAGED": "UI_Elite_Engaged_Alert",
        "GOBLIN_ENGAGED": "UI_TreasureGoblin_Engaged_Alert",
        "COW_GOBLIN_ENGAGED": "UI_CowGoblin_Engaged_Alert",
        "LOW_HEALTH": "UI_Heartbeat",
        "CAMERA_ZOOMIN": "UI_Bnet_CameraWhooshIn",
        "CAMERA_ZOOMOUT": "UI_Bnet_CameraWhooshOut",
        "HEROCREATE_FADEOUT": "UI_CreatHero_FadeOut",
        "START_BUTTON_PRESSED": "UI_Console_StartButton",
        "UNMARK_AS_JUNK": "UI_Console_MarkAsNotJunk",
        "REPAIR": "UI_Panel_Crafting_Repair",
        "REMOVEGEM": "UI_Panel_Crafter_Jeweler_Button_RemoveGem",
        "STACKSPLIT_ADJUST": "UI_Console_HowMany_Click",
        "STACKSPLIT_CANCEL": "UI_Console_HowMany_Cancel",
        "HERO_DELETE": "UI_Console_Multiplayer_DeleteCharacter",
        "IDENTIFY_LOOP": "UI_Console_Identify_Loop",
        "IDENTIFY_FINISH1": "UI_Console_Identify_Success",
        "IDENTIFY_FINISH2": "UI_Console_Identify_Poof",
        "CONSOLE_EQUIP_POTION": "X1_Console_UI_EquipPotion",
        "CONSOLE_EQUIP_LEGENDARY_POTION": "X1_Console_UI_EquipPotion_Legendary",
        "CONSOLE_REMOTE_CANCEL_RIFT_ENTRY": "p1_UI_Console_RemoteCancelationOfRiftEntry",
        "CONSOLE_CONFIRM_KEYSTONE_SELECTION": "p1_Console_UI_TieredRift_Accept",
        "MAIL_NEW_MAIL_ARRIVED": "X1_Console_UI_Mailbox_MailArrived",
        "MAIL_SENT": "X1_Console_UI_Mailbox_MailSent",
        "MAIL_DESTROYED": "X1_Console_UI_Mailbox_MailDestroyed",
        "MAIL_CLOSE": "X1_Console_UI_Mailbox_Close",
        "MAIL_GOLD_SEND": "X1_Console_UI_Mailbox_GoldSend",
        "MAIL_CREATE": "X1_UI_Console_Mailbox_CreateMail",
        "MAIL_LEGENDARY_GIFT_RECEIVED": "X1_Console_UI_Gift_Legendary",
    },
    "PARTICLE": {
        # Separate Revenge, continuous cast, and passive-buff cues.
        "BARBARIAN_REVENGE_UI_FX": "bottomBar_buttonFX_revengeGlow",
        "SKILL_CONTINUOUS_FLASH_UI_FX": "bottomBar_buttonFX_frameGlow_continuous",
        "SKILL_BUFF_GLOW_UI_FX": "bottomBar_buttonFX_passiveGlow_continuous",
        # Flippies and RActors attach these particles for the corresponding actions.
        "FLIPPY_DEFAULT": "g_Flippy",
        "SHRINE": "ExperienceShine_Impact",
        "IDENTIFY": "g_Player_Indentify",
        "WARP_IN_WAYPOINT": "g_Actor_UsedWaypoint",
        "QUESTINFO_GOSSIP": "NPC_isTalking",
        "HQ_HOT_COLD_SUPERHOT": "p2_HQ_hotCold_buff_superClose_actor",
        "FULLSCREEN_DEATH": "g_PlayerDied",
        "DUNGEONFINDER_PROGRESS_UI_FX": "DungeonFinger_progressBar_sparks",
        "HEAL": "Player_RecoveredHealth",
        "TALKING": "NPC_IsTalking",
        "HQ_HOT_COLD_COLD": "p2_HQ_HotCold_Buff_Cold_Actor",
        "HQ_HOT_COLD_HOT": "p2_HQ_HotCold_Buff_Hot_Actor",
        "HEAL_MANA": "Player_RecoveredMana",
        "REJUVE": "G_Actor_Rejuved",
        "WARP_IN_PORTAL": "G_Actor_UsedTownPortal",
        "RAIN_IMPACT": "G_RainImpact",
        "RAIN_RIPPLE": "G_RainRipple",
        "FROST_BREATH": "G_Actor_FrostBreath",
        "TIERED_RIFT_PROGRESS_UI_FX": "X1_OpenWorld_Tiered_Rifts_ProgressBar_Sparks",
        "CHALLENGE_RIFT_PROGRESS_UI_FX": "Challenge_Rifts_ProgressBar_Sparks",
        "BANNER_ICON_IN_COMBAT": "Banner_Waypoint_EngagedInCombat",
        "BANNER_ICON_ENGAGED_WITH_RARE": "Banner_Waypoint_EngagedWithRare",
        "BANNER_ICON_ENGAGED_WITH_GOBLIN": "Banner_Waypoint_EngagedWithGoblin",
        "QUESTINFO_QUESTION": "NPC_QuestionMark",
        "QUESTINFO_EXCLAMATION": "NPC_ExclamationPoint",
        "QUESTINFO_EXCLAMATION_BONUS": "NPC_BonusObjective_ExclamationPoint",
        "QUESTINFO_ASTERISK": "NPC_Asterisk",
        "MAILBOX_MAIL": "X1_Mail",
        "MAILBOX_SEASONAL": "Mail_Leaf",
        "MAILBOX_MAIL_AND_SEASONAL": "Mail_NormalAndSeasonal",
        "CHALLENGE_RIFT_REWARD_ICON": "ChallengeRift_Console_Gizmo_Reward_Icon",
    },
    "TEXTURE": {
        "LOADING_HOURGLASS": "2DUI_Bnet_LoadingHourglass",
        "DUNGEON_ENTRANCE": "Marker_DungeonEntrance",
        "DUNGEON_EXIT": "Marker_DungeonExit",
        "CONFIRMATION_DLG_MIDDLE": "Confirmation_Middle",
        "MARKER_EVENT_LOCATION": "MapIconMarkerEvent",
        "MARKER_WAYPOINT_LOCATION": "MapIconMarkerWaypoint",
        "MARKER_LEGENDARY_PING": "Marker_Legendary",
        "MARKER_SET_ITEM_PING": "Marker_Set",
        "BANNER_PATTERN_ICONS": "2DUI_Banner_Patterns",
        "BANNER_SIGIL_ICONS": "2DUI_Banner_Sigils",
        "BANNER_SIGIL_ACCENT_ICONS": "2DUI_Banner_SigilAccents",
        "BANNER_SHAPE_ICONS": "2DUI_Banner_Shapes",
        "FONTICONS_CONSOLE": "2DUIFontIcons_PS4",
        "TOOLTIP_TITLE_MIDDLE": "Tooltip_Frame_Title_Middle",
        "TOOLTIP_TITLE_MIDDLE_ANCIENT": "Tooltip_Frame_Title_Middle_Ancient",
        "TOOLTIP_TITLE_MIDDLE_ANCIENT_PRIMAL": "Tooltip_Frame_Title_Middle_Primal",
    },
    "ACTOR": {
        "KANAIS_CUBE_STAND": "KanaiCube_Stand",
        "KANAIS_CUBE_STAND_NOCUBE": "KanaiCube_Stand_NoCube",
        "RIFT_OBELISK_UI": "X1_OpenWorld_Tiered_Rift_Obelisk_UI",
        "HEALTH_BALL": "HealthBallPlane",
        "HEALTH_BALL_CLASSIC": "HealthBallPlane_Classic",
        "MANA_BALL": "ManaBallPlane",
        "MANA_BALL_CLASSIC": "ManaBallPlane_Classic",
        "BOTTOM_BAR": "BottomBarUI",
        "BOTTOM_BAR_CLASSIC": "BottomBarUI_Classic",
        "BANNER_NAMEPLATE": "UI_Banner_Nameplate",
        "BANNER_ARRIVAL_PROXY": "Banner_Arrival_ProxyActor",
        "START_LOCATION": "Start_Location_0",
        "EVENT": "EventMarker",
        "CONDUCTOR": "ConductorProxyMaster",
        "BELIAL_HUGE_FORM": "Belial",
        "PORTAL_GREED": "p1_Greed_Portal",
        "PORTAL_COW": "p2_TotallyNotACowLevel_Portal",
        "DROP_POD_PROXY_WARNING": "CoreEliteDemon_DropPod_Warning",
        "HOODEDNIGHTMARE_GATEWAY": "HoodedNightmare_GatewayToHell_Spawner",
        "DEAD_HARDCORE_EFFECTS": "Dead_Hardcore_MrHardpoint",
        "CONSOLE_AVENGER_PORTAL": "C2_Avenger_Portal",
        "CONSOLE_AVENGER_MONSTER": "TerrorDemon_A_Avenger",
        "ADVENTURE_SYMBOL_ACTOR": "Encounter_Adventure_01x",
        "CORPSE_FOR_NECROMANCER": "p6_Necro_Corpse_Flesh",
    },
    "EFFECTGROUP": {
        # Item-triggered corpse spawn uses the quiet variant.
        "NECRO_CORPSE_SPAWN_QUIET": "P6_SoundGroup_Necro_Corpse_Spawn_UniqueGloves21",
        # Presentation roles selected by actor state and server effects.
        "ACTOR_GAINED_ESSENCE": "g_actor_gainedMana",
        "TWINKLE_COLLECTIBLE": "itemFlippy_devilsHand_med",
        "BANNERSELECT": "bannerSelect_highlight",
        "CURSED": "Actor_Cursed_AmpDamage",
        "CHARMED": "actor_isConfused",
        "WEBBED": "master_webbed_fxSwitch",
        "LIGHTNING_SHIELD": "goatman_shaman_lightningShield",
        "TAUNT": "Barbarian_tauntMonster",
        "SHRINE_DESECRATED": "actor_shrine_buff",
        "HEADSTONE_OPERATED": "playerHeadstone_click",
        "BUSY": "Player_Busy",
        "POWERUP_GLOBE_PICKED_UP": "x1_powerUp_playerAcquired_attract",
        "PORTALMONSTER_BURROWED": "x1_portalGuardian_preSpawn_ground_model",
        "LEAPERANGEL_FIREBLADES": "x1_leaperAngel_bladeGlow",
        "SHADOWCLONE_SPAWN": "diablo_shadowclones_spawn",
        "CONSOLE_HERO_WAYPOINT_HC": "Console_Waypoint_Hardcore_FX",
        "VENDOR": "NPC_isVendor",
        "WARP_IN_COMPANION": "companionWarp",
        "COSMETIC_PET_WARP_OUT": "townPortal_pet_depart",
        "UPSCALE_BUFF_ACTIVE": "x1_Sidekick_buffApply",
        "UPSCALE_BUFF_REMOVED": "x1_Sidekick_buff_end",
        "STUNNED": "Master_Stunned_FXSwitch",
        "HITFLASH_DEFAULT": "G_HitFlash_Topology",
        # sGetTwinkleEffect dispatches these rarity roles independently. Use
        # the normal set visual, not the similarly named primal variant.
        "TWINKLE_PLATINUM": "ItemFlippy_Platinum",
        "TWINKLE_SET": "ItemFlippy_Set_Med",
        "HITFLASH_LOFI": "G_HitFlash_Topology_LoFi",
        "CHARSELECT": "CharacterSelect_Highlight",
        "CONSOLE_ARMORY_CURRENT_SELECTION": "Armory_CurrentSelection",
        "CONSOLE_ARMORY_CURRENT_SELECTION_EQUIPPED": "Armory_EquippedArmorSet_AndSelected",
        "CONSOLE_ARMORY_EQUIPPED_ARMOR_SET": "Armory_EquippedArmorSet",
        "POWERED_IMPACT_MANA_FLASH": "Wizard_PoweredImpact_ManaGlobeFlash",
        "CORRUPT_ANGEL_UNHOLY_SHIELD": "UnholyShield",
        "HEALTH_GLOBE_PICKED_UP": "X1_HealthGlobe_PlayerIsHealed_Attract",
        "CLONED": "ClonedDefault",
        "STEALTHED": "G_Stealthed",
        "THORNS": "G_Thorns",
        "WEAKENED": "G_Weakened",
        "LIGHTNING_SPEED": "Wizard_LightningSpeed",
        "STATIC_CHARGE": "Wizard_StaticCharge",
        "INTENSIFY": "Wizard_Intensify",
        "BEING_DRAGGED": "Player_Being_Dragged",
        "BANNER_RING_OTHER_PLAYER": "Banner_Waypoint_FX",
        "BANNER_RING_PARTY_GUIDE": "Banner_Waypoint_FX_PartyGuide",
        "NIGHTSCREAMER_BUFF": "X1_NightScreamer_AllyBuff",
        "ARMORSCAVENGER_PRE_BURROW": "X1_ArmorScavenger_BurrowIn",
        "NORM_WEAPON_TRAIL_SWITCHER": "Weapon_Norm_Trail_Switcher",
        "LEAPERANGEL_FIREBLADES_END": "X1_LeaperAngel_BladeGlow_End",
        "UNIQUE_MONSTER_GENERIC_SUMMON_SPAWN": "X1_Unique_Monster_Generic_Summon_SpawnFX",
        "CRAFTER_LEARN_RECIPE": "X1_Crafting_Learn_Recipe",
        "DERVISH_WHIRLWIND": "DuneDervish_Whirlwind",
        "TIERED_LOOT_RUN_ORB_FLIPPY_IN_AIR": "p1_Tiered_Rifts_Orb_FlippyInAir",
        "CHALLENGE_RIFT_ORB_FLIPPY_IN_AIR": "Challenge_Rifts_Orb_B_FlippyInAir",
        "PICKUP_GOLD": "G_Gold_Pickup",
        "BLIND": "Actor_IsBlinded",
        "FEARED": "Actor_IsFeared",
        "GHOST_WALLWALK": "Actor_IsWallWalking",
        "ACTOR_GAINED_ARCANUM": "G_Actor_GainedArcanePower",
        "ACTOR_GAINED_HEALTH": "G_Actor_GainedHealth",
        "ACTOR_GAINED_HATRED": "Player_GainedHatred",
        "ACTOR_GAINED_DISCIPLINE": "Player_GainedDiscipline",
        "ACTOR_GAINED_FAITH": "G_Actor_GainedFaith",
        "ACTOR_GAINED_MANA": "G_Actor_GainedMana",
        "ACTOR_GAINED_SPIRIT": "G_Actor_GainedSpirit",
        "ACTOR_GAINED_FURY": "Player_GainedFury",
        "NECRO_CORPSE_SPAWN": "p6_SoundGroup_Necro_Corpse_Spawn",
        "AVENGER_SPAWN": "X1_Avenger_Boss_Spawn",
    },
    "OBSERVER": {
        "RIFT_END_SCREEN": "RiftEndScreenPreview",
        "WHATSNEW_PET": "Battlenet_SeasonJourney_PetDefault_Observer",
        "CONSOLE_EQUIPMENT_MANAGER_EMPTY_LOADOUT": "Console_EquipmentManager_EmptySlot_LoadoutObserver",
    },
    "POWER": {
        # Promo actor power tags and the typed Hellfire item passive, not the class trait.
        "D3_CE_BUFF": "CollectorsEditionBuff",
        "HOTS_CE_BUFF": "BugWingsBuff",
        "X1_CE_PET": "X1_SpectralHound_Buff",
        "WOD_CE_BUFF": "WoDFlagBuff",
        "X1_PREORDER_BUFF": "x1_ImperiusWingsBuff",
        "SUMMON_COSMETIC_PET": "Cosmetic_SpectralHound_Buff",
        "HELLFIRE_AMULET_HEAVENLY_STRENGTH": "ItemPassive_Unique_Ring_789_x1",
        # The scroll and initial Fallen summon use dedicated script powers.
        "USE_HEARTH_SCROLL": "Hearth",
        "FALLEN_SUMMON_ONSPAWN": "Summon_Fallen_OnSpawn",
        "DEMON_DROPPOD": "CoreElite_DropPod",
        "EASTER_EGG_WORLD": "Easter_Egg_World_Buff",
        "ARCHON": "Wizard_Archon",
        "INVISIBLE_DURING_BUFF": "InvisibileDuringBuff",
        "DAMAGE_ATTRIBUTE_BUFF": "DamageAttribute",
        "IGR_XP": "IGR_Buff_EXP",
        "ARMORSCAVENGER_ARMOR_BUFF": "X1_ArmorScavenger_Buff",
        "GOATMAN_COLD_SHIELD_BUFF": "Goatman_Cold_Shield",
        "GOBLIN_USE_PORTAL": "TreasureGoblin_UsePortal",
        "BOUNTY_SCROLL": "X1_Passive_BountyScroll",
        "OPERATE_PORTAL_WITH_ANIMATION": "GizmoOperatePortalWithAnimation",
        "SKELETON_SUMMON": "Summon_Skeleton",
        "SKELETON_SUMMON_ONSPAWN": "Summon_Skeleton_OnSpawn",
        "DOES_FAKE_DAMAGE_BUFF": "Generic_SetDoesFakeDamage",
        "UNTARGETABLE_BUFF": "Generic_SetUntargetable",
        "OBSERVER_BUFF": "Generic_SetObserver",
        "INVISIBLE_BUFF": "Generic_SetInvisible",
        "WITCHDOCTOR_SUMMON_ZOMBIEDOG_PASSIVE_SPAWNER": "Trait_WitchDoctor_ZombieDogSpawner_Passive",
        "UPSCALE_BUFF": "PlayerUpscaledBuff",
    },
    "ROPE": {
        # Identify All uses the Book of Cain; Succubus stun has its own NPC tether.
        "IDENTIFY_ALL": "Id_All_Book_Of_Cain_Rope",
    },
}


def presentation_spellings(group, role):
    if group == "SOUND":
        if portal := re.fullmatch(r"PORTAL_HIGHLIGHT(_LOOP)?", role):
            return ["Object_Portal_MouseOver" + ("_Loop" if portal[1] else "")]
        if paragon := re.fullmatch(r"CONSOLE_PARAGON_(ASSIGN_POINT|REMOVE_POINT|RESET_POINTS|ACCEPT_POINTS)", role):
            cue = {"ASSIGN_POINT": "AddPoint", "REMOVE_POINT": "RemovePoint", "RESET_POINTS": "ResetPoints",
                   "ACCEPT_POINTS": "SetPoints"}[paragon[1]]
            return ["X1_Console_UI_ParagonPoint_" + cue]
        if action := re.fullmatch(r"COMBOBOX_(OPEN|CLOSE|SELECT)", role):
            return ["UI_Generic_Button_Dropdown_" + action[1]]
        if re.fullmatch(r"TABMENU(?:_OPEN|_CLOSE)?", role):
            return ["UI_Panel_" + role]
        if setting := re.fullmatch(r"CONSOLE_GAMESETTINGS_(MODE|ACTQUEST|DIFFICULTY)_(SCROLL|CONFIRM)", role):
            verb = setting[1] + "Click" if setting[2] == "SCROLL" else "Choose" + setting[1]
            return ["X1_UI_Console_GameSettings_" + verb]
        if mail := re.fullmatch(r"MAIL_(SELECT|BACK)", role):
            return ["X1_UI_Console_Mailbox_" + mail[1]]
        if armory := re.fullmatch(r"CONSOLE_EQUIPMENT_MANAGER_(OPEN|CLOSE)", role):
            return ["p5_UI_EquipmentManager_Armory_" + armory[1]]
    if group == "PARTICLE":
        # The progress bar defines separate effects for normal, greater, and
        # challenge rifts and for each collector. Only the console cues have
        # the _con suffix. Do not fill the PC role with a console cue.
        if orb := re.fullmatch(r"(NORMAL|TIERED|CHALLENGE)_RIFT_ORB_PICKUP_UI_FX(_[BC])?_CONSOLE", role):
            stem = {"NORMAL": "X1_Rifts", "TIERED": "X1_OpenWorld_Tiered_Rifts",
                    "CHALLENGE": "Challenge_Rifts"}[orb[1]]
            return [f"{stem}_ProgressBar_GetOrb{orb[2] or ''}_Con"]
        if stone := re.fullmatch(r"(DUNGEONFINDER|TIERED_RIFT)_PLACED_STONE_UI_FX(_[BC])?", role):
            stem = "Tiered_" if stone[1] == "TIERED_RIFT" else ""
            return [f"X1_OpenWorld_{stem}Rifts_Placed_Stone_FX{stone[2] or ''}"]
        if gem := re.fullmatch(r"TIERED_RIFT_GEM_UPGRADE(_FAILED)?_UI_FX_([ABC])", role):
            failure = "_Fail" if gem[1] else ""
            return [f"X1_Tiered_Rifts_Gem_UI_Upgrade{failure}_FX_{gem[2]}"]
    if group == "EFFECTGROUP":
        if burst := re.fullmatch(r"(SNAKEMAN|ELECTRICEEL)_ELECTRIC_BURST", role):
            species = "Snakeman" if burst[1] == "SNAKEMAN" else "ElectricEel"
            return [species + "_caster_lightNova"]
        if fanfare := re.fullmatch(r"(LEADERBOARD|SEASON)_FANFARE_(FRONT|BACK)", role):
            variant = "red" if fanfare[1] == "LEADERBOARD" else "Season"
            return [f"p1_Achievement_toast_{fanfare[2].lower()}_UI_{variant}"]
        if orb := re.fullmatch(r"(NORMAL_LOOT_RUN|TIERED_LOOT_RUN|CHALLENGE_RIFT)_ORB_PICKUP(_ATTRACTOR)?", role):
            stem = {"NORMAL_LOOT_RUN": "p1_Rifts", "TIERED_LOOT_RUN": "p1_Tiered_Rifts",
                    "CHALLENGE_RIFT": "Challenge_Rifts"}[orb[1]]
            return [f"{stem}_Orb_{'Attract' if orb[2] else 'Pickup'}"]
        if beam := re.fullmatch(r"INDICATOR_PLAYER([1-4])", role):
            # The serialized effect points to Console_P{n}Indicator_beam;
            # UpdatePlayerIdentifier applies it only for a visible locator.
            return [f"Console_Player{beam[1]}Indicator"]
        if indicator := re.fullmatch(r"PLAYER_([1-4])(_NUM)?", role):
            # UpdatePlayerIndicator adds both distinct overlay effects.
            return [f"Console_PlayerIndicator_P{indicator[1]}{'_2' if indicator[2] else ''}"]
        if target := re.fullmatch(r"PLAYERTARGET_([1-4])", role):
            return ["Console_PlayerTarget_P" + target[1]]
        if target := re.fullmatch(r"TARGET_LOCKED_P([1-4])", role):
            return ["Console_TargetLock_P" + target[1]]
        if fanfare := re.fullmatch(r"(ACHIEVEMENT|REWARD)_FANFARE_(FRONT|BACK)", role):
            cue = "Reward" if fanfare[1] == "REWARD" else "Toast"
            return [f"Achievement_{cue}_{fanfare[2]}_UI"]
        if ceremony := re.fullmatch(r"AVENGER_CEREMONY_(0[1-4])", role):
            return ["X1_SoundGroup_Console_Avenger_Ceremony_" + ceremony[1]]
    if group == "ACTOR":
        if meteor := re.fullmatch(r"MORLU_CASTER_METEOR_(PENDING|IMPACT|AFTERBURN)", role):
            return ["MorluSpellcaster_Meteor_" + meteor[1]]
        if resource := re.fullmatch(r"CONSOLE_(ARCANUM|DISCIPLINE|FURY|HATE|MANA|SPIRIT|FAITH|ESSENCE)_BAR(_REVERSED)?", role):
            # UIConsoleHUD picks the resource by class, and a separate actor
            # for the reversed version. Honor both constraints; no cross-fill.
            kind = {"ARCANUM": "Arcane", "DISCIPLINE": "Disc", "FAITH": "Wrath"}.get(resource[1], resource[1])
            return [kind + "BarConsole" + ("Reversed" if resource[2] else "")]
        if portal := re.fullmatch(r"PANDEMONIUM_PORTAL(_SPOT)?_([0-3])", role):
            return ["Uber_Portal" + ("Spot" if portal[1] else "") + portal[2]]
        if role == "CONSOLE_HERO_WAYPOINT_HC":
            return ["Console_Waypoint_HC"]
        if waypoint := re.fullmatch(r"CONSOLE_BNET_HERO_WAYPOINT((?:_SEASONAL|_HC)*)", role):
            qualifiers = waypoint[1].split("_")
            return ["Battlenet_Waypoint" + ("_HC" if "HC" in qualifiers else "")
                    + ("_Season" if "SEASONAL" in qualifiers else "")]
    name = PRESENTATION_ROLE_NAMES.get(group, {}).get(role)
    return [name] if name else []


# Asset dialects used by the progression system and town hubs. The declaration
# key is the role; no loot IDs, amounts, quest state, or other data are authored
# here. Preserve mode/difficulty wherever it is encoded in the slot.
PROGRESSION_ROLE_NAMES = {
    "WORLD": {
        "UTILITY_SERVER": "Utility_Server_World",
        "FLATWORLD": "Axe Flatworld",
        "GREED_REALM": "p1_TGoblin_Realm",
        "GREED_REALM_BOSS": "p1_TGoblin_Realm_BossRoom",
        "CHALLENGE_RIFTS": "Weekly_Challenge_Hub",
    },
    "LEVELAREA": {
        # The Act III ruins belong to the frost-city area.
        "RUINS": "A3_dun_ruins_frost_city_A_01",
        "OLD_ROAD": "A1_TrOut_Old_Tristram_Road",
        "OLD_TRISTRAM": "A1_TrOut_Old_Tristram",
        "DUNGEON_FINDER_POPULATIONS": "X1_LR_DungeonFinder",
        "DUNGEON_FINDER_HUB": "X1_LR_HubWorld",
        "DUNGEON_FINDER_BOSS_PATH": "X1_LR_PathToTheBoss",
        "ACT_3_HUB": "A3_Dun_Keep_Hub",
        # These are the level areas referenced by the serialized final-phase
        # Diablo arena and the Malthael encounter's arena world.
        "END_GAME_VANILLA": "A4_dun_Diablo_Arena_Phase3",
        "END_GAME_X1": "X1_Malthael_Boss_Arena",
    },
    "QUEST": {
        # The Anniversary event suppresses the overlapping Death Cellar bounty.
        "ANNIVERSARY_EVENT_DISABLED_BOUNTY": "X1_Bounty_A1_OldTristram_Event_DeathCellar",
        "TRIAL_END": "SkeletonKing",
        "DYNAMIC": "X1_OpenWorld_Quest",
        "DUNGEONFINDER_TIERED": "X1_LR_TieredRift",
        "WEEKLY_CHALLENGE": "p2_LR_WeeklyChallenge",
    },
    "ENCOUNTER": {
        "DUNGEON_FINDER_BOSS": "X1_LR_Boss_All",
        # The encounter's only positively weighted actor is the pylon marker.
        # The ordinary Rift shrine table also contains standard shrines.
        "DUNGEON_FINDER_PYLONS": "X1_Clicky_LR_Shrines_TieredRift",
    },
    "ADVENTURE": {
        # The adventure marker anchors the normal Rift portal.
        "DUNGEON_FINDER_PORTAL_LOCATION": "X1_OpenWorld_LootRunPortal",
        "DUNGEON_FINDER_BOSS_LOCATION": "X1_LR_Boss_Location",
    },
    "CONVERSATION": {
        # Vendor response selected by loot rarity after purchase (item2);
        # item1 is a different conversation, not a fallback.
        "BOUGHT_RANDOM_ITEM_BAD": "X1_OpenWorld_RandomItem2",
        "BOUGHT_RANDOM_ITEM_RARE": "X1_OpenWorld_RandomItem2_Rare",
        "BOUGHT_RANDOM_ITEM_LEGENDARY": "X1_OpenWorld_RandomItem2_Legendary",
    },
    "SCRIPT": {
        "CONDUCTOR_START_ON_ACTOR_SPAWNED": "GenericConductorStartOnActorSpawned",
    },
    "TIMEDEVENT": {
        "TIERED_RIFT_TIMER": "X1_LR_TieredRift_Timer",
        "TIERED_RIFT_BLIZZCON_TIMER": "X1_LR_TieredRift_Timer_Blizzcon",
        "TRIAL_RIFT_TIMER": "p1_TieredRift_Challenge",
    },
    "TREASURECLASS": {
        "CRAFTINGREAGENT": "MonsterDropCraftingReagent",
        "GEM": "MonsterDropGem",
        "AVENGER_REWARD": "Avenger",
        "PLAYER_GIFT_RARE": "Gift_Rare",
        "PLAYER_GIFT_LEGENDARY": "Gift_Legendary",
        # Rare chest actors across all five acts reference this same class
        # through TAG_ACTOR_GIZMO_TREASURE_CLASS, which Loot.cpp compares.
        "RESPLENDENT_CHEST": "LootClicky_Type5_10_minute",
    },
    "BOSS_ENCOUNTER": {
        "MALTHAEL": "X1_Fortress_MalthaelFight",
    },
    "MONSTER": {
        # Distinct first-kill treasure classes identify the exact Monster variants.
        "UNIQUE_UNBURIED": "Unburied_A_Unique",
        "UNIQUE_DEATH_MAIDEN": "x1_DeathMaiden_Unique_B",
        "WRETCHED_QUEEN": "Unique_WretchedQueen",
        "BELIAL": "Belial_True_Form",
        "URZAEL": "X1_Urzael_Boss",
        # Izual's PS4 boss encounter links to the arena actor, whose typed
        # snoMonster reference (rather than actor filename) names this slot.
        "IZUAL": "BigRed_Izual",
        "ANNIVERSARY_DIABLO": "p43_D1_Boss_Diablo",
    },
    "ACTOR": {
        # The summoning scroll needs a combat actor if its nearby pool is empty.
        "SUMMONING_SCROLL_FALLBACK": "FallenChampion_B",
        # These UI props are separate actors from their effects and observers.
        "PVP_UI_BANNER": "PvP_Banner_A",
        "ACHIEVEMENT_FANFARE_EMITTER": "Achievement_toast_UI",
        "EQUIPMENT_MANAGER_NPC": "EquipmentManagerTest",
        "PORTAL_WHIMSEYWHIRE": "p1_Portal_Tentacle_goblin",
        "CONSOLE_AVENGER_EXIT_PORTAL": "c2_Avenger_portal_Teleport",
        "COW_GOBLIN": "treasureGoblin_Anniversary_Event",
        "FRONTEND_HERO_WAYPOINT_CHALLENGE": "BattlenetGameSettings_ChallengeRifts_Pedestal",
        "STASH": "Player_Shared_Stash",
        # The actor's Gizmo Type tag is LOOTRUN_SWITCH, distinct from the
        # challenge obelisk and the cosmetic actor used by the console UI.
        "RIFT_OBELISK": "X1_OpenWorld_LootRunObelisk_B",
        "WEREWOLF_BLACK": "p6_Werewolf_Black",
        "BLACKSMITH": "PT_Blacksmith",
        "JEWELER": "PT_Jeweler",
        "MYSTIC": "PT_Mystic",
        # The plain actor, not the _NPC variant, has the crafter-type tag
        # consumed by SItemCrafting.
        "ZOLTUN_KULLE_ARTISAN": "p2_HQ_ZoltunKulle",
        "FROZEN_PULSE": "X1_MonsterAffix_FrozenPulse_Monster",
        # Each PS4 A1-A4 Keywarden boss definition's typed snoActor reference
        # points at the corresponding ordinary act archetype's unique variant.
        "KEY_WARDEN_A1": "GoatMutant_Ranged_A_Unique_Uber",
        "KEY_WARDEN_A2": "DuneDervish_B_Unique_Uber",
        "KEY_WARDEN_A3": "MorluSpellcaster_A_Unique_Uber",
        "KEY_WARDEN_A4": "TerrorDemon_A_Unique_Uber",
    },
    "AISTATE": {
        # Generic taunt is distinct from the melee and projectile behavior variants.
        "TAUNTED": "GenericTaunted",
        # The console attacker cap transitions to the merge state.
        "CONSOLE_ATTACKER_CAP_REACHED": "Console_Attacker_Cap_Merge",
    },
}


def progression_spellings(group, role):
    if group == "QUEST" and (bounty := re.fullmatch(r"(?:BOUNTY_TURNIN_A([1-5])|A([1-5])_BOUNTY_TURNIN)", role)):
        return ["X1_AdventureMode_BountyTurnIn_A" + (bounty[1] or bounty[2])]
    if group == "CONVERSATION" and (bounty_conv := re.fullmatch(r"A([1-5])_BOUNTY_TURNIN", role)):
        return ["X1_AdventureMode_BountyTurnIn_A" + bounty_conv[1]]
    if group == "TREASURECLASS":
        if boost := re.fullmatch(r"CATCHUP_BOOST_([1-9]|1[0-6])", role):
            return [f"X1_CatchupDrop{int(boost[1]):02}"]
        if bonus := re.fullmatch(r"BOUNTY_REWARD_BONUS_ACT_([1-5])", role):
            return ["X1_BountyRewardBonusA" + bonus[1]]
    if group == "BOSS_ENCOUNTER" and (warden := re.fullmatch(r"KEYWARDEN_A([1-4])", role)):
        return [f"A{warden[1]}_KeywardenPlaceholder"]
    name = PROGRESSION_ROLE_NAMES.get(group, {}).get(role)
    return [name] if name else []


# A smoke floor, not proof of completeness. Every omitted non-excluded slot is also
# independently accounted for; passing this floor does not mark a partial list complete.
CRITICAL = {"GLOBALS", "GB_EXPERIENCE", "GB_EXPERIENCE_ALT", "GB_HANDICAP_LEVELS",
            "WORLD_CONSOLE_FRONT_END", "OBSERVER_CONSOLE_DEFAULT", "ACT_1",
            "FONT_SERIF", "FONT_SANS_SERIF", "SHADER_TEXT", "SHADER_2D_PRIMS",
            "STRINGLIST_GENERAL", "SHADER_SPRITE_DEFAULT", "SOUND_SELECT_GENERIC",
            "SOUND_PANEL_GENERIC_OPEN", "SOUND_PANEL_GENERIC_CLOSE", "STRINGLIST_UILAYOUT",
            "STRINGLIST_GAME_ERRORS", "STRINGLIST_ITEM_TYPES", "POWERS_WEAPON_MELEE_INSTANT",
            "POWERS_OPERATE_GIZMO", "POWERS_OPERATE_NPC", "SUBOBJECT_IRRADIANCE_TEXTURE",
            "ACTOR_CONSOLE_ARCANUM_BAR", "ACTOR_CONSOLE_DISCIPLINE_BAR", "ACTOR_CONSOLE_FURY_BAR",
            "ACTOR_CONSOLE_HATE_BAR", "ACTOR_CONSOLE_MANA_BAR", "ACTOR_CONSOLE_SPIRIT_BAR",
            "ACTOR_CONSOLE_FAITH_BAR", "ACTOR_CONSOLE_ESSENCE_BAR"}


def group_and_spellings(key, groups):
    if key in ROLE_ALIASES:
        group, name = ROLE_ALIASES[key]
        return group + "_SNO", [name]
    if tutorial := re.fullmatch(r"(SOUND|STRINGLIST)_OPEN_WORLD_TUTORIAL_(0[1-8])", key):
        # The translated subtitles and spoken Tyrael line use the same
        # tutorial ordinal, but are resolved in separate asset groups.
        kind, number = tutorial.groups()
        stem = "x1_AdventureMode_Tutorial" + number
        return (("SOUND_SNO", ["D_" + stem + "_Tyrael_Heaven"]) if kind == "SOUND"
                else ("STRINGLIST_SNO", ["Conv_" + stem]))
    if goblin := re.fullmatch(r"ACTOR_TREASURE_GOBLIN_BONUS_([ABCFH])", key):
        return "ACTOR_SNO", ["treasureGoblin_" + goblin[1]]
    if dropdown := re.fullmatch(r"ANIM2D_COMBOBOX_DROPDOWN_(HIGHLIGHT|HOVER)_0", key):
        state = "Selected" if dropdown[1] == "HIGHLIGHT" else "Mouseover"
        return "ANIMATION2D_SNO", ["DropDownItem" + state + "00"]
    if landing := re.fullmatch(r"SOUND_(MAGIC|RARE|LEGENDARY|COLLECTIBLE|SET)_LANDING", key):
        quality = "Legendary" if landing[1] in {"COLLECTIBLE", "SET"} else landing[1].title()
        return "SOUND_SNO", ["Halo_" + quality]
    # These MONSTER slots name an actor, not its monster definition. SpellEffect
    # uses a summon helper and SanctuaryBrains constructs SNOName(ACTOR_SNO,...).
    if key == "MONSTER_SPORE_POD":
        # The summon helper consumes an Actor: Spore links to Monster SporePod.
        return "ACTOR_SNO", ["Spore"]
    if key in {"MONSTER_ENTANGLING_ROOTS", "MONSTER_ZOMBIE_CRAWLER_A"}:
        return "ACTOR_SNO", [key.removeprefix("MONSTER_")]
    if rift := re.fullmatch(r"(WORLD|LEVELAREA)_DUNGEON_FINDER_LEVEL_(0[1-9]|10)", key):
        # SQuests Rifts use an identically named world and level area per floor;
        # keeping the resource kind prevents swapping the two IDs.
        return rift[1] + "_SNO", ["X1_LR_Level_" + rift[2]]
    if window := re.fullmatch(
            r"TILEDWINDOW_(DEFAULT|SKILLTOOLTIP|TEXTTOOLTIP|CHATBALLOON)_BORDER(?:_(LEFT|TOP|RIGHT|BOTTOM))?", key):
        # UIWindowControl's FrameCorner, Frame2Corner, TextWindowCorner, and
        # ChatBlackCorner draw sets are distinct. Bind only their own edges.
        prefix = {"DEFAULT": "TiledWindow_Border", "SKILLTOOLTIP": "TiledWindow2_Border",
                  "TEXTTOOLTIP": "TextWindow_Frame", "CHATBALLOON": "ChatBlackBorder"}[window[1]]
        return "TEXTURE_SNO", [prefix + (window[2] or "")]
    if player := re.fullmatch(r"EFFECTGROUP_PLAYER_([1-4])_NUM_TEXT", key):
        # ApplyTextLocale replaces these through gptGroupDefTexture, despite
        # the EFFECTGROUP prefix in the slot enum.
        return "TEXTURE_SNO", ["Console_PlayerIndicator_P" + player[1] + "_2"]
    if world := re.fullmatch(r"UBER_BOSS_WORLD_0([1-3])", key):
        return "WORLD_SNO", ["Uber_BossWorld" + world[1]]
    if vsm := re.fullmatch(r"POSTFX_VSM_(HORIZONTAL|VERTICAL)(_CONSOLE)?_SHADER", key):
        return "SHADER_SNO", ["vsm filter " + vsm[1] + ("_con" if vsm[2] else "")]
    if edit := re.fullmatch(r"TILEDEDITBOX_DEFAULT_(BKGRND|BORDER|CORNER)", key):
        return "TEXTURE_SNO", ["TiledEditBox_" + edit[1]]
    if marker := re.fullmatch(r"TEXURE_MARKER_(EVENT|WAYPOINT)_ICON", key):
        return "TEXTURE_SNO", ["MapIconMarker" + marker[1]]
    banner = re.fullmatch(r'ACTOR_EMOTE_BANNER_([1-8])', key)
    if banner:
        return "ACTOR_SNO", ["EmoteBanner_Player_" + banner[1]]
    if key == "ACTOR_EMOTE_BANNER_LIT":
        return "ACTOR_SNO", ["EmoteBanner_Player_1_Lit"]
    hero = re.fullmatch(r'ACTOR_(STARTUP|FRONTEND)_(\w+)_(FEMALE|MALE)', key)
    if hero:
        mode, cls, sex = hero.groups()
        # UIUtil.cpp: GetHeroCreateCharacterSNO selects the character-select model;
        # the frontend has a separate actor family. Not all classes have both.
        if mode == "STARTUP":
            cls = {"NECROMANCER": "p6_necro"}.get(cls, cls)
            return "ACTOR_SNO", [f"{cls}_{sex}_characterselect"]
        cls = {"DHUNTER": "demonhunter", "CRUSADER": "x1_crusader", "NECROMANCER": "p6_necro"}.get(cls, cls)
        # There is no dedicated necromancer frontend model in the PS4 catalog;
        # the typed neutral client actor from SNOPreload supports the same class/sex.
        choices = [f"{cls}_{sex}_frontend"]
        if cls == "p6_necro":
            choices.append(f"{cls}_{sex}")
        return "ACTOR_SNO", choices
    waypoint = re.fullmatch(r"ACTOR_FRONTEND_HERO_WAYPOINT((?:_HC|_SEASONAL|_MUTED)*)", key)
    if waypoint:
        suffix = "".join(t for word, t in (("HC", "_HC"), ("SEASONAL", "_Season"), ("MUTED", "_Muted"))
                         if word in waypoint[1].split("_"))
        return "ACTOR_SNO", ["Battlenet_Waypoint" + suffix]
    for family, spelling in (("ACTOR_CONSOLE_ARMORY_PLACEHOLDER_", "ConsoleArmory_EmptySlot_"),
                              ("ACTOR_CONSOLE_AVENGER_CLONE_", "Avenger_ShadowClone_")):
        if key.startswith(family):
            return "ACTOR_SNO", [spelling + key.removeprefix(family)]
    if key.startswith("OBSERVER_CONSOLE_INVENTORY_"):
        kind = key.removeprefix("OBSERVER_CONSOLE_INVENTORY_")
        # Console inventory uses the Crusader camera framing for Necromancer.
        if kind == "NECROMANCER":
            kind = "CRUSADER"
        name = "Console_InventoryRing_"
        if kind in {"FOLLOWER", "CRAFTER"}:
            name += kind + "Observer"
        else:
            name += "HeroObserver" + ("_" + kind if kind != "DEFAULT" else "")
        return "OBSERVER_SNO", [name]

    if re.fullmatch(r"ACT_[1-5]", key):
        return "ACT_SNO", ["A" + key[-1]]
    if key.startswith("RACTORGFX_SHADER_"):
        return "SHADER_SNO", [key.removeprefix("RACTORGFX_SHADER_")]
    tokens = {g.removesuffix("_SNO"): g.removesuffix("_SNO") for g in groups.values()}
    tokens.update(GROUP_TOKENS)
    ordered = sorted(tokens, key=lambda t: -len(t))
    # Rendering suffixes name the resource: SCENE_*_SHADER is a shader, whereas
    # LIGHT_*_SCENE is a light for the scene, not a scene resource.
    suffix = next((t for t in ("SHADER", "SHADERMAP", "TEXTURE", "APPEARANCE") if key.endswith("_" + t)), None)
    prefix = next((t for t in ordered if key.startswith(t + "_")), None)
    suffix = suffix or (next((t for t in ordered if key.endswith("_" + t)), None) if not prefix else None)
    token = suffix or prefix
    if token is None:
        return None, []
    base = key[:-len(token) - 1] if suffix else key[len(token) + 1:]
    g = tokens[token] + "_SNO"
    group = g.removesuffix("_SNO")
    candidates = [base, key, *progression_spellings(group, base),
                  *localized_spellings(group, base), *presentation_spellings(group, base)]
    if g == "SHADER_SNO":
        if base == "FULLSCREEN_DISTORTION":
            candidates.append("Particle_Fullscreen_Distortion")
        if base == "SPRITE_DEFAULT":
            # Sprite.cpp consumes this role for un-overridden 2D sprites. On a
            # catalog with no default, prefer the regular alpha sprite shader,
            # not masked/additive/clamped variants. Visual parity is unproven.
            candidates.append("Sprite_Transparent")
        if "_CONSOLE" in base:
            candidates.append(base.replace("_CONSOLE", "_CON"))
        if base.startswith("RACTOR_HIGHLIGHT"):
            candidates.append("UI " + base)
    if g == "UI_SNO" and (base == "CREDITS" or base.startswith("CREDITS_")):
        # The desktop build runs the console UI rather than the PC credits layout.
        candidates.insert(0, "Console" + base)
    if g == "STRINGLIST_SNO":
        if base.startswith("BNET_"):
            candidates.append(base.replace("BNET_", "Battlenet_", 1))
        if base.startswith("SET_DUNGEON_"):
            candidates.append("SetDung_" + base.removeprefix("SET_DUNGEON_"))
        if base in {"CHALLENGE_RIFT", "CONSOLE_CHALLENGE_RIFT"}:
            candidates.append(base + "s")
        # UI Transmute uses a single Kanai's Cube string-list family.
        if base.startswith("TRANSMUTE_"):
            candidates.append("Kanais_" + base.removeprefix("TRANSMUTE_"))
    if g == "OBSERVER_SNO":
        candidates.extend([base + "_Observer", "Observer_" + base])
    if g == "LIGHT_SNO" and base.startswith("PLAYERLIGHT_"):
        candidates.append("D3" + base)
    if g == "POWER_SNO":
        if base.startswith("ARCHON_"):
            candidates.append("Wizard_" + base.replace("DISINTEGRATEWAVE", "DISINTEGRATIONWAVE"))
        if base in {"LEVELUP", "KILLELITEPACK", "PARAGON_BUFF"}:
            candidates.append("G_" + base)
        if curse := re.fullmatch(r"NECRO_(FRAILTY|LEECH|DECREPIFY)_PASSIVE_MANAGER", base):
            candidates.append("p6_Necro_PassiveManager_" + curse[1])
    if g == "PARTICLE_SNO" and (base.startswith(("FULLSCREEN_", "DAMAGE_NUMBERS_"))
                                or base in {"GOLD_PICKUP", "XP_PICKUP", "CURRENCY_PICKUP"}):
        # Shared particle system names these display and floating-text roles.
        candidates.append("G_" + base.replace("HUNTER_NEARBY", "HUNT_NEARBY"))
    if g == "EFFECTGROUP_SNO":
        level = re.fullmatch(r"MASSACRE_LEVEL_(\d+)", base)
        if level:
            candidates.append(f"SoundGroup_Console_MassacreLevel_{int(level[1]):02}")
        if base.endswith("_DOT"):
            candidates.append("Master_" + base)
        if twinkle := re.fullmatch(r"TWINKLE_(NORMAL|MAGIC|RARE|LEGENDARY|QUEST|GOLD|RUNE)", base):
            kind = {"NORMAL": "Norm", "LEGENDARY": "Legend"}.get(twinkle[1], twinkle[1])
            candidates.append(f"Master_ItemFlippy_{kind}_Switch")
    if g == "MUSIC_SNO" and base == "CREDITS":
        candidates.append("Music_D3_Credits")
    if g == "TUTORIAL_SNO":
        if base == "X1_ELECTIVE_MODE":
            candidates.append("ElectiveMode_X1")
        if base.startswith("CONSOLE_CUBE_"):
            candidates.append("KCube_" + base[13:] + "_Console")
        elif base.startswith("CUBE_"):
            candidates.append("KCube_" + base[5:])
            if base in {"CUBE_COLLECTED", "CUBE_INTERACT"}:
                candidates.insert(2, "KCube_" + base)
        elif base.startswith("EQUIPMENT_MANAGER_"):
            candidates.append("Armory_" + base.removeprefix("EQUIPMENT_MANAGER_"))
    if g == "SOUND_SNO":
        if base.startswith(("PANEL_GENERIC_", "PANEL_INVENTORY_")) or base in {
            "INVALID_SELECTION", "MARK_AS_JUNK", "MARK_AS_NOT_JUNK"
        }:
            candidates.insert(0, "UI_Console_" + base)
        if cue := {"SKILLS_SELECT_SKILL": "SkillSelect", "SKILLS_SELECT_RUNE": "RuneSelect",
                   "SKILLS_CLEAR": "Clear"}.get(base):
            candidates.insert(0, "UI_Console_Skill_" + cue)
        if panel := re.fullmatch(r"(HERO|MAP|INVENTORY|HIRELING|STASH|SOCIAL|PROFILE|TRADE|ACHIEVEMENTS|GAMEMENU)_(OPEN|CLOSE)", base):
            candidates.append("UI_Panel_" + panel[1] + "_" + panel[2])
        candidates.append("UI_" + base)
        if base.endswith("_COMPLETED"):
            candidates.append("UI_" + base.removesuffix("D"))
        if base.startswith("BLOODSHARDS_"):
            candidates.append("UI_" + base.replace("BLOODSHARDS_", "BLOODSHARD_", 1))
    return g, candidates


def cpp_string(text):
    out = '"'
    for c in text.encode("latin1"):
        if c in (34, 92):
            out += "\\" + chr(c)
        elif 32 <= c <= 126:
            out += chr(c)
        else:
            out += "\\%03o" % c
    return out + '"'


PLATFORMS = "(1 << SIGMAPLATFORM_PS4) | (1 << SIGMAPLATFORM_NX64)"
DEFER = "(1 << GLOBALSNO_FLAG_DO_NOT_PRELOAD_BIT)"
# Desktop reads existing archives: it does not create act/common split CPKs.
NO_TRAVERSE = "(1 << GLOBALSNO_FLAG_DO_NOT_TRAVERSE_IN_COMMON_CPK_BIT) | (1 << GLOBALSNO_FLAG_DO_NOT_TRAVERSE_IN_ACT_CPK_SPLIT_BIT)"


def exclusion(symbol):
    # These features have no device or UI in the desktop profile. In
    # particular Recomp's nn/nfp bridge does not report any NFC device.
    if symbol == "TUTORIAL_AMIIBO_USAGE":
        return "no desktop NFC reader"
    words = set(symbol.split("_"))
    if words & {"XBOX360", "XBOXONE", "PS3"}:
        return "different console platform"
    if "JOYCON" in words:
        return "no single-Joy-Con controls"
    # The console HUD uses the distinct _CONSOLE effects for every rift/projectile variant.
    if re.fullmatch(r"PARTICLE_(?:NORMAL|TIERED|CHALLENGE)_RIFT_ORB_PICKUP_UI_FX(?:_[BC])?", symbol):
        return "PC rift progress effect; console HUD uses its own variants"
    # The client UI still uses the PVP and _CONSOLE tip lists; only the
    # PC campaign/expansion/trial variants have no consumer on this path.
    if re.fullmatch(r"STRINGLIST_LOADSCREEN_TIPS_(?:(?:X1_)?(?:ALWAYS|LOW_LEVEL|MAX_LEVEL)|FREE_TO_PLAY)", symbol):
        return "PC load screen; desktop uses the console tip lists"
    # InputNX64's cursor setter is empty. Recomp's mouse mod uses the host
    # pointer rather than the original PC hardware cursor texture sets.
    if re.fullmatch(
            r"TEXTURE_(?:DEFAULT(?:_CLASSIC)?|IDENTIFY|DYE|NEED_TARGET|ATTACK|ACTION(?:_CLASSIC)?|"
            r"VENDOR|CHAT|CANT_CHAT|RESIZE_(?:VERTICAL|HORIZONTAL|DIAGONAL_LEFT|DIAGONAL_RIGHT)|"
            r"CLOSED_HAND|OPEN_HAND|SALVAGE|REPAIR|ENCHANT)(?:_LARGE)?_CURSOR", symbol):
        return "PC hardware cursor; desktop uses the host pointer"
    if symbol.startswith("OBSERVER_STORE_"):
        return "PC store observer; this offline profile has no store view"
    if re.fullmatch(r"OBSERVER_WHATSNEW_(?:SMALL|MEDIUM_01|MEDIUM_02|BIG|NIGHTMARE|GHOST)_PET", symbol):
        return "PC What's New observer; keep the console pet observer"
    # Developer graphics tests and editor-only views have no assets in the
    # offline play profile. Recomp guards invalid marker-tool identity checks.
    diagnostics = {
        "LIGHTMAP_MIPMAP_DEBUG_SHADER", "SCENE_DEBUG_SHADOWABLE_SHADER",
        "SUBOBJECT_DEBUG_PROJECTED_LAYER_SHADER", "SUBOBJECT_DEBUG_DEPTH_PMA_SHADER",
        "MINIMAP_DEBUG_SHADERMAP", "GB_HELPCODES", "OBSERVER_EDITMODE_DEFAULT",
        "LEVEL_AREA_SCENE_EDIT_TOOL", "WORLD_SCENE_EDIT_TOOL", "SCENE_MARKERSET_TOOL",
        "WORLD_LIGHTMAPPER_PLACEHOLDER", "WORLD_FLATWORLD_SETDUNGEONS",
        "WORLD_HOLODECK", "WORLD_MARKERSET_TOOL", "ACT_TEST", "SCRIPT_BOOST",
        "MARKER_ACTOR_LIGHT", "MARKER_ACTOR_SOUND", "MARKER_ACTOR_SCENE", "MARKER_ACTOR_GIZMOLOC",
        "HOLODECK_LIGHT", "HOLODECK_TEXTURE", "HOLODECK_SHADER", "HOLODECK_PARTICLE_HARDPOINT",
    }
    if (symbol in diagnostics
            or re.fullmatch(r"SHADER_DEBUG_(?:DEPTH_VISUALIZATION|AMBIENT_OCCLUSION(?:_SHADOW_MAP)?"
                            r"(?:_SKINNED)?|ENVMAP|GLOSS|FLAT_SHADED(?:_SKIN)?|RACTOR_BATCHES"
                            r"(?:_SKINNED)?|EDITMODE_PMA)", symbol)
            or re.fullmatch(r"LIGHT_DEBUG_(?:WARN|CAUTION|CRITICAL|FULL_BRIGHT)", symbol)
            or symbol == "TEXTURE_DEBUG_RACTOR_BATCHES"):
        return "developer-only render or editor diagnostic in the offline play profile"
    if re.fullmatch(r"SCRIPT_(?:AXEWEBSITEDATA|FORCED_ASSET_REFERENCES|MONSTERPLACEMENTTEST|"
                    r"MONSTERSCREENSHOT|(?:WORLD|OPENWORLD|PERF|QUICK_PERF|SKILLS|MONSTER|"
                    r"PERFSKILLS|NETWORKING)TEST(?:BETA)?)", symbol):
        return "developer test script, not a campaign or Adventure Mode script"
    # UIConsoleGameSettings does not select retail arena match types (2–5);
    # brawling and its shared PvP cues are separate. Exclude only these legacy
    # score/announcer cues, not every slot with PVP in its name.
    if re.fullmatch(r"SOUND_(?:UI_PVP_ROUND_(?:BEGINS|ENDS)|PVP_(?:ENTERGAME|TIEGAME|"
                    r"REALGAMESTARTS|(?:START|END)_COUNTDOWN|LOCALPLAYER_(?:ISKILLED|KILLSANOTHER|"
                    r"ASSIST|RESPAWNS|WINS|LOSES)|CALLOUT_(?:ACE|AVENGER|FIRSTKILL|KILLEVENT|"
                    r"KILLSTREAK|MULTIPLE_KILLS|SAVIOR|SURVIVOR)))", symbol):
        return "legacy arena match announcer, not console brawling"
    # Old arena resources have no retail console selector or PS4 arena script.
    # Recomp's optional arena mod already handles the unavailable retail script.
    if re.fullmatch(r"WORLD_PVP_(?:CAOUT_ARENA_01|CRYPT_ARENA_01|KEEP_ARENA|MAZE_ARENA_01|"
                    r"NEPH_ARENA|SEWERS_ARENA)|SCRIPT_PVPARENA|WORLD_PVPARENA", symbol):
        return "legacy PC arena map or script, not the console brawling world"
    if re.fullmatch(r"PARTICLE_PVP_XP_PICKUP|POWERS_PVP_(?:SKIRMISH_BUFF|ROUNDEND_BUFF|BUFF|LEVEL_EQUALIZER_BUFF)|"
                    r"EFFECT_GROUP_POWERUP_(?:ATTACK_SPEED|INVULNERABILITY|STEALTH)", symbol):
        return "legacy arena team score or match buff; not the console duel path"
    # Archive packing uses these only to route two desktop-PC menu worlds.
    if symbol in {"WORLD_START_MENU_WORLD", "WORLD_LOAD_PLAYER_WORLD"}:
        return "PC menu world, only used to partition original archive output"
    if re.fullmatch(r"SOUND_(?:PLATINUM_(?:AWARD|INCREASE|(?:COUNTER|TOAST)_(?:OPEN|CLOSE))|"
                    r"STORE_PURCHASE_SUCCESS)|STRINGLIST_PLATINUM_GENERAL", symbol):
        return "free-to-play platinum/store feature, off in the offline profile"
    # These named enum positions have no runtime consumers or registrations.
    if re.fullmatch(r"ACTOR_CINEMATIC_MODEL_(?:[1-4]|FINAL)|STRINGLIST_BUTTONS|WORLD_PVPARENA_2", symbol):
        return "reserved slot with no registration in the console code"
    if symbol == "POWERS_DUNGEONFINDER_BUFF":
        return "unregistered legacy power; Rift teardown only compares it to active buff IDs"
    # Fixed slots of the PC Battle.net screens. StringListFetch still resolves
    # any supplied named strings directly; this does not disable localization.
    if re.fullmatch(r"STRINGLIST_(?:BNET_(?:ERRORS|GUILD|INGAMEMENU|CHAT|REWARDS)|CREDITS_2017)", symbol):
        return "PC Battle.net interface or credits list, no console fixed-slot consumer"
    if symbol in {"UNK_1134", "UNK_1135"}:
        return "PC Season Journey display camera, separate from the console cameras"
    if symbol in {"TUTORIAL_COOP_GAME", "TUTORIAL_ALT_LEVEL_ADVANCEMENT"}:
        return "PC tutorial fixed slot; console tutorials enumerate their own metadata"
    if re.fullmatch(r"(?:APPEARANCE_NECRO_REVIVE_BILE_CRAWLER|TEXTURE_NECRO_REVIVE_"
                    r"(?:TENTACLE_HORSE|TENTACLE_BEAR|BILE_CRAWLER|BEAST|WESTMARCH_HOUND))_CHINA", symbol):
        return "PC regional cosmetic slots; console uses its separately registered appearances"
    if symbol in {"EFFECT_GROUP_INTERACT_ICON_LEFT", "EFFECT_GROUP_INTERACT_ICON_RIGHT",
                  "EFFECT_GROUP_INTERACT_ICON_NEUTRAL"}:
        return "Switch-only prompt; the desktop overlay selects the PS4 Cross for PlayStation input"
    return None


# These named roles may be empty without losing their underlying gameplay.
# This only applies to a definite catalog miss, not ambiguity or an untyped
# slot. If a typed match is present, register it normally.
OPTIONAL_ABSENCE = {
    "EFFECTGROUP_FALLEN_RESURRECTION": "ragdoll still expires; no disintegration effect",
    "ACTOR_PLAYER_CLICKED": "the click is handled before optional visual feedback",
    "SOUND_COOP_LOOT_LEFT": "co-op loot animation still plays without the left whoosh",
    "SOUND_COOP_LOOT_RIGHT": "co-op loot animation still plays without the right whoosh",
    "EFFECTGROUP_VACUUM_PICKUP": "vacuum still collects items without the burst",
    "EFFECTGROUP_VACUUM_PICKUP_ATTRACTOR": "vacuum still collects items without the motion cue",
    # The generic community event Power applies these feature attributes
    # through CommunityBuffs. Do not alias a dedicated buff to that Power:
    # independent buff teardown must not remove unrelated seasonal effects.
    "UNK_1558": "Kanai power assignment uses the existing community attribute buff",
    "UNK_1561": "fourth Kanai slot uses the existing community attribute buff",
    "EFFECTGROUP_POISON_AURA": "no fixed-slot consumer in the desktop path",
    "EFFECTGROUP_GHOSTLY": "Ghostly behavior uses its own attributes; no fixed-slot consumer",
    "EFFECTGROUP_REINCARNATION_BUFF": "no fixed-slot consumer in the desktop path",
    "EFFECTGROUP_STASH_UPGRADE": "no fixed-slot consumer in the desktop path",
    "EFFECT_GROUP_HERO_RING": "no fixed-slot consumer in the desktop path; player badges are separate",
    "TEXTURE_BLOODSHARD_CAP_INCREASED_ICON": "console uses its Bloodshard Reward dialog instead",
    "STRINGLIST_ACHIEVEMENTS_BETA": "no fixed-slot consumer in the desktop path",
    "STRINGLIST_ACTS": "no fixed-slot consumer; console act names are looked up separately",
    "POWERS_BOGBLIGHT_PUSTULE_SPAWN_PASSIVE": "old test power with no fixed-slot consumer",
    # Audited the PS4 2.7.7 power dispatch and Actor proxy tags. Do not
    # stand in for these with other damage types or summon variants.
    "POWERS_ON_DEATH_HOLY": "absent holy proxy power; normal Holy death visuals use the damage-type path",
    "MONSTER_TRIUNE_SUMMONER_CLONE": "PS4 standard Triune monsters summon their own typed actor variants",
    "MONSTER_ZOMBIE_GHOULSPAWN": "PS4 has no Power contact dispatch for the legacy zombie summon (crawler and vomit are separate)",
}


def policy(symbol, group):
    words = set(symbol.split("_"))
    bucket = "PVP" if "PVP" in words else "MAIN"
    if "DEBUG" in words or "PERFTEST" in words:
        bucket = "TOOLS_AND_TESTING"
    # Eager only for authored desktop boot groups, not every sound/texture in the TOC.
    preload = group in {"GLOBAL_SNO", "GAMEBALANCE_SNO", "FONT_SNO", "SHADER_SNO"}
    return "BUCKET_" + bucket, NO_TRAVERSE if preload else DEFER + " | " + NO_TRAVERSE


def collect_extras(root, catalog):
    """Source order of ActorTags' effect defaults, then the typed preload literals.

    Extra slots have no enum ABI. Use distinct resolved (group, basename) keys, and
    reserve no slot for a missing name, duplicate or inapplicable platform.
    """
    effects = (root / "src/X/Common/TagMaps/ActorTags.cpp").read_text()
    wish = [(("PARTICLE" if key.endswith("_PARTICLE") else "EFFECTGROUP") + "_SNO", name)
            for key, name in re.findall(r'\b(ACTOR_DEFAULT_EFFECT_\w+)\s*=\s*"([^"]+)"\s*;', effects)]
    preloads = (root / "src/X/Client/SNOPreload.cpp").read_text()
    wish.extend(re.findall(r'\b([A-Z_0-9]+_SNO)\s*,\s*"([^"]+)"\s*,\s*SNO_NONE\s*\}', preloads))
    seen = set()
    for group, name in wish:
        path = catalog.names[group].get(name.casefold())
        if path and (group, path) not in seen:
            seen.add((group, path))
            yield group, path


@dataclass
class Result:
    include: str
    missing: dict[str, str]
    critical_missing: list[str]
    registered: int
    excluded: int
    extras: int
    optional_omissions: int

    def checked(self, allow_partial):
        if not allow_partial and (self.missing or self.critical_missing):
            breakdown = "; ".join(f"{sum(v == outcome for v in self.missing.values())} {label}"
                                  for outcome, label in (("absent", "not in input under known spellings"),
                                                         ("no typed spelling", "unmapped"),
                                                         ("ambiguous", "ambiguous")))
            raise IncompleteSNO(f"desktop SNO registration incomplete: {self.registered} resolved; "
                                f"{self.excluded} excluded; {self.optional_omissions} optional omissions; "
                                f"{len(self.missing)} unresolved ({breakdown}); "
                                f"unresolved smoke floor: {', '.join(self.critical_missing) or 'none'}; "
                                "request a preview for details")
        return self.include


def build(root, catalog, origin):
    slots = read_slots((root / "src/X/Common/GlobalSNO.h").read_text())
    out, used, missing, critical_missing = [], set(), {}, []
    registered = excluded = optional_omissions = 0
    for slot in slots:
        key = slot.symbol[len("GLOBALSNO_"):]
        if slot.hint_name is not None:
            g, candidates = catalog.groups.get(slot.hint_group), [slot.hint_name]
        else:
            g, candidates = group_and_spellings(key, catalog.groups)
        if reason := exclusion(key):
            excluded += 1
            out.append(f"    // {slot.symbol}: excluded by desktop platform policy ({reason}).")
            continue
        name, reason = (catalog.match(g, candidates, allow_version=slot.hint_name is None)
                        if g else (None, "no typed spelling"))
        if name is None:
            if reason == "absent" and key not in CRITICAL and key in OPTIONAL_ABSENCE:
                optional_omissions += 1
                out.append(f"    // {slot.symbol}: optional omission ({OPTIONAL_ABSENCE[key]}); remains SNO_NONE.")
                continue
            missing[slot.symbol] = reason
            if key in CRITICAL or re.fullmatch(r"ACTOR_(?:STARTUP|FRONTEND)_\w+_(?:MALE|FEMALE)", key):
                critical_missing.append(slot.symbol)
            out.append(f"    // {slot.symbol}: {reason}; remains SNO_NONE.")
            continue
        if key == "SHADER_SPRITE_DEFAULT" and normal(name) == "spritetransparent":
            out.append("    // Desktop substitute: standard transparent sprite shader for the default 2D draw.")
        if key == "MONSTER_WIZARD_MIRROR_IMAGE":
            out.append("    // Desktop substitute: PS4 Mirror Image actor for the grab's temporary clone.")
        if key == "TEXTURE_BANNER_NAMEPLATE_PATTERN":
            out.append("    // Desktop substitute: PS4's blank banner pattern for nameplates.")
        if key == "TEXTURE_FONTICONS_CONSOLE" and normal(name) == "2duifonticonsps4":
            out.append("    // Desktop PS4 asset profile uses the glyph atlas in that catalog.")
        if key.startswith("ACTOR_FRONTEND_NECROMANCER_") and not name.casefold().endswith("_frontend"):
            out.append("    // Desktop substitute: the corresponding neutral client actor for this frontend model.")
        bucket, flags = policy(key, g)
        out.append(f"    sLookupSNO({PLATFORMS}, {bucket}, {slot.symbol}, {g}, {cpp_string(name)}, {flags});")
        registered += 1
        used.add((g, name))
    extras = 0
    out.append("    int32 nExtrasIndex = NUM_GLOBAL_SNOS;")
    for group, path in collect_extras(root, catalog):
        if (group, path) in used:
            continue
        extras += 1
        out.append(f"    if (sLookupSNO({PLATFORMS}, BUCKET_MAIN, nExtrasIndex, {group}, {cpp_string(path)}, {NO_TRAVERSE})) ++nExtrasIndex;")
    header = [f"// Desktop source: {origin}; {registered}/{len(slots)} fixed slots, {excluded} excluded,",
              f"// {len(missing)} unresolved, {extras} typed extras, {optional_omissions} optional omissions. Not a retail registration list.",
              "// Missing smoke-floor slots: " + (", ".join(critical_missing) or "none") + "."]
    return Result("\n".join(header + out) + "\n", missing, critical_missing, registered, excluded, extras, optional_omissions)


def generate(repo_root: Path, core_toc: bytes, *, allow_partial=False) -> str:
    root = Path(repo_root)
    groups = group_names(root)
    return build(root, Catalog(read_toc(core_toc), groups), "PS4 CoreTOC").checked(allow_partial)


def generate_from_catalog(repo_root: Path, catalog, *, allow_partial=True) -> str:
    root = Path(repo_root)
    if not allow_partial:
        raise IncompleteSNO("archive filenames alone cannot certify CoreTOC membership")
    groups = group_names(root)
    return build(root, Catalog(from_catalog(root, groups, catalog), groups), "PS4 archive names (preview only)").include
