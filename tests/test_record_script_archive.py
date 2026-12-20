import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    AssetBundle,
    BuildError,
    InstallError,
    Installer,
    MemoryAssetSource,
    build_mod,
    load_staged_build,
    preflight_mod,
    stage_build,
)
from moonanchor.adapters.record import (
    AssetCatalog,
    PatchPakError,
    ProfileError,
    RecordProfile,
    RepakCli,
    SCRIPT_ARCHIVE_TARGET,
    ScriptArchiveAssetSource,
    ScriptArchiveError,
    build_patch_pak,
    record_registry,
)


def make_record_root(root):
    files = {
        "Record/Binaries/Win64/Record-Win64-Shipping.exe": b"exe",
        "Record/Content/Paks/Record-WindowsNoEditor.pak": b"pak",
        "Record/Content/Script.uep": b"original-script-archive",
        "Record/Content/Data/Keep.bin": b"unrelated",
    }
    for relative, data in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return files


def write_script_manifest(root, replacement, *, mod_id="script-route-test"):
    content_dir = root / "content"
    content_dir.mkdir(parents=True, exist_ok=True)
    (content_dir / "notes.json").write_text(
        json.dumps(
            {"title": "Script route", "description": "Synthetic script route test."}
        ),
        encoding="utf-8",
    )
    payload = root / "raw" / "Script.uep"
    payload.parent.mkdir(parents=True, exist_ok=True)
    payload.write_bytes(replacement)
    manifest = root / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "format_version": "1.2.0",
                "id": mod_id,
                "content": ["content/notes.json"],
                "operations": [
                    {
                        "op": "raw.replace_asset",
                        "target": SCRIPT_ARCHIVE_TARGET,
                        "params": {"files": {"Script.uep": "raw/Script.uep"}},
                    }
                ],
                "payloads": [
                    {
                        "path": "raw/Script.uep",
                        "sha256": hashlib.sha256(replacement).hexdigest(),
                        "size": len(replacement),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return manifest


class ScriptArchiveSourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.script = self.base / "Script.uep"
        self.script.write_bytes(b"script-bytes")
        self.inner = MemoryAssetSource(
            {
                "Record/Data/DT_Test.uasset": AssetBundle(
                    {"DT_Test.uasset": b"asset-bytes"}
                )
            }
        )

    def test_opt_in_source_exposes_read_only_script_target(self):
        source = ScriptArchiveAssetSource(self.inner, self.script)
        infos = tuple(source.list_assets())
        self.assertEqual(
            [info.path for info in infos],
            ["Record/Data/DT_Test.uasset", SCRIPT_ARCHIVE_TARGET],
        )
        script_info = infos[-1]
        self.assertEqual(script_info.size, len(b"script-bytes"))
        self.assertEqual(
            source.read_asset(SCRIPT_ARCHIVE_TARGET).files,
            {"Script.uep": b"script-bytes"},
        )
        self.assertEqual(
            source.read_asset("Record/Data/DT_Test.uasset").files,
            {"DT_Test.uasset": b"asset-bytes"},
        )

    def test_invalid_source_configuration_and_unsafe_archive_fail_closed(self):
        with self.assertRaises(ScriptArchiveError):
            ScriptArchiveAssetSource(object(), self.script)
        for value in ("", None, b"bytes"):
            with self.subTest(script_path=value):
                with self.assertRaises(ScriptArchiveError):
                    ScriptArchiveAssetSource(self.inner, value)
        with self.assertRaises(ScriptArchiveError):
            ScriptArchiveAssetSource(self.inner, self.script, max_bytes=True)
        with self.assertRaises(ScriptArchiveError):
            ScriptArchiveAssetSource(self.inner, self.script, max_bytes=-1)

        missing = ScriptArchiveAssetSource(self.inner, self.base / "missing.uep")
        with self.assertRaises(ScriptArchiveError):
            tuple(missing.list_assets())
        with self.assertRaises(ScriptArchiveError):
            missing.read_asset(SCRIPT_ARCHIVE_TARGET)

        directory = ScriptArchiveAssetSource(self.inner, self.base)
        with self.assertRaises(ScriptArchiveError):
            directory.read_asset(SCRIPT_ARCHIVE_TARGET)

        oversized = ScriptArchiveAssetSource(
            self.inner, self.script, max_bytes=4
        )
        with self.assertRaises(ScriptArchiveError):
            tuple(oversized.list_assets())
        with self.assertRaises(ScriptArchiveError):
            oversized.read_asset(SCRIPT_ARCHIVE_TARGET)

    def test_rejects_base_source_already_listing_script_target(self):
        base = MemoryAssetSource(
            {SCRIPT_ARCHIVE_TARGET: AssetBundle({"Script.uep": b"other"})}
        )
        source = ScriptArchiveAssetSource(base, self.script)
        with self.assertRaises(ScriptArchiveError) as ctx:
            tuple(source.list_assets())
        self.assertIn("already lists", str(ctx.exception))

    def test_rejects_symlinked_archive(self):
        link = self.base / "Script-link.uep"
        try:
            os.symlink(self.script, link)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"symlink creation unavailable: {exc}")
        source = ScriptArchiveAssetSource(self.inner, link)
        with self.assertRaises(ScriptArchiveError) as ctx:
            source.read_asset(SCRIPT_ARCHIVE_TARGET)
        self.assertIn("link", str(ctx.exception))

    def test_profile_opt_in_is_explicit_and_default_excludes_script_target(self):
        root = self.base / "game"
        root.mkdir()
        make_record_root(root)
        cache = self.base / "cache"
        catalog = AssetCatalog.from_listing("Record/Content/Data/Keep.bin\n")
        profile = RecordProfile(root, cache_root=cache, catalog=catalog)

        default_source = profile.asset_source()
        self.assertNotIn(
            SCRIPT_ARCHIVE_TARGET,
            [info.path for info in default_source.list_assets()],
        )
        opted_in = profile.asset_source(include_script_archive=True)
        self.assertIsInstance(opted_in, ScriptArchiveAssetSource)
        paths = [info.path for info in opted_in.list_assets()]
        self.assertIn(SCRIPT_ARCHIVE_TARGET, paths)
        self.assertEqual(
            opted_in.read_asset(SCRIPT_ARCHIVE_TARGET).files,
            {"Script.uep": b"original-script-archive"},
        )
        with self.assertRaises(ProfileError):
            profile.asset_source(include_script_archive="yes")


class ScriptArchiveRouteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "game"
        self.root.mkdir()
        self.original_files = make_record_root(self.root)
        self.cache = self.base / "cache"
        self.catalog = AssetCatalog.from_listing("Record/Content/Data/Keep.bin\n")
        self.profile = RecordProfile(
            self.root, cache_root=self.cache, catalog=self.catalog
        )
        self.replacement = b"patched-script-archive"
        self.manifest = write_script_manifest(
            self.base / "mod", self.replacement
        )
        self.registry = record_registry()

    def test_build_requires_explicit_script_archive_source_opt_in(self):
        manifest = write_script_manifest(
            self.base / "mod-default", self.replacement
        )
        source = self.profile.asset_source()
        with self.assertRaises(BuildError) as ctx:
            build_mod(manifest, source, self.registry)
        self.assertIn("not present in the asset source", str(ctx.exception))

    def test_build_preflight_and_stage_script_target_through_opt_in_source(self):
        source = self.profile.asset_source(include_script_archive=True)
        result = build_mod(self.manifest, source, self.registry)
        self.assertEqual(len(result.outputs), 1)
        output = result.outputs[0]
        self.assertEqual(output.target, SCRIPT_ARCHIVE_TARGET)
        self.assertEqual(output.codec_id, "record.raw")
        self.assertTrue(output.changed)
        self.assertEqual(
            [(item.path, item.data) for item in output.files],
            [(SCRIPT_ARCHIVE_TARGET, self.replacement)],
        )

        preflight = preflight_mod(self.manifest, source, self.registry)
        self.assertEqual(
            [(item.target, item.codec_id, item.changed) for item in preflight.targets],
            [(SCRIPT_ARCHIVE_TARGET, "record.raw", True)],
        )

        staged = load_staged_build(stage_build(result, self.base / "stage"))
        self.assertEqual(
            [(item.path, item.target, item.data) for item in staged.files],
            [(SCRIPT_ARCHIVE_TARGET, SCRIPT_ARCHIVE_TARGET, self.replacement)],
        )

    def test_staged_script_archive_uses_loose_install_backup_and_restore(self):
        source = self.profile.asset_source(include_script_archive=True)
        staged = load_staged_build(
            stage_build(
                build_mod(self.manifest, source, self.registry),
                self.base / "stage",
            )
        )
        installer = Installer(self.root, self.base / "state")

        plan = installer.plan_install(staged)
        self.assertEqual(
            [(item.path, item.action) for item in plan.files],
            [(SCRIPT_ARCHIVE_TARGET, "replace")],
        )
        record = installer.apply_install(staged)
        self.assertEqual(record.files[0].path, SCRIPT_ARCHIVE_TARGET)
        self.assertTrue(record.files[0].existed_before)
        self.assertEqual(
            (self.root / SCRIPT_ARCHIVE_TARGET).read_bytes(), self.replacement
        )
        self.assertEqual(
            (self.root / "Record/Content/Data/Keep.bin").read_bytes(), b"unrelated"
        )
        self.assertEqual(installer.verify_install("script-route-test"), record)

        uninstall_plan = installer.plan_uninstall("script-route-test")
        self.assertEqual(
            [(item.path, item.action) for item in uninstall_plan.files],
            [(SCRIPT_ARCHIVE_TARGET, "restore")],
        )
        installer.apply_uninstall("script-route-test")
        self.assertEqual(
            (self.root / SCRIPT_ARCHIVE_TARGET).read_bytes(),
            self.original_files["Record/Content/Script.uep"],
        )
        self.assertEqual(
            (self.root / "Record/Content/Data/Keep.bin").read_bytes(), b"unrelated"
        )
        with self.assertRaises(InstallError):
            installer.verify_install("script-route-test")

    def test_patch_pak_packaging_rejects_script_archive_target(self):
        source = self.profile.asset_source(include_script_archive=True)
        staged = load_staged_build(
            stage_build(
                build_mod(self.manifest, source, self.registry),
                self.base / "stage",
            )
        )
        output = self.base / "script.pak"
        with self.assertRaises(PatchPakError) as ctx:
            build_patch_pak(staged, output, RepakCli(self.base / "repak.exe"))
        self.assertIn("loose-file installer", str(ctx.exception))
        self.assertFalse(output.exists())

    def test_cli_script_archive_flag_is_explicit_for_preflight(self):
        from moonanchor.cli import build_parser

        parser = build_parser()
        self.assertFalse(
            parser.parse_args(["build", "m.json", "--stage", "s"]).script_archive
        )
        self.assertTrue(
            parser.parse_args(
                ["build", "m.json", "--stage", "s", "--script-archive"]
            ).script_archive
        )
        self.assertFalse(
            parser.parse_args(["preflight", "m.json"]).script_archive
        )
        self.assertTrue(
            parser.parse_args(["preflight", "m.json", "--script-archive"]).script_archive
        )

        catalog_path = self.base / "catalog.json"
        catalog_path.write_text(self.catalog.to_json(), encoding="utf-8")
        env = dict(os.environ)
        env.update(
            {
                "MOONANCHOR_RECORD_DIR": str(self.root),
                "MOONANCHOR_RECORD_CACHE": str(self.cache),
                "MOONANCHOR_RECORD_CATALOG": str(catalog_path),
            }
        )
        env.pop("MOONANCHOR_RECORD_PAK_KEY", None)
        env.pop("MOONANCHOR_REPAK", None)

        def run(*arguments):
            return subprocess.run(
                [sys.executable, "-B", "-m", "moonanchor", *arguments],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )

        denied = run("preflight", str(self.manifest))
        self.assertEqual(denied.returncode, 1)
        self.assertIn("not present in the asset source", denied.stderr)

        allowed = run("preflight", str(self.manifest), "--script-archive")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertIn(
            f"Target: {SCRIPT_ARCHIVE_TARGET} [changed, codec=record.raw]",
            allowed.stdout,
        )


if __name__ == "__main__":
    unittest.main()
