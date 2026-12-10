"""Package regressions: no upstream substitution or mismatched runtime marker."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_fork_preview", ROOT / "scripts/build_fork_preview.py")
packager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packager)


class ForkPackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.component = self.root / "custom_components" / "spaclient"
        shutil.copytree(ROOT / "custom_components" / "spaclient", self.component)

    def test_reproducible_complete_package(self):
        (self.component / "__pycache__").mkdir(exist_ok=True)
        (self.component / "__pycache__" / "ignored.py").write_text("ignored")
        first = packager.build(self.root)
        original = first.read_bytes()
        self.assertEqual(original, packager.build(self.root).read_bytes())
        with ZipFile(first) as archive:
            self.assertIsNone(archive.testzip())
            names = set(archive.namelist())
            self.assertTrue(all(name.startswith("custom_components/spaclient/") for name in names))
            self.assertFalse(any("__pycache__" in name for name in names))
            self.assertTrue(all("custom_components/spaclient/" + name in names for name in packager.REQUIRED))
            manifest = json.loads(archive.read("custom_components/spaclient/manifest.json"))
            self.assertIn(manifest["version"], first.name)

    def test_rejects_upstream_and_version_mismatch(self):
        manifest_path = self.component / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        original = manifest.copy()
        manifest["version"] = "3.6"
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "development fork"):
            packager.build(self.root)
        manifest_path.write_text(json.dumps(original))
        (self.component / "version.py").write_text('CLIENT_VERSION = "0.0.0.dev0"\n')
        with self.assertRaisesRegex(ValueError, "versions differ"):
            packager.build(self.root)

    def test_rejects_missing_physical_contract(self):
        (self.component / "spaclient.py").write_text("class Spa: pass\n")
        with self.assertRaisesRegex(ValueError, "Physical-evidence contract"):
            packager.build(self.root)


if __name__ == "__main__":
    unittest.main()
