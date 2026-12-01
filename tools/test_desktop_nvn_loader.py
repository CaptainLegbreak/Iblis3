"""Run the reconstructed C++ loader against independently generated desktop entries."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from desktop_small_tables import nvn_entry_points

ROOT = Path(__file__).resolve().parents[1]
LOADER = ROOT / "src/NintendoSDK/Include/nvn"
INCLUDE = ROOT / "src/X/Common/generated-game-data/nvn_entry_points.inc"

# Exercise the same loader object the game compiles. Return distinguishable
# pointers in each phase, but never call them with fabricated device arguments.
CPP = r'''
#include "nvn_CppFuncPtrImpl.h"
#include <set>
#include <string>
#include <cstring>
static std::set<std::string> requests;
static void before() {}
static void after() {}
using namespace nvn;
static GenericFuncPtrFunc resolve(const Device *dev, const char *name) {
    if (!requests.insert(name).second) return nullptr;
    if (!std::strcmp(name, "nvnDeviceGetProcAddress"))
        return reinterpret_cast<GenericFuncPtrFunc>(resolve);
    return dev ? after : before;
}
int main() {
    Device device{};
    pfncpp_nvnDeviceGetProcAddress = resolve;
    for (int pass = 0; pass != 2; ++pass) {
        requests.clear();
        nvnLoadCPPProcs(pass ? &device : nullptr, pfncpp_nvnDeviceGetProcAddress);
#define NVN_ENTRY(name) \
        if (requests.count("nvn" #name) != 1 || \
            reinterpret_cast<GenericFuncPtrFunc>(pfncpp_nvn##name) != \
            (std::strcmp(#name, "DeviceGetProcAddress") == 0 ? \
                reinterpret_cast<GenericFuncPtrFunc>(resolve) : (pass ? after : before))) return 1;
#include "nvn_entry_points.inc"
#undef NVN_ENTRY
        if (requests.size() != 516) return 2;
    }
}
'''


class DesktopNvnTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("clang++"), "clang++ is needed to execute the C++ loader")
    def test_two_passes_resolve_every_slot_by_name(self):
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            data = tmp / INCLUDE.name
            data.write_text(nvn_entry_points((LOADER / "nvn_Cpp.h").read_text()))
            # Tell clang to resolve the loader's relative include to this test's
            # data even when the checkout already contains a legacy include.
            overlay = tmp / "overlay.json"
            overlay.write_text(json.dumps({"version": 0, "roots": [{
                "type": "file", "name": str(INCLUDE), "external-contents": str(data),
            }]}))
            src = tmp / "probe.cpp"
            src.write_text(CPP)
            binary = tmp / "probe"
            subprocess.run(["clang++", "-std=c++17", "-ivfsoverlay", str(overlay),
                            "-I", str(LOADER), "-I", str(tmp), str(src), "-o", str(binary)],
                           check=True)
            subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    unittest.main()
