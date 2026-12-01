"""Desktop save format v1. No console executable, descriptors, or saves are inputs."""
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

SCHEMA_DIR = "tools/desktop-save-v1"

# FastAttribKey has a 12-bit attribute and a 20-bit parameter. Use distinct
# wire key spaces: 0x1xx account-wide, 0x2xx partition, 0x050-0x06a hero. ASM_ALL
# is the union, not a fourth set of key numbers. Entries are explicitly
# numbered. Never renumber, recycle a key, or silently change a row's scope.
ACCOUNT = {
    0x101: "STASH_TABS_REWARDED_FROM_SEASONS",
    0x102: "LAST_POSTED_SEASONAL_ACHIEVEMENT_POINTS",
    0x103: "CURRENCIES_DISCOVERED",
    0x104: "PLATINUM_CAP_REMAINING",
    0x105: "PLATINUM_CAP_LAST_GAIN",
    0x106: "LAST_BOSS_KILL_TIME",
    0x107: "LAST_BOUNTY_COMPLETE_TIME",
    0x108: "LAST_TREASURE_GOBLIN_KILL_TIME",
    0x109: "COSMETIC_PORTRAIT_FRAME",
    0x10a: "LAST_COSMETIC_PET",
}
PARTITION = {
    0x201: "SHARED_STASH_SLOTS",
    0x202: "STASH_TABS_PURCHASED_WITH_GOLD",
    0x203: "ALT_LEVEL",
    0x204: "ALT_EXPERIENCE_NEXT_LO",
    0x205: "ALT_EXPERIENCE_NEXT_HI",
    0x206: "HIGHEST_SOLO_RIFT_LEVEL",
    0x207: "HIGHEST_UNLOCKED_RIFT_LEVEL",
    0x208: "TIERED_RIFT_PRIMAL_RECEIVED",
    0x209: "DARK_ALCHEMY_UNLOCKED_NODES",
    0x20a: "ELIGIBLE_FOR_WEEKLY_CHALLENGE_REWARD",
    0x20b: "RECEIVED_SEASONAL_LEGENDARY",
    0x20c: "PLATINUM_LAST_SIGNIFICANT_KILL",
    0x20d: "GOLD",
}
HERO = {
    # UIConsoleHeroCreate seeds the demo with -4016: parameter -1, low 12 bits 80.
    0x050: "LEVEL",
    0x051: "EXPERIENCE_NEXT_LO",
    0x052: "EXPERIENCE_NEXT_HI",
    0x053: "REST_EXPERIENCE_LO",
    0x054: "REST_EXPERIENCE_HI",
    0x055: "DEATH_COUNT",
    0x056: "SKILL",
    0x057: "ITEM_UNLUCKY_BONUS_SECS",
    0x058: "HIGHEST_HERO_SOLO_RIFT_LEVEL",
    0x059: "LAST_RIFT_STARTED_LEVEL",
    0x05a: "PARAGON_BONUS",
    0x05b: "HITPOINTS_CUR",
    0x05c: "RESOURCE_CUR",
    0x05d: "BACKPACK_SLOTS",
    0x05e: "CONVERSATION_HEARD_COUNT",
    0x05f: "KILL_COUNT_RECORD",
    0x060: "SINGLE_ATTACK_RECORD",
    0x061: "ENVIRONMENT_ATTACK_RECORD",
    0x062: "OBJECT_DESTRUCTION_RECORD",
    0x063: "NEPHALEM_GLORY_DURATION_RECORD",
    0x064: "CURRENT_COSMETIC_EFFECT",
    0x065: "CURRENT_COSMETIC_PET",
    0x066: "PVP_KILLS",
    0x067: "PVP_DEATHS",
    0x068: "PVP_TEAMDEATHMATCH_GAMES_PLAYED",
    0x069: "ITEM_REST_BONUS_POOL",
    0x06a: "HAS_DROPPED_SPECIAL_LOOT",
}


def attribute_includes(root):
    root = Path(root)
    enums = (root / "src/X/Common/Attributes/FastAttribConstantsSwig.h").read_text()
    known = set(re.findall(r"^\s*ATTRIBUTE_(\w+)\s*=\s*\d+,", enums, re.M))
    seen = set()
    for prefix, size, rows in [(1, 10, ACCOUNT), (2, 13, PARTITION), (0, 27, HERO)]:
        if len(rows) != size or any(k >> 8 != prefix or not k & 255 for k in rows):
            raise ValueError("desktop v1 save-key space or source array capacity changed")
        for name in rows.values():
            if name not in known or name in seen:
                raise ValueError(f"unrecognized or duplicate attribute: {name}")
            seen.add(name)
    def render(rows):
        return "".join(f"    {{ {key}, ATTRIBUTE_{name} }},\n" for key, name in sorted(rows.items()))
    return {"account_attribs.inc": render({**ACCOUNT, **PARTITION}),
            "account_wide_attribs.inc": render(ACCOUNT),
            "partition_attribs.inc": render(PARTITION),
            "hero_attribs.inc": render(HERO)}


# Some game structs embed a protobuf message by value. These envelopes
# are pinned by the *2.7.7 callers' adjacent fields*, not by a retail schema.
# The reserve lives after all C++ data fields and is not part of its wire data.
# If a new authored field grows the class, the assertion refuses the build.
# Re-evaluate each envelope independently; never suppress a caller's checks.
_ENVELOPES = {
    # PlayerResolveData::tAccountDefinition +0xa0, tHeroDefinition +0x198.
    # Online.h PartyMember::tAccountDigest at +0x158 to end 0x1d8:
    # 8 bytes optional engagement/alignment, then a 0x78-byte digest.
    "Account.pb.h": [("Account.SavedDefinition", 0xf8, 72), ("Account.Digest", 0x78, 48)],
    # InactiveItemMarker::tItemGenerator +0x40, nGoldAmount +0x130.
    "Items.pb.h": [("Items.Generator", 0xf0, 16)],
    # PlayerResolver::m_tRiftSnapshot +0xc48, m_uResolveOptions +0xcb0.
    # ConsoleRiftEndScreenGlobals::m_tMyScore at +0x108 to end 0x158.
    # GameParams ends with ChallengeData and WeeklyChallengeData; together
    # 0x80 in both Online.h and UIConsoleGameSettings.cpp. The two tracked
    # package layout assertions independently specify a 0x40 envelope each.
    "Leaderboard.pb.h": [("Leaderboard.RiftSnapshot", 0x68, 8),
                         ("Leaderboard.WeeklyChallengeData", 0x40, 16),
                         ("Leaderboard.Score", 0x50, 8)],
    "ChallengeRifts.pb.h": [("ChallengeRifts.ChallengeData", 0x40, 8)],
    # MailService.cpp MailInternal::m_tContents +0xe8 to end 0x138.
    "ConsoleMail.pb.h": [("Console.MailItem", 0x50, 8)],
    # UIQuestComplete.h: QuestReward is the only data member of UIBountyReward.
    "Quest.pb.h": [("Quests.QuestReward", 0x58, 8)],
    # UIConsoleRiftEndScreen.cpp: m_tRiftEndScreenInfo +0x08 to +0x88.
    "GameMessage.pb.h": [("GameMessage.RiftEndScreenInfo", 0x80, 24)],
}


def host_envelopes(name, text):
    for qualified, size, reserve in _ENVELOPES.get(name, ()):
        cls = qualified.rsplit(".", 1)[1]
        marker = f"  static {cls}* default_instance_;\n}};"
        if text.count(marker) != 1:
            raise ValueError(f"protoc class end not unique: {qualified}")
        # An aligned tail does not consume unmodelled tail padding. Make its
        # size explicit so all consumers see the same object representation.
        replacement = (f"  static {cls}* default_instance_;\n"
                       f"  alignas(8) unsigned char desktop_abi_reserve_[{reserve}];\n}};\n"
                       f'static_assert(sizeof({cls}) == {size}, "desktop ABI: {qualified}");')
        text = text.replace(marker, replacement)
    return text


def generate_bindings(root, protoc):
    """Compile only authored schema files. Return adapted output without installing it."""
    from bootstrap_game_data import adapt
    root = Path(root)
    schema_dir = (root / SCHEMA_DIR).resolve()
    schemas = sorted(schema_dir.glob("*.proto"))
    if not schemas:
        raise ValueError(f"no desktop save schemas in {schema_dir}")
    resolved = shutil.which(str(protoc))
    if not resolved:
        raise ValueError(f"protoc executable not found: {protoc}")
    protoc = Path(resolved).resolve()
    version = subprocess.check_output([str(protoc), "--version"], text=True).strip()
    if version != "libprotoc 2.6.0":
        raise ValueError(f"expected libprotoc 2.6.0, found {version}")
    outputs = {}
    with TemporaryDirectory() as name:
        stage = Path(name)
        subprocess.run([str(protoc), "-I.", "--cpp_out=" + str(stage),
                        *[p.name for p in schemas]], cwd=schema_dir, check=True)
        for schema in schemas:
            for ext in ("cc", "h"):
                filename = f"{schema.stem}.pb.{ext}"
                target = root / "src/X/Common/Protobuf" / filename
                content = adapt(target, (stage / filename).read_text(),
                                "desktop-save-v1/", layout_checks=False)
                outputs[target] = host_envelopes(filename, content).encode()
    return outputs
