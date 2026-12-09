// PC 99920 candidate: FastAttribute key helpers.
// Bodies follow src/X/Common/Attributes/FastAttribute.cpp; the key type is reduced to what
// these functions need so the file compiles on its own with MSVC.
// Targets (data/pc-99920/functions.csv): KeyGetAttrib 0x77c4e0, KeyGetParam 0x77c530,
// MakeAttribKey 0x77c580 (all leaf functions: pass --size to pc_match.py compare).
typedef int int32;
typedef unsigned int uint32;
typedef int32 Attrib;

struct FastAttribKey {  // size 0x4; user-written constructors make MSVC return it by hidden pointer
    FastAttribKey() {}
    FastAttribKey(Attrib eAttrib) { nValue = eAttrib | 0xfffff000; }
    int32 nValue;
};

FastAttribKey MakeAttribKey(Attrib eAttrib, int32 nParam) {
    FastAttribKey tRetval;
    tRetval.nValue = eAttrib | (nParam << 12);
    return tRetval;
}

Attrib KeyGetAttrib(FastAttribKey tKey) { return tKey.nValue & 0xfff; }

// The Switch source is uint32(tKey.nValue) >> 12, which MSVC would emit as shr. The PC code
// is sar 12 / and 0xfffff, so this candidate starts from that form instead.
int32 KeyGetParam(FastAttribKey tKey) { return (tKey.nValue >> 12) & 0xfffff; }
