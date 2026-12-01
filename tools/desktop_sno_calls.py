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
# Small authored aliases for desktop boot. The names describe the role, never a SNO ID.
ROLE_ALIASES = {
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
    "CONSOLE_EVADE": ("POWER", "ConsoleEvade"),
    "CONSOLE_WARP": ("POWER", "ConsoleWarp"),
}
# A smoke floor, not proof of completeness. Every omitted non-excluded slot is also
# independently accounted for; passing this floor does not mark a partial list complete.
CRITICAL = {"GLOBALS", "GB_EXPERIENCE", "GB_EXPERIENCE_ALT", "GB_HANDICAP_LEVELS",
            "WORLD_CONSOLE_FRONT_END", "OBSERVER_CONSOLE_DEFAULT", "ACT_1",
            "FONT_SERIF", "FONT_SANS_SERIF", "SHADER_TEXT", "SHADER_2D_PRIMS",
            "STRINGLIST_GENERAL", "SHADER_SPRITE_DEFAULT"}


def group_and_spellings(key, groups):
    if key in ROLE_ALIASES:
        group, name = ROLE_ALIASES[key]
        return group + "_SNO", [name]
    # These MONSTER slots name an actor, not its monster definition. SpellEffect
    # passes the first two to a summon helper; SanctuaryBrains constructs the
    # last one as SNOName(ACTOR_SNO,...).
    if key in {"MONSTER_SPORE_POD", "MONSTER_ENTANGLING_ROOTS", "MONSTER_ZOMBIE_CRAWLER_A"}:
        return "ACTOR_SNO", [key.removeprefix("MONSTER_")]
    if key == "MONSTER_POWER_PROXY_SEEKER":
        # No typed callsite for this enum. Do not bind it to the same-named
        # monster definition just because the symbol starts with MONSTER.
        return None, []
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
    candidates = [base, key]
    if g == "SHADER_SNO":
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
    if g == "STRINGLIST_SNO" and base.startswith("BNET_"):
        candidates.append(base.replace("BNET_", "Battlenet_", 1))
    if g == "OBSERVER_SNO":
        candidates.extend([base + "_Observer", "Observer_" + base])
    if g == "LIGHT_SNO" and base.startswith("PLAYERLIGHT_"):
        candidates.append("D3" + base)
    if g == "POWER_SNO" and base.startswith("ARCHON_"):
        candidates.append("Wizard_" + base.replace("DISINTEGRATEWAVE", "DISINTEGRATIONWAVE"))
    if g == "EFFECTGROUP_SNO":
        level = re.fullmatch(r"MASSACRE_LEVEL_(\d+)", base)
        if level:
            candidates.append(f"SoundGroup_Console_MassacreLevel_{int(level[1]):02}")
        if base.endswith("_DOT"):
            candidates.append("Master_" + base)
    if g == "TUTORIAL_SNO":
        if base.startswith("CONSOLE_CUBE_"):
            candidates.append("KCube_" + base[13:] + "_Console")
        elif base.startswith("CUBE_"):
            candidates.append("KCube_" + base[5:])
        elif base.startswith("EQUIPMENT_MANAGER_"):
            candidates.append("Armory_" + base.removeprefix("EQUIPMENT_MANAGER_"))
    if g == "SOUND_SNO":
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


def policy(symbol, group):
    words = set(symbol.split("_"))
    if words & {"XBOX360", "XBOXONE", "PS3", "JOYCON"}:
        return None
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

    def checked(self, allow_partial):
        if not allow_partial and (self.missing or self.critical_missing):
            raise IncompleteSNO(f"desktop SNO registration incomplete: {self.registered} resolved; "
                                f"{len(self.missing)} unresolved; unresolved smoke floor: "
                                f"{', '.join(self.critical_missing) or 'none'}; request a preview for details")
        return self.include


def build(root, catalog, origin):
    slots = read_slots((root / "src/X/Common/GlobalSNO.h").read_text())
    out, used, missing, critical_missing = [], set(), {}, []
    registered = excluded = 0
    for slot in slots:
        key = slot.symbol[len("GLOBALSNO_"):]
        if slot.hint_name is not None:
            g, candidates = catalog.groups.get(slot.hint_group), [slot.hint_name]
        else:
            g, candidates = group_and_spellings(key, catalog.groups)
        p = policy(key, g)
        if p is None:
            excluded += 1
            out.append(f"    // {slot.symbol}: excluded by desktop platform policy.")
            continue
        name, reason = (catalog.match(g, candidates, allow_version=slot.hint_name is None)
                        if g else (None, "no typed spelling"))
        if name is None:
            missing[slot.symbol] = reason
            if key in CRITICAL or re.fullmatch(r"ACTOR_(?:STARTUP|FRONTEND)_\w+_(?:MALE|FEMALE)", key):
                critical_missing.append(slot.symbol)
            out.append(f"    // {slot.symbol}: {reason}; remains SNO_NONE.")
            continue
        if key == "SHADER_SPRITE_DEFAULT" and normal(name) == "spritetransparent":
            out.append("    // Desktop substitute: standard transparent sprite shader for the default 2D draw.")
        if key.startswith("ACTOR_FRONTEND_NECROMANCER_") and not name.casefold().endswith("_frontend"):
            out.append("    // Desktop substitute: the corresponding neutral client actor for this frontend model.")
        bucket, flags = p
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
              f"// {len(missing)} unresolved, {extras} typed extras. Not a retail registration list.",
              "// Missing smoke-floor slots: " + (", ".join(critical_missing) or "none") + "."]
    return Result("\n".join(header + out) + "\n", missing, critical_missing, registered, excluded, extras)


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
