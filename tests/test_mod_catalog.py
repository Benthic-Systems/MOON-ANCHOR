from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import cli as cli_module
from moonanchor.adapters.record import (
    MOD_CATALOG_FORMAT_VERSION,
    ModCatalogDisplay,
    ModCatalogError,
    PakInfo,
    RECORD_PAK_MOUNT_POINT,
    RECORD_PAK_VERSION,
    RepakCli,
    build_mod_bundle,
    build_mod_catalog,
    load_catalog_metadata,
    load_mod_catalog,
    resolve_catalog_bundle_path,
    verify_mod_catalog,
    verify_mod_catalog_entry,
)
from tests.test_record_bundle import FakeRepak, write_manifest, write_stage


def build_bundle(base, *, mod_id="bundle-mod", pak_bytes=b"bundle pak bytes"):
    stage, staged, staged_path, staged_sha = write_stage(
        base / mod_id, mod_id=mod_id
    )
    manifest = write_manifest(base / mod_id, mod_id=mod_id)
    repak = FakeRepak(staged_path, staged_sha, pak_bytes)
    output = base / "dist" / f"{mod_id}.moonmod"
    output.parent.mkdir(parents=True, exist_ok=True)
    build_mod_bundle(staged, manifest, output, repak)
    return output, staged_path, staged_sha


class ModCatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.dist = self.base / "dist"
        self.dist.mkdir()
        self.bundle_a, self.staged_a, self.sha_a = build_bundle(
            self.base, mod_id="alpha-mod"
        )
        self.bundle_b, self.staged_b, self.sha_b = build_bundle(
            self.base, mod_id="beta-mod", pak_bytes=b"other pak bytes"
        )
        self.catalog_path = self.dist / "catalog.json"

    def build_catalog(self):
        return build_mod_catalog(
            [self.bundle_b, self.bundle_a], self.catalog_path
        )

    def test_build_catalog_is_deterministic_sorted_and_verifies(self):
        catalog = self.build_catalog()
        self.assertEqual(catalog.format_version, MOD_CATALOG_FORMAT_VERSION)
        self.assertEqual(catalog.profile, "record.pc")
        self.assertEqual(
            [entry.mod_id for entry in catalog.entries],
            ["alpha-mod", "beta-mod"],
        )
        self.assertEqual(
            [entry.url for entry in catalog.entries],
            ["alpha-mod.moonmod", "beta-mod.moonmod"],
        )
        raw = self.catalog_path.read_bytes()
        self.assertTrue(raw.endswith(b"\n"))
        self.assertEqual(raw, self.catalog_path.read_bytes())

        loaded = load_mod_catalog(self.catalog_path)
        self.assertEqual(loaded.to_json_object(), catalog.to_json_object())
        verified = verify_mod_catalog(loaded)
        self.assertEqual(verified, loaded.entries)
        self.assertEqual(
            loaded.entries[0].bundle_sha256,
            hashlib.sha256(self.bundle_a.read_bytes()).hexdigest(),
        )
        self.assertEqual(loaded.entries[0].manifest_format_version, "1.1.0")
        self.assertEqual(loaded.entries[0].pak_version, RECORD_PAK_VERSION)
        self.assertEqual(loaded.entries[0].mount_point, RECORD_PAK_MOUNT_POINT)
        self.assertEqual(loaded.entries[0].source_file_count, 1)

        second = self.dist / "second.json"
        build_mod_catalog([self.bundle_a, self.bundle_b], second)
        self.assertEqual(second.read_bytes(), raw)

    def test_build_catalog_rejects_existing_output_bad_input_and_duplicates(self):
        self.build_catalog()
        with self.assertRaisesRegex(ModCatalogError, "already exists"):
            self.build_catalog()
        with self.assertRaisesRegex(ModCatalogError, "at least one"):
            build_mod_catalog([], self.dist / "empty.json")
        outside = self.base / "outside.moonmod"
        outside.write_bytes(b"not a bundle")
        other_dir = self.base / "other"
        other_dir.mkdir()
        with self.assertRaisesRegex(ModCatalogError, "inside the catalog"):
            build_mod_catalog(
                [self.bundle_a], other_dir / "catalog.json"
            )
        with self.assertRaisesRegex(ModCatalogError, "invalid bundle"):
            build_mod_catalog([outside], self.dist / "outside.json")
        duplicate = self.dist / "copy" / "alpha-mod.moonmod"
        duplicate.parent.mkdir()
        duplicate.write_bytes(self.bundle_a.read_bytes())
        with self.assertRaisesRegex(ModCatalogError, "duplicate mod_id"):
            build_mod_catalog(
                [self.bundle_a, duplicate], self.dist / "dupes.json"
            )

    def test_verify_rejects_tampered_bundle_and_metadata_mismatch(self):
        self.build_catalog()
        original = self.bundle_a.read_bytes()
        self.bundle_a.write_bytes(original + b"x")
        with self.assertRaisesRegex(ModCatalogError, "size mismatch"):
            verify_mod_catalog(load_mod_catalog(self.catalog_path))
        tampered = bytearray(original)
        tampered[-1] ^= 1
        self.bundle_a.write_bytes(bytes(tampered))
        with self.assertRaisesRegex(ModCatalogError, "checksum mismatch"):
            verify_mod_catalog(load_mod_catalog(self.catalog_path))
        self.bundle_a.write_bytes(original)

        data = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        data["entries"][0]["pak"]["sha256"] = "0" * 64
        self.catalog_path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ModCatalogError, "metadata mismatch"):
            verify_mod_catalog(load_mod_catalog(self.catalog_path))

    def test_load_rejects_malformed_json_and_invalid_schema(self):
        malformed = self.dist / "malformed.json"
        for raw in (
            b"not json",
            b'{"catalog_format_version":1,"profile":"record.pc","entries":[]}',
            b'{"catalog_format_version":1,"catalog_format_version":1}',
        ):
            malformed.write_bytes(raw)
            with self.assertRaises(ModCatalogError):
                load_mod_catalog(malformed)
        self.build_catalog()
        base = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        mutations = []
        bad = json.loads(json.dumps(base))
        bad["entries"][0]["bundle"]["path"] = "../escape.moonmod"
        mutations.append(bad)
        bad = json.loads(json.dumps(base))
        bad["entries"].reverse()
        mutations.append(bad)
        bad = json.loads(json.dumps(base))
        bad["entries"][1]["mod_id"] = bad["entries"][0]["mod_id"]
        mutations.append(bad)
        bad = json.loads(json.dumps(base))
        bad["entries"][0]["profile"] = "other.pc"
        mutations.append(bad)
        bad = json.loads(json.dumps(base))
        bad["entries"][0]["bundle"]["size"] = True
        mutations.append(bad)
        bad = json.loads(json.dumps(base))
        bad["entries"][0]["bundle"]["path"] = "https://user:pass@example.test/a.moonmod"
        mutations.append(bad)
        bad = json.loads(json.dumps(base))
        bad["unknown"] = True
        mutations.append(bad)
        for value in mutations:
            self.catalog_path.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaises(ModCatalogError):
                load_mod_catalog(self.catalog_path)
        self.catalog_path.write_text(
            "{\"a\": NaN}", encoding="utf-8"
        )
        with self.assertRaises(ModCatalogError):
            load_mod_catalog(self.catalog_path)

    def test_remote_entry_cannot_be_verified_locally(self):
        self.build_catalog()
        data = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        data["entries"][0]["bundle"]["path"] = (
            "https://example.test/mods/alpha-mod.moonmod"
        )
        self.catalog_path.write_text(json.dumps(data), encoding="utf-8")
        catalog = load_mod_catalog(self.catalog_path)
        self.assertTrue(catalog.entries[0].is_remote)
        with self.assertRaisesRegex(ModCatalogError, "remote catalog entry"):
            verify_mod_catalog(catalog)

    def test_cli_catalog_build_and_verify(self):
        def run(args):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = cli_module.main(args)
            return code, stdout.getvalue(), stderr.getvalue()

        code, stdout, stderr = run(
            [
                "catalog",
                "build",
                str(self.bundle_b),
                str(self.bundle_a),
                "--output",
                str(self.catalog_path),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Built catalog:", stdout)
        self.assertIn("Catalog entries: 2", stdout)
        self.assertTrue(self.catalog_path.is_file())

        code, stdout, stderr = run(
            ["catalog", "verify", str(self.catalog_path)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Verified catalog", stdout)
        self.assertIn("Verified catalog", stdout)
        self.assertIn("alpha-mod", stdout)

        self.bundle_a.write_bytes(self.bundle_a.read_bytes() + b"x")
        code, stdout, stderr = run(
            ["catalog", "verify", str(self.catalog_path)]
        )
        self.assertEqual(code, 1)
        self.assertIn("size mismatch", stderr)

    def test_cli_install_bundle_checks_sha256(self):
        def run(args, *, env):
            stdout = io.StringIO()
            stderr = io.StringIO()
            info = PakInfo(RECORD_PAK_MOUNT_POINT, RECORD_PAK_VERSION, 1)
            with (
                mock.patch.dict("os.environ", env, clear=True),
                mock.patch.object(RepakCli, "pak_info", return_value=info),
                mock.patch.object(
                    RepakCli,
                    "hash_list",
                    return_value={self.staged_a: self.sha_a},
                ),
                mock.patch.object(
                    cli_module, "ensure_game_not_running"
                ) as ensure,
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                code = cli_module.main(args)
            return code, stdout.getvalue(), stderr.getvalue(), ensure

        env = {
            "MOONANCHOR_RECORD_DIR": str(self.base / "game"),
            "MOONANCHOR_STATE_DIR": str(self.base / "state"),
            "MOONANCHOR_REPAK": "fake-repak.exe",
        }
        game = self.base / "game"
        (game / "Record/Content/Paks").mkdir(parents=True)
        (game / "Record/Content/Paks/Record-WindowsNoEditor.pak").write_bytes(
            b"base"
        )
        exe = game / "Record/Binaries/Win64/Record-Win64-Shipping.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"exe")
        (game / "Record/Content/Script.uep").write_bytes(b"uep")

        bad = "0" * 64
        code, stdout, stderr, ensure = run(
            [
                "install",
                str(self.bundle_a),
                "--sha256",
                bad,
            ],
            env=env,
        )
        self.assertEqual(code, 1)
        self.assertIn("SHA-256 mismatch", stderr)
        ensure.assert_not_called()

        code, stdout, stderr, ensure = run(
            [
                "install",
                str(self.bundle_a),
                "--sha256",
                hashlib.sha256(self.bundle_a.read_bytes()).hexdigest(),
            ],
            env=env,
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Install plan: alpha-mod", stdout)
        ensure.assert_not_called()
        code, stdout, stderr, ensure = run(
            [
                "install",
                str(self.bundle_a),
                "--sha256",
                "not-a-digest",
            ],
            env=env,
        )
        self.assertEqual(code, 1)
        self.assertIn("64-character hex", stderr)


class CatalogUxTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.dist = self.base / "dist"
        self.dist.mkdir()
        self.bundle_a, self.staged_a, self.sha_a = build_bundle(
            self.base, mod_id="alpha-mod"
        )
        self.bundle_b, self.staged_b, self.sha_b = build_bundle(
            self.base, mod_id="beta-mod", pak_bytes=b"other pak bytes"
        )
        self.catalog_path = self.dist / "catalog.json"

    def run_cli(self, args, *, env=None, mock_repak=False):
        stdout = io.StringIO()
        stderr = io.StringIO()
        patches = []
        with redirect_stdout(stdout), redirect_stderr(stderr):
            if env is not None:
                patches.append(mock.patch.dict("os.environ", env, clear=True))
            if mock_repak:
                info = PakInfo(RECORD_PAK_MOUNT_POINT, RECORD_PAK_VERSION, 1)
                patches.append(
                    mock.patch.object(RepakCli, "pak_info", return_value=info)
                )
                patches.append(
                    mock.patch.object(
                        RepakCli,
                        "hash_list",
                        return_value={self.staged_a: self.sha_a},
                    )
                )
                patches.append(
                    mock.patch.object(cli_module, "ensure_game_not_running")
                )
            for patch in patches:
                patch.start()
            try:
                code = cli_module.main(args)
            finally:
                for patch in reversed(patches):
                    patch.stop()
        return code, stdout.getvalue(), stderr.getvalue()

    def write_metadata(self, value, name="metadata.json"):
        path = self.base / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_v2_display_metadata_build_load_and_verify(self):
        metadata = {
            "beta-mod": ModCatalogDisplay(name="Beta Mod"),
            "alpha-mod": ModCatalogDisplay(
                name="Alpha Mod",
                description="Edits the title screen flow.",
                author="Example Author",
                version="1.2.3",
                homepage="https://example.test/mods/alpha",
                tags=("story", "quality-of-life"),
            ),
        }
        catalog = build_mod_catalog(
            [self.bundle_b, self.bundle_a],
            self.catalog_path,
            metadata=metadata,
        )
        self.assertEqual(catalog.format_version, 2)
        self.assertEqual(MOD_CATALOG_FORMAT_VERSION, 2)
        self.assertEqual(catalog.entries[0].display, metadata["alpha-mod"])
        self.assertEqual(catalog.entries[1].display.name, "Beta Mod")
        self.assertIsNone(catalog.entries[1].display.description)

        loaded = load_mod_catalog(self.catalog_path)
        self.assertEqual(loaded.to_json_object(), catalog.to_json_object())
        raw = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["catalog_format_version"], 2)
        self.assertEqual(
            raw["entries"][0]["display"],
            {
                "name": "Alpha Mod",
                "description": "Edits the title screen flow.",
                "author": "Example Author",
                "version": "1.2.3",
                "homepage": "https://example.test/mods/alpha",
                "tags": ["story", "quality-of-life"],
            },
        )
        self.assertEqual(raw["entries"][1]["display"], {"name": "Beta Mod"})
        verified = verify_mod_catalog(loaded)
        self.assertEqual(len(verified), 2)
        self.assertEqual(
            verify_mod_catalog_entry(loaded, "alpha-mod").mod_id, "alpha-mod"
        )
        self.assertEqual(
            resolve_catalog_bundle_path(loaded, loaded.entries[0]).name,
            "alpha-mod.moonmod",
        )

        # Reversing metadata insertion order still produces identical JSON.
        second = self.dist / "second.json"
        build_mod_catalog(
            [self.bundle_a, self.bundle_b],
            second,
            metadata=dict(reversed(list(metadata.items()))),
        )
        self.assertEqual(second.read_bytes(), self.catalog_path.read_bytes())

    def test_v2_without_metadata_and_v1_compatibility(self):
        catalog = build_mod_catalog(
            [self.bundle_a, self.bundle_b], self.catalog_path
        )
        self.assertEqual(catalog.format_version, 2)
        self.assertTrue(all(entry.display is None for entry in catalog.entries))

        data = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        data["catalog_format_version"] = 1
        for entry in data["entries"]:
            entry.pop("display", None)
        v1_path = self.dist / "v1.json"
        v1_path.write_text(json.dumps(data), encoding="utf-8")
        loaded_v1 = load_mod_catalog(v1_path)
        self.assertEqual(loaded_v1.format_version, 1)
        self.assertTrue(all(entry.display is None for entry in loaded_v1.entries))
        self.assertEqual(len(verify_mod_catalog(loaded_v1)), 2)

        data["entries"][0]["display"] = {"name": "Not allowed in v1"}
        v1_bad = self.dist / "v1-bad.json"
        v1_bad.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ModCatalogError):
            load_mod_catalog(v1_bad)
        data["catalog_format_version"] = 3
        data["entries"][0].pop("display")
        v3_path = self.dist / "v3.json"
        v3_path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ModCatalogError, "unsupported catalog"):
            load_mod_catalog(v3_path)

    def test_display_metadata_validation(self):
        good = {
            "name": "Alpha Mod",
            "description": "A description.",
            "author": "Author",
            "version": "1.0.0",
            "homepage": "https://example.test/mod",
            "tags": ["one", "two"],
        }
        self.assertEqual(
            load_catalog_metadata(
                self.write_metadata({"alpha-mod": good})
            )["alpha-mod"],
            ModCatalogDisplay(
                name="Alpha Mod",
                description="A description.",
                author="Author",
                version="1.0.0",
                homepage="https://example.test/mod",
                tags=("one", "two"),
            ),
        )
        invalid_displays = [
            {},
            {"name": "  outer whitespace  "},
            {"name": ""},
            {"name": "x" * 121},
            {"name": "bad\nname"},
            {"name": "bad\u202ename"},
            {"name": "ok", "unknown": "field"},
            {"name": "ok", "description": None},
            {"name": "ok", "description": 5},
            {"name": "ok", "author": "x" * 101},
            {"name": "ok", "version": "x" * 33},
            {"name": "ok", "homepage": "http://example.test"},
            {"name": "ok", "homepage": "https://user:pass@example.test"},
            {"name": "ok", "homepage": "https://example.test/#frag"},
            {"name": "ok", "homepage": "https://example.test/a b"},
            {"name": "ok", "tags": []},
            {"name": "ok", "tags": ["One", "one"]},
            {"name": "ok", "tags": ["x" * 33]},
            {"name": "ok", "tags": "one"},
            {"name": "ok", "tags": ["x"] * 11},
        ]
        for index, display in enumerate(invalid_displays):
            metadata_path = self.write_metadata(
                {"alpha-mod": display}, f"bad-{index}.json"
            )
            with self.assertRaises(ModCatalogError):
                load_catalog_metadata(metadata_path)

        duplicate_key_file = self.base / "dup-meta.json"
        duplicate_key_file.write_text(
            '{"alpha-mod":{"name":"A"},"alpha-mod":{"name":"B"}}',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ModCatalogError, "duplicate JSON key"):
            load_catalog_metadata(duplicate_key_file)
        for index, value in enumerate(([], {}, {"Invalid Mod Id": {"name": "x"}})):
            metadata_path = self.write_metadata(value, f"bad-map-{index}.json")
            with self.assertRaises(ModCatalogError):
                load_catalog_metadata(metadata_path)
        extra_metadata = load_catalog_metadata(
            self.write_metadata(
                {"alpha-mod": {"name": "ok"}, "extra-mod": {"name": "ok"}},
                "extra-meta.json",
            )
        )
        with self.assertRaisesRegex(ModCatalogError, "unknown mod_id"):
            build_mod_catalog(
                [self.bundle_a],
                self.dist / "extra-meta-catalog.json",
                metadata=extra_metadata,
            )

    def test_build_catalog_metadata_coverage_and_input_errors(self):
        with self.assertRaisesRegex(ModCatalogError, "missing mod_id"):
            build_mod_catalog(
                [self.bundle_a, self.bundle_b],
                self.dist / "missing.json",
                metadata={"alpha-mod": ModCatalogDisplay(name="Alpha")},
            )
        with self.assertRaisesRegex(ModCatalogError, "unknown mod_id"):
            build_mod_catalog(
                [self.bundle_a],
                self.dist / "unknown.json",
                metadata={
                    "alpha-mod": ModCatalogDisplay(name="Alpha"),
                    "ghost-mod": ModCatalogDisplay(name="Ghost"),
                },
            )
        with self.assertRaises(ModCatalogError):
            build_mod_catalog(
                [self.bundle_a],
                self.dist / "empty-meta.json",
                metadata={},
            )
        with self.assertRaises(ModCatalogError):
            build_mod_catalog(
                [self.bundle_a],
                self.dist / "bad-value.json",
                metadata={"alpha-mod": {"name": "Alpha"}},
            )

    def test_cli_catalog_build_metadata_list_and_show(self):
        metadata_path = self.write_metadata(
            {
                "alpha-mod": {
                    "name": "Alpha Mod",
                    "description": "Title flow.",
                    "author": "Author",
                    "version": "1.2.3",
                    "homepage": "https://example.test/alpha",
                    "tags": ["story"],
                },
                "beta-mod": {"name": "Beta Mod"},
            }
        )
        code, stdout, stderr = self.run_cli(
            [
                "catalog",
                "build",
                str(self.bundle_b),
                str(self.bundle_a),
                "--output",
                str(self.catalog_path),
                "--metadata",
                str(metadata_path),
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("format_version=2", stdout)
        loaded = load_mod_catalog(self.catalog_path)

        code, stdout, stderr = self.run_cli(
            ["catalog", "list", str(self.catalog_path)]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Entries: 2 (local: 2, remote: 0)", stdout)
        self.assertIn("alpha-mod: Alpha Mod version=1.2.3", stdout)
        self.assertIn("beta-mod: Beta Mod", stdout)

        code, stdout, stderr = self.run_cli(
            ["catalog", "list", str(self.catalog_path), "--json"]
        )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(json.loads(stdout), loaded.to_json_object())

        expected_sha = hashlib.sha256(self.bundle_a.read_bytes()).hexdigest()
        code, stdout, stderr = self.run_cli(
            ["catalog", "show", str(self.catalog_path), "alpha-mod"]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Name: Alpha Mod", stdout)
        self.assertIn("Description: Title flow.", stdout)
        self.assertIn("Author: Author", stdout)
        self.assertIn("Version: 1.2.3", stdout)
        self.assertIn("Homepage: https://example.test/alpha", stdout)
        self.assertIn("Tags: story", stdout)
        self.assertIn(f"Bundle SHA-256: {expected_sha}", stdout)
        self.assertIn("Bundle kind: local", stdout)
        self.assertIn("Resolved bundle:", stdout)
        self.assertIn(f"--sha256 {expected_sha}", stdout)

        code, stdout, stderr = self.run_cli(
            ["catalog", "show", str(self.catalog_path), "missing-mod"]
        )
        self.assertEqual(code, 1)
        self.assertIn("not found", stderr)

    def test_cli_catalog_show_and_install_remote_entry(self):
        build_mod_catalog([self.bundle_a], self.catalog_path)
        data = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        data["entries"][0]["bundle"]["path"] = (
            "https://example.test/mods/alpha-mod.moonmod"
        )
        self.catalog_path.write_text(json.dumps(data), encoding="utf-8")
        loaded = load_mod_catalog(self.catalog_path)
        digest = loaded.entries[0].bundle_sha256
        code, stdout, stderr = self.run_cli(
            ["catalog", "show", str(self.catalog_path), "alpha-mod"]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Bundle kind: remote", stdout)
        self.assertIn("Download URL: https://example.test/mods/alpha-mod.moonmod", stdout)
        self.assertIn(f"Expected SHA-256: {digest}", stdout)
        self.assertIn(f'install "alpha-mod.moonmod" --sha256 {digest}', stdout)

        code, stdout, stderr = self.run_cli(
            ["catalog", "install", str(self.catalog_path), "alpha-mod"]
        )
        self.assertEqual(code, 1)
        self.assertIn("remote", stderr)
        self.assertIn("https://example.test/mods/alpha-mod.moonmod", stderr)
        self.assertIn(f"--sha256 {digest}", stderr)

    def test_cli_catalog_verify_skip_remote(self):
        build_mod_catalog([self.bundle_a, self.bundle_b], self.catalog_path)
        data = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        data["entries"][1]["bundle"]["path"] = (
            "https://example.test/mods/beta-mod.moonmod"
        )
        self.catalog_path.write_text(json.dumps(data), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            ["catalog", "verify", str(self.catalog_path)]
        )
        self.assertEqual(code, 1)
        self.assertIn("remote catalog entry", stderr)

        code, stdout, stderr = self.run_cli(
            ["catalog", "verify", str(self.catalog_path), "--skip-remote"]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("1 local bundle(s)", stdout)
        self.assertIn("skipped 1 remote entry", stdout)
        self.assertIn("alpha-mod", stdout)
        self.assertNotIn("beta-mod", stdout)

        self.bundle_a.write_bytes(self.bundle_a.read_bytes() + b"x")
        code, stdout, stderr = self.run_cli(
            ["catalog", "verify", str(self.catalog_path), "--skip-remote"]
        )
        self.assertEqual(code, 1)
        self.assertIn("size mismatch", stderr)

    def test_cli_catalog_install_local_dry_run_and_apply(self):
        build_mod_catalog([self.bundle_a, self.bundle_b], self.catalog_path)
        game = self.base / "game"
        (game / "Record/Content/Paks").mkdir(parents=True)
        (game / "Record/Content/Paks/Record-WindowsNoEditor.pak").write_bytes(
            b"base"
        )
        exe = game / "Record/Binaries/Win64/Record-Win64-Shipping.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"exe")
        (game / "Record/Content/Script.uep").write_bytes(b"uep")
        env = {
            "MOONANCHOR_RECORD_DIR": str(game),
            "MOONANCHOR_STATE_DIR": str(self.base / "state"),
            "MOONANCHOR_REPAK": "fake-repak.exe",
        }
        code, stdout, stderr = self.run_cli(
            ["catalog", "install", str(self.catalog_path), "alpha-mod"],
            env=env,
            mock_repak=True,
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Install plan: alpha-mod", stdout)
        self.assertIn("Dry run:", stdout)
        with mock.patch.object(cli_module, "ensure_game_not_running") as ensure:
            with mock.patch.dict("os.environ", env, clear=True), mock.patch.object(
                RepakCli,
                "pak_info",
                return_value=PakInfo(RECORD_PAK_MOUNT_POINT, RECORD_PAK_VERSION, 1),
            ), mock.patch.object(
                RepakCli,
                "hash_list",
                return_value={self.staged_a: self.sha_a},
            ), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = cli_module.main(
                    [
                        "catalog",
                        "install",
                        str(self.catalog_path),
                        "alpha-mod",
                        "--apply",
                    ]
                )
            self.assertEqual(code, 0)
            ensure.assert_called_once()
        self.assertTrue(
            (game / "Record/Content/Paks/alpha-mod_P.pak").is_file()
        )

        data = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        data["entries"][0]["pak"]["sha256"] = "0" * 64
        self.catalog_path.write_text(json.dumps(data), encoding="utf-8")
        code, stdout, stderr = self.run_cli(
            ["catalog", "install", str(self.catalog_path), "alpha-mod"],
            env=env,
            mock_repak=True,
        )
        self.assertEqual(code, 1)
        self.assertIn("metadata mismatch", stderr)


if __name__ == "__main__":
    unittest.main()
