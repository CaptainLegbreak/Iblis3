# SPDX-License-Identifier: MIT
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import desktop_bootstrap as desktop


class DesktopBootstrapTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve() / "repo"
        self.root.mkdir()
        self.assets = Path(scratch.name) / "assets"
        self.assets.mkdir()
        (self.assets / "UI").mkdir()
        (self.assets / "UI/GameHUDPC.ui").write_bytes(b"synthetic")
        (self.root / "config").mkdir()
        (self.root / "config/local_game_data.json").write_text(json.dumps({
            "includes": {"test.inc": None, "issuer_mapping.inc": None},
            "descriptors": {"Test": None},
        }))
        self.include = desktop.include_dir(self.root) / "test.inc"
        self.header = desktop.binding_dir(self.root) / "Test.pb.h"
        self.body = desktop.binding_dir(self.root) / "Test.pb.cc"
        self.marker = desktop.include_dir(self.root) / desktop.MARKER

    def test_real_asset_reader_is_case_insensitive_and_bounded(self):
        assets = desktop.Assets(self.assets)
        self.assertEqual(assets.read(r"ui\GameHudPC.ui"), b"synthetic")
        self.assertEqual(assets.names("UI/"), ["ui/gamehudpc.ui"])
        with self.assertRaisesRegex(ValueError, "missing accessible"):
            assets.read("../asset")

    def test_reject_switch_root(self):
        (self.assets / "romfs").mkdir()
        with self.assertRaisesRegex(ValueError, "staged PS4"):
            desktop.Assets(self.assets)

    def test_preview_never_installs_profile(self):
        preview = self.root / "build/sample"
        with patch.object(desktop, "_component_outputs", return_value={self.include: b"preview"}):
            self.assertEqual(desktop.run(self.root, self.assets, preview=preview, components=("small",)), 1)
        self.assertFalse(self.include.exists())
        self.assertFalse(self.marker.exists())
        self.assertEqual((preview / self.include.relative_to(self.root)).read_bytes(), b"preview")

    def test_missing_inventory_does_not_install_files(self):
        def component(root, assets, name, protoc, preview):
            return {self.include: b"include"} if name == "small" else {}

        with patch.object(desktop, "_component_outputs", side_effect=component):
            with self.assertRaisesRegex(ValueError, "incomplete desktop inventory"):
                desktop.run(self.root, self.assets)
        self.assertFalse(self.include.exists())
        self.assertFalse(self.marker.exists())

    def test_complete_inventory_installs_fingerprints_last(self):
        def component(root, assets, name, protoc, preview):
            if name == "small":
                return {self.include: b"include"}
            if name == "protobuf":
                return {self.header: b"header", self.body: b"translation-unit"}
            return {}

        with patch.object(desktop, "_component_outputs", side_effect=component):
            self.assertEqual(desktop.run(self.root, self.assets), 3)
        marker = json.loads(self.marker.read_text())
        self.assertEqual(marker["profile"], "desktop-v1")
        self.assertEqual(set(marker["files"]), {p.relative_to(self.root).as_posix()
                                               for p in (self.include, self.header, self.body)})
        with self.assertRaisesRegex(ValueError, "fresh decomp worktree"):
            desktop.run(self.root, self.assets)


if __name__ == "__main__":
    unittest.main()
