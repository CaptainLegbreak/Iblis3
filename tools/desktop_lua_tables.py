"""Build the desktop Hydra Lua registration from native wrappers and script-facing headers.

The wrapper implements the Lua calling convention; its overload dispatchers are the
public commands, while numbered overload implementations are private. No runtime
image, generated table, address inventory or SWIG toolchain is an input.
"""
import re
from pathlib import Path


WRAPPER = "src/X/Server/LuaScript/LuaScriptInterface_wrap.cpp"
# Slot order is part of the compiled wrapper ABI (e.g. NavMeshHandle at 2,
# RequiredMessageHeader at 3, LARGE_INTEGER at 4, pointer to int64 at 7).
# SWIG_MangledTypeQueryModule also binary-searches this list by tag.
TYPES = (
    ("_int64", "int64", None),
    ("_p_ACDID", "ACDID *", None),
    ("_p_NavMeshHandle", "NavMeshHandle *", "NavMeshHandle"),
    ("_p_RequiredMessageHeader", "RequiredMessageHeader *", "RequiredMessageHeader"),
    ("_p__LARGE_INTEGER", "LARGE_INTEGER *|_LARGE_INTEGER *", "LARGE_INTEGER"),
    ("_p_char", "char *", None),
    ("_p_int", "int *", None),
    ("_p_int64", "int64 *", None),
    ("_p_short", "short *", None),
    ("_p_unsigned_char", "unsigned char *", None),
    ("_p_unsigned_int", "unsigned int *", None),
    ("_p_unsigned_short", "unsigned short *", None),
)
# In addition to the dedicated *Swig.h headers, ScriptUtil exposes common IDs,
# limits and its default integer argument.
EXTRA_HEADERS = ("src/X/Common/CommonTypes.h", "src/X/Server/LuaScript/ScriptUtil.h")
DEFINITION = re.compile(r'^\s*static\s+int\s+_wrap_(\w+)\s*\(\s*lua_State\s*\*\s*\w+\s*\)\s*\{', re.M)
OVERLOAD = re.compile(r'(.+)__SWIG_\d+$')
COMMENTS = re.compile(r'/\*.*?\*/|//[^\n]*', re.S)
ENUM = re.compile(r'\benum\s*(?:[A-Za-z_]\w*\s*)?\{([^{}]*)\}\s*;', re.S)
NAME = r'[A-Za-z_][A-Za-z_0-9]*'
LITERAL = r'-?(?:0[xX][0-9A-Fa-f]+|[0-9]+)'


def wrappers(source):
    names = DEFINITION.findall(COMMENTS.sub(" ", source))
    if not names or len(names) != len(set(names)):
        raise ValueError("expected unique Lua wrapper definitions")
    public = {name for name in names if not OVERLOAD.fullmatch(name)}
    for name in names:
        m = OVERLOAD.fullmatch(name)
        if m and m[1] not in public:
            raise ValueError(f"no public dispatcher for {name}")
    return sorted(public)


def constants_from_header(text):
    """Script headers currently use simple integral enums. Fail on new expressions."""
    for block in ENUM.findall(COMMENTS.sub(" ", text)):
        value = -1
        for item in filter(None, (part.strip() for part in block.split(","))):
            m = re.fullmatch(rf'({NAME})(?:\s*=\s*({LITERAL})[uUlL]*)?', item)
            if not m:
                raise ValueError(f"unsupported script enum declaration: {item!r}")
            value = int(m[2], 0) if m[2] else value + 1
            yield m[1], value


def read_constants(root):
    headers = sorted((root / "src/X").rglob("*Swig.h")) + [root / h for h in EXTRA_HEADERS]
    if not any(path.name == "FastAttribConstantsSwig.h" for path in headers):
        raise ValueError("missing script attribute declarations")
    values = {}
    for path in headers:
        for name, value in constants_from_header(path.read_text()):
            if name in values and values[name] != value:
                raise ValueError(f"conflicting script enum {name} in {path.name}")
            values[name] = value
    def read(relative):
        return COMMENTS.sub(" ", (root / relative).read_text())

    def add(name, value):
        if name in values and values[name] != value:
            raise ValueError(f"conflicting Lua name: {name}")
        values[name] = value

    # ScriptUtil exposes MonsterFamily, MonsterRarity, SNO and GBID. The
    # script headers omit parts of those enums; their native owners do not.
    files = (("src/X/Common/SNO/SymbolicValue.cpp", r"MF_\w+"),
             ("src/X/Common/ActorCommonData.h", r"MR_\w+"),
             ("src/X/Common/SNO/SNOFiles.h", r"SNO_NONE|INVALID_SNO"),
             ("src/X/Common/GameBalance.h", r"GBID_NONE|INVALID_GBID"))
    for relative, pattern in files:
        found = re.findall(rf'\b({pattern})\s*=\s*({LITERAL})\s*[,;]', read(relative))
        if not found:
            raise ValueError(f"missing Lua constants in {relative}")
        for name, value in found:
            add(name, int(value, 0))
    for name, value in re.findall(r'^#define (TRUE|FALSE) (\d+)\s*$', read("src/X/Sigma/SigmaTypes.h"), re.M):
        add(name, int(value))

    # PowerGetMonsterFormulaValue takes an *index*, not a tag. Get both from
    # the native dispatch that translates it back to the monster tag.
    cases = re.findall(r'case\s+(\d+)\s*:\s*return\s+TAG_MONSTER_(GENERIC_\w+)\s*;',
                       read("src/X/Server/Powers/PowersSwig.cpp"))
    if not cases or sorted(int(i) for i, _ in cases) != list(range(len(cases))):
        raise ValueError("incomplete or ambiguous monster formula dispatch")
    for index, name in cases:
        add(name, int(index))

    symbolic = read("src/X/Common/SNO/SymbolicValue.cpp")
    block = re.search(r'const SymbolicEntry gChallengeTypes\[\d+\]\s*=\s*\{(.*?)\};', symbolic, re.S)
    if not block:
        raise ValueError("missing named challenge types")
    challenge = re.findall(r'\{\s*(-?\d+),\s*"([- a-zA-Z]+)"\s*\}', block[1])
    for number, label in challenge:
        add("CHALLENGE_TYPE_" + label.strip(" -").replace(" ", "_").upper(), int(number))
    add("NUM_CHALLENGE_TYPES", max(int(n) for n, _ in challenge) + 1)
    # Independently specified by native callers rather than a Lua data table:
    # ActorGetMonsterFamily returns -1 for invalid actors; the wheel step is
    # INPUT_WHEEL_DELTA; PowerHelper initializes its default DOT payload to
    # 0x10000, and the default used by PowerComputeDestination callers is 10.0.
    add("MF_INVALID", -1)
    add("WHEEL_DELTA", 120)
    add("DEFAULT_DOT_MAX_STACK_COUNT", 0x10000)
    add("DEFAULT_DESTINATION_SEARCH_RADIUS_MAX", 10.0)
    return values


def render(commands, constants):
    lines = ["// Desktop registration generated from the native Lua interface.",
             f"static swig_module_info swig_module = {{swig_types,{len(TYPES)},0,0,0,0}};",
             f'static_assert(sizeof(swig_types)/sizeof(*swig_types) == {len(TYPES)+1}, "type slots changed");']
    def table(kind, name, rows):
        lines.append(f"static {kind} {name}[] = {{")
        lines.extend("    {" + row + "}," for row in rows)
        lines.append("    {}\n};")
    commands = sorted(commands)
    cmdset = set(commands)
    vars_ = {name[:-4] for name in commands if name.endswith("_get") and name[:-4].isupper()}
    for i, (_, _, cls) in enumerate(TYPES):
        if not cls:
            continue
        members = [n[len(cls)+1:] for n in commands if n.startswith(cls + "_")]
        attrs = {x[:-4] for x in members if x.endswith(("_get", "_set"))}
        if not attrs:
            raise ValueError(f"no wrapped fields for {cls}")
        accessors = []
        for attr in sorted(attrs):
            get, put = cls + "_" + attr + "_get", cls + "_" + attr + "_set"
            if get not in cmdset:
                raise ValueError(f"no getter for {cls}.{attr}")
            accessors.append(f'"{attr}",_wrap_{get},' + (f'_wrap_{put}' if put in cmdset else "0"))
        methods = [f'"{m}",_wrap_{cls}_{m}' for m in members if not m.endswith(("_get", "_set"))]
        prefix = "desktop_" + cls
        table("swig_lua_method", prefix + "_methods", methods)
        table("swig_lua_attribute", prefix + "_attrs", accessors)
        lines.append(f"static swig_lua_class *{prefix}_bases[] = {{0}};")
        lines.append(f'static swig_lua_class {prefix} = {{"{cls}",&swig_types[{i}],0,0,'
                     f'{prefix}_methods,{prefix}_attrs,{prefix}_bases}};')

    table("const luaL_Reg", "swig_commands", [f'"{n}",_wrap_{n}' for n in commands])
    table("swig_lua_var_info", "swig_variables", [f'"{v}",_wrap_{v}_get,0' for v in sorted(vars_)])
    table("swig_lua_const_info", "swig_constants", [
        (f'2,const_cast<char *>("{name}"),0,{value},0,0' if isinstance(value, float)
         else f'1,const_cast<char *>("{name}"),{value},0,0,0')
        for name, value in sorted(constants.items())])

    types, casts = [], []
    for tag, label, cls in TYPES:
        t, c = "desktop_type" + tag, "desktop_cast" + tag
        cd = "&desktop_" + cls if cls else "0"
        lines.append(f'static swig_type_info {t} = {{"{tag}","{label}",0,0,{cd},0}};')
        table("swig_cast_info", c, ["&" + t + ",0,0,0"])
        types.append("&" + t)
        casts.append(c)
    lines += ["static swig_type_info *swig_type_initial[] = {" + ",".join(types) + "};",
              "static swig_cast_info *swig_cast_initial[] = {" + ",".join(casts) + "};"]
    return "\n".join(lines) + "\n"


def generate(repo_root, *, allow_partial=False):
    if not allow_partial:
        raise ValueError("desktop Lua constants are not fully audited; preview generation only")
    root = Path(repo_root)
    return {"lua_tables.inc": render(wrappers((root / WRAPPER).read_text()), read_constants(root))}
