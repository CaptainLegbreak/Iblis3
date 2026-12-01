"""Small offline 2.7.7 tables. Reads project source and a user-provided PS4 UI asset.

No console binaries, SDKs, baseline includes or archives are needed. The returned
strings belong in the ignored generated-game-data directory, not in source control.
"""
import json
import re
import struct
from pathlib import Path


def _span(blob, offset, size):
    if offset > len(blob) or size > len(blob) - offset:
        raise ValueError("GameHUDPC.ui: out-of-range serialized data")
    return blob[offset:offset + size]


def hotbar_anchors(ui):
    """Resolve the four keyboard hotbar controls, independently of their order in the asset."""
    if len(ui) < 44:
        raise ValueError("GameHUDPC.ui: truncated definition")
    body = memoryview(ui)[16:]
    count, offset, size = struct.unpack_from("<III", body, 16)
    stride = 0x170  # UIDialogDefinition.h: sizeof(UIControlData)
    if not count or size != count * stride:
        raise ValueError("GameHUDPC.ui: unexpected control table")
    controls = _span(body, offset, size)

    def string(row, field):
        off, length = struct.unpack_from("<II", controls, row + field)
        if not length:
            return b""
        data = bytes(_span(body, off, length))
        if not data.endswith(b"\x00") or b"\x00" in data[:-1]:
            raise ValueError("GameHUDPC.ui: invalid control string")
        return data[:-1]

    anchors = {}
    for row in range(0, size, stride):
        name = string(row, 0x10)
        match = re.fullmatch(rb"game_skill_hotbar_([1-4])", name)
        if match:
            button = int(match[1]) + 1
            parent = string(row, 0x28)
            if button in anchors or not re.fullmatch(rb"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*", parent):
                raise ValueError("GameHUDPC.ui: duplicate hotbar control or invalid parent")
            anchors[button] = "Root.NormalLayer." + (parent + b"." + name).decode("ascii")
    if len(anchors) != 4:
        raise ValueError("GameHUDPC.ui: expected four distinct hotbar controls")
    return "".join(f"    case {i}: return {json.dumps(path)};\n" for i, path in sorted(anchors.items()))


def nvn_entry_points(header):
    """Extract only the public procedure identifiers, not the declarations or signatures."""
    names = set()
    for line in header.splitlines():
        line = line.split("//", 1)[0].strip()
        if not line.startswith("extern ") or "pfncpp_nvn" not in line:
            continue
        m = re.fullmatch(r"extern\s+(?:nvn::)?(\w+)Func\s+pfncpp_nvn([A-Z][A-Za-z0-9]*)\s*;", line)
        if not m or m[1] != m[2] or m[2] in names:
            raise ValueError("ambiguous NVN procedure declaration: " + line)
        names.add(m[2])
    if "DeviceGetProcAddress" not in names:
        raise ValueError("missing DeviceGetProcAddress bootstrap procedure")
    # The resolver dispatches by exact name, not by index. Stable and independent
    # of which translation unit first needed a declaration in the tracked header.
    return "".join(f"NVN_ENTRY({n})\n" for n in sorted(names))


def _enum(source, prefix):
    pattern = rf"^\s*{prefix}([A-Z0-9_]+)\s*=\s*(-?[0-9]+)\s*,"
    return {name: int(value) for name, value in re.findall(pattern, source, flags=re.M)}


# Desktop palette, by semantic role (not the console's RGBA data). Named entries
# keep incidental declaration order changes from shifting the rest of the table.
_COLORS = {
    "WHITE": "ffffff", "RED": "f44336", "DARKRED": "a62635", "GREEN": "56d45f",
    "BLUE": "599dff", "GOLD": "edc257", "GREY": "a0a0a0", "LIGHTGREY": "d4d4d4",
    "ORANGE": "ff923d", "YELLOW": "ffe35a", "PALEYELLOW": "fff3ad",
    "WHISPER": "e9a7f3", "BONUS": "7aa6ff", "CURSE": "e66b70",
    "RARE": "f9df58", "LEGENDARY": "ffa949", "COLLECTIBLE": "77dad5",
    "ENCHANTED": "86adff", "QUEST": "e4b95e", "EPIC": "c091fa",
    "SPECIAL_ITEM": "94e3ba", "SYSTEM": "f5d98a", "LINKS": "93c3ff",
    "ERROR": "ff6866", "LOOT_SALVAGE": "cdc4b2", "BNET_WHISPER": "85caff",
    "PARTY": "91c9ff", "YELL": "ffa37d", "QUEST_LOG": "f5d789",
    "PRIVATE_CONVERSATION": "e6b4f3", "GUILD": "83da99", "GUILD_OFFICER": "69c68b",
    "GROUP": "9ad8c2", "GROUP_OFFICER": "85c7b4", "COMBAT_WARNING": "ff8055",
    "BNET_PUBLIC_CHAT": "c5d6ec", "PVP_LOCAL_PLAYER": "74cfff",
    "PARTYGUIDE": "a9d9ff", "SIDEKICKED": "b4d8bc", "SPECIAL_REAGENT": "80d6cd",
}


def font_colors(header):
    spec = _enum(header, "FONTCOLOR_")
    rows = {spec[name]: bytes.fromhex(rgb) + b"\xff" for name, rgb in _COLORS.items()}
    if len(_COLORS) != spec["LAST"] or set(rows) != set(range(spec["LAST"])):
        raise ValueError("font specifier ordinals do not match the desktop palette")
    return "".join("    RGBAColor(%s),\n" % ", ".join(f"0x{x:02x}" for x in rows[i])
                   for i in range(len(rows)))


# Group errors by the meaning of the *actor warning sound* in ActorTags.h.
# Do not invent a voice when the cause isn't expressible with a known sound.
_VOICES = {
    "UNUSABLE_IN_AREA": ("POWER_UNUSABLE_IN_AREA",),
    "INVALID_TARGET": ("POWER_INVALID_TARGET",),
    "NOT_ENOUGH_HEALTH": ("POWER_NOT_ENOUGH_HEALTH",),
    "NOT_ENOUGH_CHARGES": ("POWER_NOT_ENOUGH_CHARGES",),
    "NOT_ENOUGH_RESOURCE": tuple("POWER_NOT_ENOUGH_" + r for r in
                                 ("MANA", "ARCANUM", "FURY", "SPIRIT", "HATRED", "FAITH", "ESSENCE")),
    "NOT_ENOUGH_SECONDARY_RESOURCE": ("POWER_NOT_ENOUGH_DISCIPLINE",),
    "IN_TOWN": ("POWER_IN_TOWN",),
    "IN_COOLDOWN": ("POWER_IN_COOLDOWN",),
    "ITEM_REQUIREMENTS": ("IARESULT_PLAYER_DOESNT_MEET_ITEM_REQUIREMENTS",),
    "ITEM_CLASS": ("IARESULT_PLAYER_IS_WRONG_CLASS_FOR_ITEM",),
    "ITEM_UNIDENTIFIED": ("IARESULT_CANT_EQUIP_UNIDENTIFIED_ITEM",),
    "ITEM_LEVEL": ("IARESULT_PLAYER_DOESNT_MEET_ITEM_LEVEL", "IARESULT_HIRELING_DOESNT_MEET_ITEM_LEVEL"),
    "CANT_PICKUP": ("PICKUP_FAILED", "PICKUP_NO_SUITABLE_SLOT", "IARESULT_NOT_ENOUGH_ROOM"),
    "BELONGS_TO_OTHER": ("PICKUP_BELONGS_TO_OTHER",),
    "INSUFFICIENT_FUNDS": ("INSUFFICIENT_FUNDS",),
    "INSUFFICIENT_FUNDS_SPECIAL_CURRENCY": ("INSUFFICIENT_FUNDS_BLOODSHARDS", "INSUFFICIENT_FUNDS_PLATINUM"),
    "CANT_USE": ("POWER_UNUSABLE_GENERIC", "IARESULT_HIRELING_CANT_USE_ITEM"),
}


def error_sounds(player_header, tag_header):
    errors = _enum(player_header, "GAMEERROR_")
    tags = _enum(tag_header, "TAG_ACTOR_WARNING_")
    silent = 0xffffffff  # UIGame::DisplayError's no-sound sentinel, not tag 0
    rows = [silent] * errors["COUNT"]
    for tag, causes in _VOICES.items():
        for cause in causes:
            index = errors[cause]
            if not 0 <= index < len(rows) or rows[index] != silent:
                raise ValueError("invalid or repeated voiced error: " + cause)
            rows[index] = tags[tag]
    return "".join("    " + ", ".join(map(str, rows[i:i+10])) + ",\n"
                   for i in range(0, len(rows), 10))


def generate(repo_root: Path, hud_ui: bytes):
    """Return all five ignored include bodies; hud_ui includes its 16-byte SNO header."""
    common = repo_root / "src/X/Common"
    # Mirror Image chooses one of three signature powers. Shock Pulse is the
    # desktop substitute for Charged Bolt, which is absent in PS4 2.7.7.
    attacks = ("Wizard_MagicMissile", "Wizard_ShockPulse", "Wizard_SpectralBlade")
    return {
        "hotbar_anchors.inc": hotbar_anchors(hud_ui),
        "nvn_entry_points.inc": nvn_entry_points((repo_root / "src/NintendoSDK/Include/nvn/nvn_Cpp.h").read_text()),
        "mirror_attacks.inc": "".join(f"        {json.dumps(name)},\n" for name in attacks),
        "font_colors.inc": font_colors((common / "UserInterface/FontDefinition.h").read_text()),
        "error_sounds.inc": error_sounds((common / "Player.h").read_text(), (common / "TagMaps/ActorTags.h").read_text()),
    }
