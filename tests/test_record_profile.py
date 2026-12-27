from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import traceback
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    API_VERSION,
    AdapterRegistry,
    AssetBundle,
    ContractError,
    MemoryAssetSource,
)
from moonanchor.adapters.record import (
    AssetCatalog,
    LocResCodec,
    MAX_SCRIPT_ARCHIVE_BYTES,
    McpkCodec,
    ProfileError,
    RecordProfile,
    RepakCli,
    RepakError,
    ScriptArchiveAssetSource,
    ScriptArchiveError,
)


def make_install(root, *, script=True):
    files = {
        "Record/Binaries/Win64/Record-Win64-Shipping.exe": b"exe",
        "Record/Content/Paks/Record-WindowsNoEditor.pak": b"pak",
    }
    if script:
        files["Record/Content/Script.uep"] = b"uep"
    for relative, data in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


class RecordProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "game"
        self.root.mkdir()
        make_install(self.root)
        self.cache = self.base / "cache"

    def test_locates_install_and_hides_key_from_repr(self):
        profile = RecordProfile(
            self.root,
            cache_root=self.cache,
            pak_key="secret-key-value",
        )
        self.assertEqual(profile.profile_id, "record.pc")
        self.assertEqual(profile.api_version, API_VERSION)
        self.assertTrue(profile.has_pak_key)
        self.assertNotIn("secret-key-value", repr(profile))
        self.assertEqual(profile.pak_path, self.root / "Record/Content/Paks/Record-WindowsNoEditor.pak")
        self.assertEqual(profile.script_archive_path, self.root / "Record/Content/Script.uep")

    def test_rejects_cache_inside_install(self):
        with self.assertRaises(ProfileError):
            RecordProfile(self.root, cache_root=self.root / ".cache")
        with self.assertRaises(ProfileError):
            RecordProfile(self.root, cache_root=self.root)

    def test_rejects_inside_cache_with_extended_path_prefix(self):
        if os.name != "nt":
            self.skipTest("Windows extended-length paths")
        cache = self.root / "cache"
        real_resolve = Path.resolve

        def extended_resolve(path, strict=False):
            resolved = real_resolve(path, strict=strict)
            if path == cache:
                return Path("\\\\?\\" + str(resolved))
            return resolved

        with mock.patch.object(Path, "resolve", extended_resolve):
            with self.assertRaises(ProfileError):
                RecordProfile(self.root, cache_root=cache)

    def _root(self, name, *, script=True):
        root = self.base / name
        root.mkdir()
        make_install(root, script=script)
        return root

    def test_rejects_missing_executable_or_pak(self):
        for label, relative in (
            ("executable", "Record/Binaries/Win64/Record-Win64-Shipping.exe"),
            ("pak", "Record/Content/Paks/Record-WindowsNoEditor.pak"),
        ):
            with self.subTest(label=label):
                root = self._root(f"missing-{label}")
                (root / relative).unlink()
                with self.assertRaises(ProfileError) as ctx:
                    RecordProfile(root, cache_root=self.base / f"cache-{label}")
                self.assertIn(label, str(ctx.exception))

    def test_script_archive_is_optional_for_ordinary_assets(self):
        root = self._root("no-script", script=False)
        catalog = AssetCatalog.from_listing("Record/A.uasset\n")
        profile = RecordProfile(root, cache_root=self.cache, catalog=catalog)
        self.assertIsNone(profile.script_archive_path)
        self.assertFalse(profile.has_script_archive)
        source = profile.asset_source()
        self.assertEqual(source.catalog.paths, ("Record/A.uasset",))
        with self.assertRaises(ProfileError) as ctx:
            profile.asset_source(include_script_archive=True)
        self.assertIn("Script.uep", str(ctx.exception))
        self.assertIn("not available", str(ctx.exception))

    def test_script_archive_is_reported_when_present(self):
        profile = RecordProfile(self.root, cache_root=self.cache)
        self.assertTrue(profile.has_script_archive)
        self.assertEqual(
            profile.script_archive_path,
            self.root / "Record/Content/Script.uep",
        )

    def test_script_archive_size_limit_matches_reader(self):
        script = self.root / "Record/Content/Script.uep"
        cases = (
            ("below", MAX_SCRIPT_ARCHIVE_BYTES - 1, True),
            ("at", MAX_SCRIPT_ARCHIVE_BYTES, True),
            ("above", MAX_SCRIPT_ARCHIVE_BYTES + 1, False),
        )
        for label, size, expected in cases:
            with self.subTest(label=label):
                with open(script, "wb") as handle:
                    handle.truncate(size)
                profile = RecordProfile(self.root, cache_root=self.cache)
                self.assertEqual(profile.has_script_archive, expected)
                if expected:
                    self.assertEqual(profile.script_archive_path, script)
                else:
                    self.assertIsNone(profile.script_archive_path)
                    with self.assertRaises(ProfileError):
                        profile.asset_source(include_script_archive=True)

    def test_fingerprint_handles_optional_script_archive(self):
        profile = RecordProfile(self.root, cache_root=self.cache)
        with_script = profile.installation_fingerprint()
        (self.root / "Record/Content/Script.uep").unlink()
        without_script = profile.installation_fingerprint()
        # Same profile instance, only the optional script entry differs.
        self.assertNotEqual(with_script, without_script)
        self.assertEqual(without_script, profile.installation_fingerprint())
        profile.pak_path.write_bytes(b"updated pak")
        self.assertNotEqual(without_script, profile.installation_fingerprint())

    def test_script_archive_availability_tracks_filesystem(self):
        catalog = AssetCatalog.from_listing(
            "Record/Data/DT_Test.uasset\nRecord/Data/DT_Test.uexp\n"
        )
        script = self.root / "Record/Content/Script.uep"
        script.unlink()
        profile = RecordProfile(
            self.root,
            cache_root=self.cache,
            pak_key="key",
            repak_path=self.base / "repak.exe",
            catalog=catalog,
        )
        self.assertFalse(profile.has_script_archive)
        self.assertIsNone(profile.script_archive_path)

        def fake_get(pak_path, asset_path):
            return asset_path.encode("utf-8")

        with mock.patch.object(RepakCli, "get_file", side_effect=fake_get), \
                mock.patch.object(
                    RepakCli, "list_catalog", return_value=catalog
                ):
            source = profile.asset_source()
            first = source.read_asset("Record/Data/DT_Test.uasset")
            self.assertEqual(
                first.files,
                {
                    "DT_Test.uasset": b"Record/Data/DT_Test.uasset",
                    "DT_Test.uexp": b"Record/Data/DT_Test.uexp",
                },
            )

            script.write_bytes(b"new-script")
            self.assertTrue(profile.has_script_archive)
            self.assertEqual(profile.script_archive_path, script)
            script_source = profile.asset_source(include_script_archive=True)
            self.assertEqual(
                script_source.read_asset("Record/Content/Script.uep").files,
                {"Script.uep": b"new-script"},
            )

            script.unlink()
            self.assertFalse(profile.has_script_archive)
            self.assertIsNone(profile.script_archive_path)
            # An already-created script source re-checks the file on read.
            with self.assertRaises(ScriptArchiveError):
                script_source.read_asset("Record/Content/Script.uep")
            # Ordinary reads keep working on the same source and profile.
            self.assertEqual(
                source.read_asset("Record/Data/DT_Test.uasset").files,
                first.files,
            )
            with self.assertRaises(ProfileError) as ctx:
                profile.asset_source(include_script_archive=True)
            self.assertIn("Script.uep", str(ctx.exception))

            script.write_bytes(b"restored-script")
            self.assertTrue(profile.has_script_archive)
            self.assertEqual(
                profile.asset_source(include_script_archive=True)
                .read_asset("Record/Content/Script.uep")
                .files,
                {"Script.uep": b"restored-script"},
            )

    def test_script_archive_requires_a_regular_non_link_file(self):
        script = self.root / "Record/Content/Script.uep"
        script.unlink()
        script.mkdir()
        profile = RecordProfile(self.root, cache_root=self.cache)
        self.assertFalse(profile.has_script_archive)
        self.assertIsNone(profile.script_archive_path)
        with self.assertRaises(ProfileError):
            profile.asset_source(include_script_archive=True)

    def test_fingerprint_serialization_matches_original_baseline(self):
        profile = RecordProfile(self.root, cache_root=self.cache)

        def baseline(entries):
            payload = {
                "root": str(profile.root),
                "files": [
                    {
                        "kind": kind,
                        "size": path.stat().st_size,
                        "mtime_ns": path.stat().st_mtime_ns,
                    }
                    for kind, path in entries
                ],
            }
            encoded = json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
            return hashlib.sha256(encoded).hexdigest()

        exe = profile.root / "Record/Binaries/Win64/Record-Win64-Shipping.exe"
        pak = profile.root / "Record/Content/Paks/Record-WindowsNoEditor.pak"
        script = profile.root / "Record/Content/Script.uep"
        # Original serialization: exe, pak, script in that order, sorted keys,
        # compact separators, UTF-8, hex SHA-256.
        self.assertEqual(
            profile.installation_fingerprint(),
            baseline((("exe", exe), ("pak", pak), ("script", script))),
        )
        script.unlink()
        self.assertEqual(
            profile.installation_fingerprint(),
            baseline((("exe", exe), ("pak", pak))),
        )

    def test_fingerprint_resolves_script_archive_once(self):
        profile = RecordProfile(self.root, cache_root=self.cache)
        expected = profile.installation_fingerprint()
        script = self.root / "Record/Content/Script.uep"
        # Reproduce the removal race deterministically: a second availability
        # evaluation in one fingerprint call would observe None.
        with mock.patch.object(
            RecordProfile,
            "script_archive_path",
            new_callable=mock.PropertyMock,
            side_effect=[script, None],
        ):
            self.assertEqual(profile.installation_fingerprint(), expected)

    def test_fingerprint_treats_vanishing_script_archive_as_absent(self):
        profile = RecordProfile(self.root, cache_root=self.cache)
        script = self.root / "Record/Content/Script.uep"
        real_stat = Path.stat

        def simulated_stat(path, *args, **kwargs):
            if path == script:
                raise FileNotFoundError(2, "simulated removal", str(path))
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(Path, "stat", simulated_stat):
            during_race = profile.installation_fingerprint()
        script.unlink()
        self.assertEqual(during_race, profile.installation_fingerprint())

    def test_fingerprint_ignores_script_archive_replaced_by_directory(self):
        profile = RecordProfile(self.root, cache_root=self.cache)
        script = self.root / "Record/Content/Script.uep"
        directory_info = os.stat(self.base)
        real_stat = Path.stat

        def simulated_stat(path, *args, **kwargs):
            if path == script:
                return directory_info
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(Path, "stat", simulated_stat):
            during_race = profile.installation_fingerprint()
        script.unlink()
        self.assertEqual(during_race, profile.installation_fingerprint())

    def test_fingerprint_requires_regular_executable_and_pak(self):
        for label, relative in (
            ("executable", "Record/Binaries/Win64/Record-Win64-Shipping.exe"),
            ("pak", "Record/Content/Paks/Record-WindowsNoEditor.pak"),
        ):
            for state in ("directory", "missing"):
                with self.subTest(label=label, state=state):
                    root = self._root(f"fp-{state}-{label}")
                    profile = RecordProfile(
                        root, cache_root=self.base / f"cache-{state}-{label}"
                    )
                    target = root / relative
                    target.unlink()
                    if state == "directory":
                        target.mkdir()
                    with self.assertRaises(ProfileError) as ctx:
                        profile.installation_fingerprint()
                    self.assertIn(label, str(ctx.exception))
                    self.assertIn(str(target), str(ctx.exception))
        # Both required files regular with no optional archive still works.
        root = self._root("fp-no-script", script=False)
        profile = RecordProfile(root, cache_root=self.base / "cache-no-script")
        self.assertTrue(profile.installation_fingerprint())

    def test_script_archive_rejects_native_linked_ancestor(self):
        content = self.root / "Record/Content"
        moved = self.base / "moved-content"
        content.rename(moved)
        try:
            content.symlink_to(moved, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            moved.rename(content)
            self.skipTest(f"directory links unavailable: {exc}")
        try:
            profile = RecordProfile(self.root, cache_root=self.cache)
            self.assertFalse(profile.has_script_archive)
            self.assertIsNone(profile.script_archive_path)
            with self.assertRaises(ProfileError):
                profile.asset_source(include_script_archive=True)
        finally:
            content.unlink()
            moved.rename(content)

    def test_script_archive_rejects_simulated_linked_ancestor(self):
        catalog = AssetCatalog.from_listing("Record/A.uasset\n")
        profile = RecordProfile(
            self.root, cache_root=self.cache, catalog=catalog
        )
        ancestor = self.root / "Record/Content"
        script = self.root / "Record/Content/Script.uep"
        real_is_symlink = Path.is_symlink

        def simulated(path):
            if path == ancestor:
                return True
            return real_is_symlink(path)

        with mock.patch.object(Path, "is_symlink", simulated):
            self.assertFalse(profile.has_script_archive)
            self.assertIsNone(profile.script_archive_path)
            # Ordinary asset workflows are unaffected.
            self.assertEqual(
                profile.asset_source().catalog.paths, ("Record/A.uasset",)
            )
            with self.assertRaises(ProfileError) as ctx:
                profile.asset_source(include_script_archive=True)
            self.assertIn("Script.uep", str(ctx.exception))
            # The direct source agrees with the profile's availability.
            direct = ScriptArchiveAssetSource(
                MemoryAssetSource(
                    {"Record/Other.bin": AssetBundle({"Other.bin": b"x"})}
                ),
                script,
            )
            with self.assertRaises(ScriptArchiveError):
                direct.list_assets()

    def test_from_environment_loads_catalog_and_key(self):
        catalog_path = self.base / "catalog.json"
        catalog_path.write_text(
            AssetCatalog.from_listing("Record/A.uasset\n").to_json(),
            encoding="utf-8",
        )
        env = {
            "MOONANCHOR_RECORD_DIR": str(self.root),
            "MOONANCHOR_RECORD_CACHE": str(self.cache),
            "MOONANCHOR_RECORD_CATALOG": str(catalog_path),
            "MOONANCHOR_RECORD_PAK_KEY": "key",
        }
        profile = RecordProfile.from_environment(env)
        self.assertTrue(profile.has_pak_key)
        self.assertEqual(profile.load_catalog().paths, ("Record/A.uasset",))
        with self.assertRaises(ProfileError):
            RecordProfile.from_environment({})

    def test_asset_source_uses_cache_and_repak_pairs(self):
        catalog = AssetCatalog.from_listing(
            "Record/Data/DT_Test.uasset\nRecord/Data/DT_Test.uexp\n"
        )
        profile = RecordProfile(
            self.root,
            cache_root=self.cache,
            pak_key="key",
            repak_path=self.base / "repak.exe",
            catalog=catalog,
        )

        def fake_get(pak_path, asset_path):
            return asset_path.encode("utf-8")

        with mock.patch.object(RepakCli, "get_file", side_effect=fake_get) as get_file, \
                mock.patch.object(RepakCli, "list_catalog", return_value=catalog) as list_catalog:
            source = profile.asset_source()
            bundle = source.read_asset("Record/Data/DT_Test.uasset")
            self.assertEqual(
                bundle.files,
                {
                    "DT_Test.uasset": b"Record/Data/DT_Test.uasset",
                    "DT_Test.uexp": b"Record/Data/DT_Test.uexp",
                },
            )
            self.assertEqual(get_file.call_count, 2)
            # Second read is served from the cache.
            again = source.read_asset("Record/Data/DT_Test.uasset")
            self.assertEqual(again.digest, bundle.digest)
            self.assertEqual(get_file.call_count, 2)

            # Updating the pak changes the installation fingerprint, so the
            # same already-created source must not return the stale cache entry.
            first_fingerprint = profile.installation_fingerprint()
            (self.root / "Record/Content/Paks/Record-WindowsNoEditor.pak").write_bytes(
                b"updated pak contents"
            )
            self.assertNotEqual(profile.installation_fingerprint(), first_fingerprint)
            fresh = source.read_asset("Record/Data/DT_Test.uasset")
            self.assertEqual(fresh.digest, bundle.digest)
            self.assertEqual(get_file.call_count, 4)
            self.assertEqual(list_catalog.call_count, 1)

    def test_existing_source_refreshes_catalog_after_pak_update(self):
        initial_catalog = AssetCatalog.from_listing("Record/Data/DT_New.uasset\n")
        updated_catalog = AssetCatalog.from_listing(
            "Record/Data/DT_New.uasset\nRecord/Data/DT_New.uexp\n"
        )
        profile = RecordProfile(
            self.root,
            cache_root=self.cache,
            pak_key="key",
            repak_path=self.base / "repak.exe",
            catalog=initial_catalog,
        )

        def fake_get(pak_path, asset_path):
            return asset_path.encode("utf-8")

        with mock.patch.object(RepakCli, "get_file", side_effect=fake_get) as get_file, \
                mock.patch.object(
                    RepakCli, "list_catalog", return_value=updated_catalog
                ) as list_catalog:
            source = profile.asset_source()
            first = source.read_asset("Record/Data/DT_New.uasset")
            self.assertEqual(first.files, {"DT_New.uasset": b"Record/Data/DT_New.uasset"})
            self.assertEqual(get_file.call_count, 1)
            self.assertEqual(list_catalog.call_count, 0)

            (self.root / "Record/Content/Paks/Record-WindowsNoEditor.pak").write_bytes(
                b"updated pak contents"
            )
            fresh = source.read_asset("Record/Data/DT_New.uasset")
            self.assertEqual(
                fresh.files,
                {
                    "DT_New.uasset": b"Record/Data/DT_New.uasset",
                    "DT_New.uexp": b"Record/Data/DT_New.uexp",
                },
            )
            self.assertEqual(get_file.call_count, 3)
            self.assertEqual(list_catalog.call_count, 1)
            self.assertIn("Record/Data/DT_New.uexp", source.catalog)

    def test_keyless_profile_refreshes_supplied_catalog_after_pak_update(self):
        initial_catalog = AssetCatalog.from_listing("Record/Data/DT_Keyless.uasset\n")
        updated_catalog = AssetCatalog.from_listing(
            "Record/Data/DT_Keyless.uasset\nRecord/Data/DT_Keyless.uexp\n"
        )
        profile = RecordProfile(
            self.root,
            cache_root=self.cache,
            repak_path=self.base / "repak.exe",
            catalog=initial_catalog,
        )
        self.assertFalse(profile.has_pak_key)

        def fake_get(pak_path, asset_path):
            return asset_path.encode("utf-8")

        with mock.patch.object(RepakCli, "get_file", side_effect=fake_get) as get_file, \
                mock.patch.object(
                    RepakCli, "list_catalog", return_value=updated_catalog
                ) as list_catalog:
            source = profile.asset_source()
            first = source.read_asset("Record/Data/DT_Keyless.uasset")
            self.assertEqual(
                first.files, {"DT_Keyless.uasset": b"Record/Data/DT_Keyless.uasset"}
            )
            self.assertEqual(list_catalog.call_count, 0)

            (self.root / "Record/Content/Paks/Record-WindowsNoEditor.pak").write_bytes(
                b"updated keyless pak contents"
            )
            fresh = source.read_asset("Record/Data/DT_Keyless.uasset")
            self.assertEqual(
                fresh.files,
                {
                    "DT_Keyless.uasset": b"Record/Data/DT_Keyless.uasset",
                    "DT_Keyless.uexp": b"Record/Data/DT_Keyless.uexp",
                },
            )
            self.assertEqual(list_catalog.call_count, 1)
            self.assertEqual(get_file.call_count, 3)

    def test_missing_catalog_configuration_is_an_error(self):
        profile = RecordProfile(self.root, cache_root=self.cache)
        with self.assertRaises(ProfileError):
            profile.asset_source()

    def test_adapters_register_with_registry(self):
        catalog = AssetCatalog.from_listing("Record/A.uasset\n")
        profile = RecordProfile(self.root, cache_root=self.cache, catalog=catalog)
        registry = AdapterRegistry()
        registry.register_profile(profile)
        registry.register_codec(LocResCodec())
        registry.register_codec(McpkCodec())
        self.assertEqual(registry.profile_ids, ("record.pc",))
        self.assertEqual(registry.codec_ids, ("record.locres", "record.mcpk"))


class RepakCliTests(unittest.TestCase):
    def test_list_and_get_arguments_and_redaction(self):
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b"Record/A.uasset\nRecord/B.uexp\n", stderr=b""
        )
        with mock.patch("subprocess.run", return_value=completed) as run:
            cli = RepakCli("repak.exe", aes_key="secret", timeout=2)
            catalog = cli.list_catalog("game.pak")
            self.assertEqual(catalog.paths, ("Record/A.uasset", "Record/B.uexp"))
            argv = run.call_args.args[0]
            self.assertEqual(argv[:4], ["repak.exe", "--aes-key", "secret", "list"])
            self.assertNotIn("secret", repr(cli))
            run.assert_called_once()

            completed_get = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=b"payload", stderr=b""
            )
            run.return_value = completed_get
            self.assertEqual(cli.get_file("game.pak", "Record/A.uasset"), b"payload")
            argv = run.call_args.args[0]
            self.assertEqual(
                argv,
                ["repak.exe", "--aes-key", "secret", "get", "game.pak", "Record/A.uasset"],
            )

    def test_failure_redacts_key(self):
        failed = subprocess.CompletedProcess(
            args=[], returncode=1, stdout=b"", stderr=b"bad key secret"
        )
        with mock.patch("subprocess.run", return_value=failed):
            cli = RepakCli("repak.exe", aes_key="secret")
            with self.assertRaises(RepakError) as ctx:
                cli.list_catalog("game.pak")
        self.assertNotIn("secret", str(ctx.exception))
        self.assertIn("[redacted]", str(ctx.exception))

    def test_timeout_error_does_not_retain_command_with_key(self):
        expired = subprocess.TimeoutExpired(
            cmd=["repak.exe", "--aes-key", "secret", "list", "game.pak"],
            timeout=1,
        )
        with mock.patch("subprocess.run", side_effect=expired):
            cli = RepakCli("repak.exe", aes_key="secret", timeout=1)
            with self.assertRaises(RepakError) as ctx:
                cli.list_catalog("game.pak")
        error = ctx.exception
        self.assertIsNone(error.__context__)
        self.assertIsNone(error.__cause__)
        rendered = "".join(
            traceback.format_exception(type(error), error, error.__traceback__)
        )
        self.assertNotIn("secret", rendered)
        self.assertNotIn("secret", str(error))

    def test_invalid_path_is_rejected_before_execution(self):
        cli = RepakCli("repak.exe")
        with mock.patch("subprocess.run") as run:
            with self.assertRaises(ContractError):
                cli.get_file("game.pak", "../escape")
        run.assert_not_called()

    def test_pack_directory_arguments_and_validation(self):
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b"", stderr=b""
        )
        with mock.patch("subprocess.run", return_value=completed) as run:
            cli = RepakCli("repak.exe", aes_key="secret")
            result = cli.pack_directory(
                "input-dir",
                "patch.pak",
                version="V11",
                mount_point="../../../",
            )
            self.assertEqual(result, Path("patch.pak"))
            argv = run.call_args.args[0]
            self.assertEqual(
                argv,
                [
                    "repak.exe",
                    "--aes-key",
                    "secret",
                    "pack",
                    "--version",
                    "V11",
                    "--mount-point",
                    "../../../",
                    "--quiet",
                    "input-dir",
                    "patch.pak",
                ],
            )
            self.assertTrue(run.call_args.kwargs["capture_output"])
            self.assertFalse(run.call_args.kwargs["shell"])
            self.assertEqual(
                run.call_args.kwargs["env"]["RAYON_NUM_THREADS"], "1"
            )
        for kwargs in (
            {"version": "V99"},
            {"version": 11},
            {"mount_point": ""},
            {"mount_point": "../../\nbad"},
            {"mount_point": 123},
        ):
            with self.subTest(kwargs=kwargs):
                with mock.patch("subprocess.run") as run:
                    with self.assertRaises(ContractError):
                        cli.pack_directory("input-dir", "patch.pak", **kwargs)
                run.assert_not_called()
        with mock.patch("subprocess.run") as run:
            with self.assertRaises(ContractError):
                cli.pack_directory("", "patch.pak")
            with self.assertRaises(ContractError):
                cli.pack_directory("input-dir", b"bad\x00path")
        run.assert_not_called()

    def test_hash_list_parses_and_rejects_malformed_output(self):
        digest = "a" * 64
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=f"{digest} Record/A.uasset\n{'B' * 64} Record/B.uexp\n".encode(),
            stderr=b"",
        )
        with mock.patch("subprocess.run", return_value=completed) as run:
            cli = RepakCli("repak.exe", aes_key="secret")
            listing = cli.hash_list("game.pak")
            self.assertEqual(
                listing,
                {
                    "Record/A.uasset": digest,
                    "Record/B.uexp": "b" * 64,
                },
            )
            self.assertEqual(
                run.call_args.args[0],
                [
                    "repak.exe",
                    "--aes-key",
                    "secret",
                    "hash-list",
                    "game.pak",
                ],
            )
        malformed_outputs = (
            f"{digest}Record/A.uasset\n",
            f"{'a' * 63} Record/A.uasset\n",
            f"{'a' * 64} ../escape\n",
            f"{digest} Record/A.uasset\n{digest} Record/A.uasset\n",
            f"{digest} Record/A.uasset\n\n",
            b"\xff\xfe",
        )
        for output in malformed_outputs:
            with self.subTest(output=output):
                body = output if isinstance(output, bytes) else output.encode()
                completed = subprocess.CompletedProcess(
                    args=[], returncode=0, stdout=body, stderr=b""
                )
                with mock.patch("subprocess.run", return_value=completed):
                    with self.assertRaises(RepakError):
                        RepakCli("repak.exe").hash_list("game.pak")

    def test_pak_info_parses_and_rejects_malformed_output(self):
        info_text = (
            "mount point: ../../../\n"
            "version: V11\n"
            "version major: Fnv64BugFix\n"
            "encrypted index: false\n"
            "encrytion guid: Some(00000000000000000000000000000000)\n"
            "compression: None\n"
            "path hash seed: Some(00000000)\n"
            "2 file entries\n"
        )
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=info_text.encode(), stderr=b""
        )
        with mock.patch("subprocess.run", return_value=completed) as run:
            cli = RepakCli("repak.exe", aes_key="secret")
            info = cli.pak_info("game.pak")
            self.assertEqual(info.mount_point, "../../../")
            self.assertEqual(info.version, "V11")
            self.assertEqual(info.file_count, 2)
            self.assertEqual(
                run.call_args.args[0],
                [
                    "repak.exe",
                    "--aes-key",
                    "secret",
                    "info",
                    "game.pak",
                ],
            )
        malformed_outputs = (
            "version: V11\n1 file entries\n",
            "mount point: ../../../\n1 file entries\n",
            "mount point: ../../../\nversion: V11\nversion: V11\n",
            "mount point: ../../../\nversion: V11\ngarbage\n",
            "mount point: ../../../\nversion: V11\nmany file entries\n",
            "mount point: ../../../\nversion: V11\n2 file entries\n2 file entries\n",
            b"\xff\xfe",
        )
        for output in malformed_outputs:
            with self.subTest(output=output):
                body = output if isinstance(output, bytes) else output.encode()
                completed = subprocess.CompletedProcess(
                    args=[], returncode=0, stdout=body, stderr=b""
                )
                with mock.patch("subprocess.run", return_value=completed):
                    with self.assertRaises(RepakError):
                        RepakCli("repak.exe").pak_info("game.pak")


if __name__ == "__main__":
    unittest.main()
