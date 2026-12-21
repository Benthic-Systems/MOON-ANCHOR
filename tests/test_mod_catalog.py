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
from urllib import error as urlerror
from urllib import request as urlrequest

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
    download_catalog_bundle,
    load_catalog_metadata,
    load_mod_catalog,
    load_mod_catalog_url,
    render_catalog_page,
    resolve_catalog_bundle_path,
    resolve_catalog_bundle_url,
    verify_mod_catalog,
    verify_mod_catalog_entry,
    write_catalog_page,
)
from moonanchor.adapters.record import mod_catalog as mod_catalog_module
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

    def test_display_name_unicode_matches_shared_website_fixture(self):
        fixture_path = (
            ROOT / "tools" / "website" / "test-fixtures" / "catalog-display-names.json"
        )
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        for name in fixture["valid"]:
            with self.subTest(name=name):
                self.assertEqual(ModCatalogDisplay(name=name).name, name)
        for name in fixture["invalid"]:
            with self.subTest(name=name):
                with self.assertRaises(ModCatalogError):
                    ModCatalogDisplay(name=name)
        for tags in fixture["duplicate_tags"]:
            with self.subTest(tags=tags):
                with self.assertRaises(ModCatalogError):
                    ModCatalogDisplay(name="Example", tags=tags)
        for tags in fixture["distinct_tags"]:
            with self.subTest(tags=tags):
                ModCatalogDisplay(name="Example", tags=tags)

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


class FakeHttpResponse:
    def __init__(
        self,
        body=b"",
        *,
        status=200,
        headers=None,
        chunks=None,
        final_url=None,
        read_error=None,
    ):
        if chunks is None:
            chunks = [body] if body else []
        self.chunks = list(chunks)
        self.status = status
        self.headers = {} if headers is None else dict(headers)
        self.final_url = final_url
        self.read_error = read_error
        self.closed = False

    def read(self, size=-1):
        if self.read_error is not None:
            raise self.read_error
        if not self.chunks:
            return b""
        return self.chunks.pop(0)

    def geturl(self):
        return self.final_url

    def close(self):
        self.closed = True


class HostedCatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.dist = self.base / "dist"
        self.bundles_dir = self.dist / "bundles"
        self.bundles_dir.mkdir(parents=True)
        built_a, self.staged_a, self.sha_a = build_bundle(
            self.base, mod_id="alpha-mod"
        )
        built_b, self.staged_b, self.sha_b = build_bundle(
            self.base, mod_id="beta-mod", pak_bytes=b"other pak bytes"
        )
        self.bundle_a = self.bundles_dir / "alpha-mod.moonmod"
        self.bundle_b = self.bundles_dir / "beta-mod.moonmod"
        built_a.replace(self.bundle_a)
        built_b.replace(self.bundle_b)
        self.catalog_path = self.dist / "catalog.json"
        build_mod_catalog([self.bundle_a, self.bundle_b], self.catalog_path)
        self.catalog_bytes = self.catalog_path.read_bytes()
        self.catalog_url = "https://example.test/site/catalog.json"
        self.url_a = "https://example.test/site/bundles/alpha-mod.moonmod"
        self.url_b = "https://example.test/site/bundles/beta-mod.moonmod"

    def network(self, responses):
        opened = []

        def fake_open(url, timeout):
            opened.append(url)
            if url not in responses:
                raise AssertionError(f"unexpected URL: {url}")
            value = responses[url]
            if isinstance(value, list):
                value = value.pop(0)
            if isinstance(value, BaseException):
                raise value
            if isinstance(value, bytes):
                value = FakeHttpResponse(value, final_url=url)
            if isinstance(value, FakeHttpResponse) and value.final_url is None:
                value.final_url = url
            return value

        return (
            mock.patch.object(
                mod_catalog_module,
                "_open_https",
                side_effect=fake_open,
            ),
            opened,
        )

    def load_remote_catalog(self, responses=None):
        mapping = {self.catalog_url: self.catalog_bytes}
        if responses:
            mapping.update(responses)
        patcher, opened = self.network(mapping)
        with patcher:
            catalog = load_mod_catalog_url(self.catalog_url)
        return catalog, opened

    def make_game(self):
        game = self.base / "game"
        (game / "Record/Content/Paks").mkdir(parents=True)
        (game / "Record/Content/Paks/Record-WindowsNoEditor.pak").write_bytes(
            b"base"
        )
        exe = game / "Record/Binaries/Win64/Record-Win64-Shipping.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"exe")
        (game / "Record/Content/Script.uep").write_bytes(b"uep")
        return game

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

    def test_load_remote_catalog_resolves_relative_urls(self):
        catalog, opened = self.load_remote_catalog()
        self.assertEqual(opened, [self.catalog_url])
        self.assertIsNone(catalog.path)
        self.assertEqual(catalog.source_url, self.catalog_url)
        self.assertEqual(catalog.location, self.catalog_url)
        self.assertTrue(catalog.is_remote)
        self.assertEqual(catalog.format_version, 2)
        self.assertEqual(
            [entry.mod_id for entry in catalog.entries],
            ["alpha-mod", "beta-mod"],
        )
        self.assertEqual(
            resolve_catalog_bundle_url(catalog, catalog.entries[0]),
            self.url_a,
        )
        self.assertEqual(
            resolve_catalog_bundle_url(catalog, catalog.entries[1]),
            self.url_b,
        )
        local = load_mod_catalog(self.catalog_path)
        self.assertFalse(local.is_remote)
        self.assertEqual(local.location, str(self.catalog_path))
        self.assertIsNone(
            resolve_catalog_bundle_url(local, local.entries[0])
        )
        foreign = json.loads(self.catalog_bytes)
        foreign["entries"][0]["mod_id"] = "aaa-foreign"
        foreign_path = self.dist / "foreign.json"
        foreign_path.write_text(json.dumps(foreign), encoding="utf-8")
        foreign_catalog = load_mod_catalog(foreign_path)
        with self.assertRaisesRegex(ModCatalogError, "does not belong"):
            resolve_catalog_bundle_url(local, foreign_catalog.entries[0])
        with self.assertRaisesRegex(ModCatalogError, "remote catalog entry"):
            resolve_catalog_bundle_path(catalog, catalog.entries[0])
        with self.assertRaisesRegex(ModCatalogError, "remote catalog entry"):
            verify_mod_catalog_entry(catalog, "alpha-mod")

    def test_remote_catalog_url_validation_and_response_errors(self):
        invalid_urls = [
            "http://example.test/site/catalog.json",
            "https://user:pass@example.test/site/catalog.json",
            "https://example.test/site/catalog.json#fragment",
            "https://example.test/site/catalog.txt",
            "https://example.test/site/catalog.json?bad=`x`",
            "https://example.test/ /catalog.json",
            "ftp://example.test/catalog.json",
            "not-a-url",
        ]
        patcher, opened = self.network({})
        with patcher:
            for url in invalid_urls:
                with self.subTest(url=url):
                    with self.assertRaises(ModCatalogError):
                        load_mod_catalog_url(url)
        self.assertEqual(opened, [])

        cases = [
            (
                FakeHttpResponse(b"not json", final_url=self.catalog_url),
                "malformed",
            ),
            (
                FakeHttpResponse(b"[]", final_url=self.catalog_url),
                "must be an object",
            ),
            (
                FakeHttpResponse(
                    status=404,
                    headers={"Content-Length": "0"},
                    final_url=self.catalog_url,
                ),
                "HTTP status 404",
            ),
            (
                urlerror.HTTPError(self.catalog_url, 404, "Not Found", {}, None),
                "HTTP 404",
            ),
            (
                FakeHttpResponse(
                    b"x",
                    headers={"Content-Encoding": "gzip"},
                    final_url=self.catalog_url,
                ),
                "Content-Encoding",
            ),
            (
                FakeHttpResponse(
                    self.catalog_bytes,
                    headers={"Content-Length": "1"},
                    final_url=self.catalog_url,
                ),
                "truncated or changed",
            ),
            (
                FakeHttpResponse(
                    headers={"Content-Length": "not-a-number"},
                    final_url=self.catalog_url,
                ),
                "invalid Content-Length",
            ),
            (
                FakeHttpResponse(
                    self.catalog_bytes,
                    final_url="http://example.test/site/catalog.json",
                ),
                "plain https",
            ),
            (
                FakeHttpResponse(
                    self.catalog_bytes,
                    read_error=OSError("connection reset"),
                    final_url=self.catalog_url,
                ),
                "failed to download",
            ),
        ]
        for response, pattern in cases:
            with self.subTest(pattern=pattern):
                patcher, opened = self.network({self.catalog_url: response})
                with patcher, self.assertRaisesRegex(ModCatalogError, pattern):
                    load_mod_catalog_url(self.catalog_url)
                if isinstance(response, FakeHttpResponse):
                    self.assertTrue(response.closed)

        with mock.patch.object(mod_catalog_module, "_MAX_CATALOG_BYTES", 10):
            patcher, opened = self.network({self.catalog_url: self.catalog_bytes})
            with patcher, self.assertRaisesRegex(ModCatalogError, "exceeds 10"):
                load_mod_catalog_url(self.catalog_url)

        bad = json.loads(self.catalog_bytes)
        bad["entries"][0]["bundle"]["path"] = "../escape.moonmod"
        patcher, _ = self.network({self.catalog_url: json.dumps(bad).encode()})
        with patcher, self.assertRaises(ModCatalogError):
            load_mod_catalog_url(self.catalog_url)

    def test_https_redirect_handler_is_strict(self):
        handler = mod_catalog_module._HttpsOnlyRedirectHandler()
        request = urlrequest.Request(self.url_a)
        with self.assertRaisesRegex(ModCatalogError, "plain https"):
            handler.redirect_request(
                request,
                None,
                302,
                "Found",
                {},
                "http://example.test/site/bundles/alpha-mod.moonmod",
            )
        redirected = handler.redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "/site/bundles/alpha-mod.moonmod",
        )
        self.assertEqual(redirected.full_url, self.url_a)

    def test_download_bundle_verifies_and_refuses_bad_outputs(self):
        catalog, _ = self.load_remote_catalog()
        output = self.base / "downloads" / "alpha-mod.moonmod"
        output.parent.mkdir()
        patcher, opened = self.network({self.url_a: self.bundle_a.read_bytes()})
        with patcher:
            result = download_catalog_bundle(
                catalog, "alpha-mod", output
            )
        self.assertEqual(result, output)
        self.assertEqual(output.read_bytes(), self.bundle_a.read_bytes())
        self.assertEqual(opened, [self.url_a])
        self.assertEqual(
            [item.name for item in output.parent.iterdir()],
            ["alpha-mod.moonmod"],
        )

        patcher, opened = self.network({})
        with patcher:
            with self.assertRaisesRegex(ModCatalogError, "already exists"):
                download_catalog_bundle(catalog, "alpha-mod", output)
            with self.assertRaisesRegex(ModCatalogError, "end with .moonmod"):
                download_catalog_bundle(
                    catalog, "alpha-mod", self.base / "bad.zip"
                )
            with self.assertRaisesRegex(ModCatalogError, "does not exist"):
                download_catalog_bundle(
                    catalog,
                    "alpha-mod",
                    self.base / "missing" / "alpha-mod.moonmod",
                )
        self.assertEqual(opened, [])

        local = load_mod_catalog(self.catalog_path)
        patcher, opened = self.network({})
        with patcher, self.assertRaisesRegex(ModCatalogError, "local"):
            download_catalog_bundle(local, "alpha-mod", output)
        self.assertEqual(opened, [])

        absolute = self.dist / "remote-catalog.json"
        data = json.loads(self.catalog_bytes)
        data["entries"][0]["bundle"]["path"] = self.url_a
        absolute.write_text(json.dumps(data), encoding="utf-8")
        local_with_remote = load_mod_catalog(absolute)
        output2 = self.base / "absolute.moonmod"
        patcher, opened = self.network({self.url_a: self.bundle_a.read_bytes()})
        with patcher:
            download_catalog_bundle(local_with_remote, "alpha-mod", output2)
        self.assertEqual(output2.read_bytes(), self.bundle_a.read_bytes())

        fallback = self.base / "fallback.moonmod"
        patcher, opened = self.network({self.url_a: self.bundle_a.read_bytes()})
        with patcher, mock.patch.object(
            mod_catalog_module.os, "link", side_effect=OSError("no links")
        ):
            result = download_catalog_bundle(
                local_with_remote, "alpha-mod", fallback
            )
        self.assertEqual(result, fallback)
        self.assertEqual(fallback.read_bytes(), self.bundle_a.read_bytes())

    def test_download_bundle_rejects_size_hash_metadata_and_http_failures(self):
        catalog, _ = self.load_remote_catalog()
        output = self.base / "alpha-mod.moonmod"
        body = self.bundle_a.read_bytes()
        digest = hashlib.sha256(body).hexdigest()
        self.assertEqual(digest, catalog.entries[0].bundle_sha256)

        def assert_fails(response, pattern):
            patcher, opened = self.network({self.url_a: response})
            with patcher, self.assertRaisesRegex(ModCatalogError, pattern):
                download_catalog_bundle(catalog, "alpha-mod", output)
            self.assertFalse(output.exists())
            leftovers = [
                item
                for item in self.base.iterdir()
                if item.name.startswith(".moonanchor-download-")
            ]
            self.assertEqual(leftovers, [])
            if isinstance(response, FakeHttpResponse):
                self.assertTrue(response.closed)

        assert_fails(body[:-1], "size mismatch")
        assert_fails(
            FakeHttpResponse(
                chunks=[body, b"x"],
                headers={"Content-Length": str(len(body))},
            ),
            "size mismatch",
        )
        assert_fails(
            body[:-1] + bytes([body[-1] ^ 1]),
            "checksum mismatch",
        )
        assert_fails(
            FakeHttpResponse(body, status=503),
            "HTTP status 503",
        )
        assert_fails(
            urlerror.HTTPError(self.url_a, 500, "Server Error", {}, None),
            "HTTP 500",
        )
        assert_fails(
            FakeHttpResponse(
                body, headers={"Content-Length": str(len(body) + 1)}
            ),
            "size mismatch",
        )
        assert_fails(
            FakeHttpResponse(body, headers={"Content-Encoding": "br"}),
            "Content-Encoding",
        )
        assert_fails(
            FakeHttpResponse(body, read_error=OSError("reset")),
            "failed to download",
        )

        other_bundle, _, _ = build_bundle(
            self.base / "other", mod_id="other-mod", pak_bytes=b"other"
        )
        other_bytes = other_bundle.read_bytes()
        mismatched = json.loads(self.catalog_bytes)
        mismatched["entries"][0]["bundle"]["path"] = self.url_a
        mismatched["entries"][0]["bundle"]["sha256"] = hashlib.sha256(
            other_bytes
        ).hexdigest()
        mismatched["entries"][0]["bundle"]["size"] = len(other_bytes)
        mismatched["catalog_format_version"] = 2
        mismatch_path = self.dist / "mismatch.json"
        mismatch_path.write_text(json.dumps(mismatched), encoding="utf-8")
        mismatch_catalog = load_mod_catalog(mismatch_path)
        patcher, _ = self.network({self.url_a: other_bytes})
        with patcher, self.assertRaisesRegex(ModCatalogError, "mod_id mismatch"):
            download_catalog_bundle(mismatch_catalog, "alpha-mod", output)
        self.assertFalse(output.exists())

    def test_verify_download_and_skip_remote_behavior(self):
        catalog, _ = self.load_remote_catalog()
        with self.assertRaisesRegex(ModCatalogError, "cannot be combined"):
            verify_mod_catalog(catalog, skip_remote=True, download=True)
        patcher, opened = self.network({})
        with patcher, self.assertRaisesRegex(ModCatalogError, "remote catalog"):
            verify_mod_catalog(catalog)
        self.assertEqual(opened, [])
        self.assertEqual(verify_mod_catalog(catalog, skip_remote=True), ())

        patcher, opened = self.network(
            {
                self.url_a: self.bundle_a.read_bytes(),
                self.url_b: self.bundle_b.read_bytes(),
            }
        )
        with patcher:
            verified = verify_mod_catalog(catalog, download=True)
        self.assertEqual([entry.mod_id for entry in verified], ["alpha-mod", "beta-mod"])
        self.assertEqual(opened, [self.url_a, self.url_b])

        local = load_mod_catalog(self.catalog_path)
        data = json.loads(json.dumps(local.to_json_object()))
        data["entries"][1]["bundle"]["path"] = self.url_b
        mixed_path = self.dist / "mixed.json"
        mixed_path.write_text(json.dumps(data), encoding="utf-8")
        mixed = load_mod_catalog(mixed_path)
        with self.assertRaisesRegex(ModCatalogError, "cannot be combined"):
            verify_mod_catalog(mixed, skip_remote=True, download=True)
        patcher, opened = self.network({self.url_b: self.bundle_b.read_bytes()})
        with patcher:
            verified = verify_mod_catalog(mixed, download=True)
        self.assertEqual(len(verified), 2)
        self.assertEqual(opened, [self.url_b])

        data = json.loads(self.catalog_bytes)
        data["entries"][0]["bundle"]["size"] = 256 * 1024 * 1024 + 1
        huge_path = self.dist / "huge.json"
        huge_path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ModCatalogError, "bundle size exceeds"):
            load_mod_catalog(huge_path)

    def test_cli_hosted_catalog_list_show_and_verify(self):
        patcher, opened = self.network(
            {self.catalog_url: self.catalog_bytes}
        )
        with patcher:
            code, stdout, stderr = self.run_cli(
                ["catalog", "list", self.catalog_url]
            )
            self.assertEqual(code, 0, stderr)
            self.assertIn(f"Catalog: {self.catalog_url}", stdout)
            self.assertIn("Entries: 2 (local: 0, remote: 2)", stdout)
            self.assertIn("alpha-mod: (no display name)", stdout)
            self.assertIn("source=remote", stdout)

            code, stdout, stderr = self.run_cli(
                ["catalog", "list", self.catalog_url, "--json"]
            )
            self.assertEqual(code, 0, stderr)
            self.assertEqual(
                json.loads(stdout),
                json.loads(self.catalog_bytes.decode("utf-8")),
            )

            code, stdout, stderr = self.run_cli(
                ["catalog", "show", self.catalog_url, "alpha-mod"]
            )
            self.assertEqual(code, 0, stderr)
            self.assertIn("Bundle kind: remote", stdout)
            self.assertIn(f"Download URL: {self.url_a}", stdout)
            self.assertIn(
                f'catalog download "{self.catalog_url}" "alpha-mod" '
                '--output "alpha-mod.moonmod"',
                stdout,
            )
            self.assertIn(f'install "alpha-mod.moonmod" --sha256', stdout)

            code, stdout, stderr = self.run_cli(
                ["catalog", "verify", self.catalog_url]
            )
            self.assertEqual(code, 1)
            self.assertIn("remote catalog entry", stderr)

            code, stdout, stderr = self.run_cli(
                ["catalog", "verify", self.catalog_url, "--skip-remote"]
            )
            self.assertEqual(code, 0, stderr)
            self.assertIn("0 local bundle(s)", stdout)
            self.assertIn("skipped 2 remote entries", stdout)

            code, stdout, stderr = self.run_cli(
                ["catalog", "list", "http://example.test/catalog.json"]
            )
            self.assertEqual(code, 1)
            self.assertIn("local path or https:// URL", stderr)
            code, stdout, stderr = self.run_cli(
                ["catalog", "list", "ftp://example.test/catalog.json"]
            )
            self.assertEqual(code, 1)
            self.assertIn("local path or https:// URL", stderr)
        self.assertEqual(
            opened,
            [self.catalog_url] * 5,
        )

        patcher, opened = self.network(
            {
                self.catalog_url: self.catalog_bytes,
                self.url_a: self.bundle_a.read_bytes(),
                self.url_b: self.bundle_b.read_bytes(),
            }
        )
        with patcher:
            code, stdout, stderr = self.run_cli(
                ["catalog", "verify", self.catalog_url, "--download"]
            )
        self.assertEqual(code, 0, stderr)
        self.assertIn("2 bundle(s)", stdout)
        self.assertIn("alpha-mod", stdout)
        self.assertIn("beta-mod", stdout)
        self.assertEqual(opened, [self.catalog_url, self.url_a, self.url_b])

    def test_cli_catalog_download_and_install_download(self):
        output = self.base / "downloads" / "alpha-mod.moonmod"
        output.parent.mkdir()
        patcher, opened = self.network(
            {self.catalog_url: self.catalog_bytes, self.url_a: self.bundle_a.read_bytes()}
        )
        with patcher:
            code, stdout, stderr = self.run_cli(
                [
                    "catalog",
                    "download",
                    self.catalog_url,
                    "alpha-mod",
                    "--output",
                    str(output),
                ]
            )
            self.assertEqual(code, 0, stderr)
            self.assertIn("Downloaded alpha-mod:", stdout)
            self.assertIn(
                f"sha256={hashlib.sha256(self.bundle_a.read_bytes()).hexdigest()}",
                stdout,
            )
            self.assertEqual(output.read_bytes(), self.bundle_a.read_bytes())

            code, stdout, stderr = self.run_cli(
                [
                    "catalog",
                    "download",
                    self.catalog_url,
                    "alpha-mod",
                    "--output",
                    str(output),
                ]
            )
            self.assertEqual(code, 1)
            self.assertIn("already exists", stderr)
            code, stdout, stderr = self.run_cli(
                [
                    "catalog",
                    "download",
                    str(self.catalog_path),
                    "alpha-mod",
                    "--output",
                    str(self.base / "local.moonmod"),
                ]
            )
            self.assertEqual(code, 1)
            self.assertIn("local", stderr)
        self.assertEqual(
            opened, [self.catalog_url, self.url_a, self.catalog_url]
        )

        game = self.make_game()
        env = {
            "MOONANCHOR_RECORD_DIR": str(game),
            "MOONANCHOR_STATE_DIR": str(self.base / "state"),
            "MOONANCHOR_REPAK": "fake-repak.exe",
        }
        patcher, opened = self.network(
            {self.catalog_url: self.catalog_bytes, self.url_a: self.bundle_a.read_bytes()}
        )
        with patcher:
            code, stdout, stderr = self.run_cli(
                ["catalog", "install", self.catalog_url, "alpha-mod", "--download"],
                env=env,
                mock_repak=True,
            )
            self.assertEqual(code, 0, stderr)
            self.assertIn("Downloaded alpha-mod:", stdout)
            self.assertIn("Install plan: alpha-mod", stdout)
            self.assertIn("Dry run:", stdout)
            self.assertFalse(
                (game / "Record/Content/Paks/alpha-mod_P.pak").exists()
            )

            code, stdout, stderr = self.run_cli(
                ["catalog", "install", self.catalog_url, "alpha-mod"],
                env=env,
                mock_repak=True,
            )
            self.assertEqual(code, 1)
            self.assertIn("--download", stderr)
        self.assertEqual(
            opened,
            [
                self.catalog_url,
                self.url_a,
                self.catalog_url,
            ],
        )

        patcher, opened = self.network(
            {self.catalog_url: self.catalog_bytes, self.url_a: self.bundle_a.read_bytes()}
        )
        with patcher:
            code, stdout, stderr = self.run_cli(
                [
                    "catalog",
                    "install",
                    self.catalog_url,
                    "alpha-mod",
                    "--download",
                    "--apply",
                ],
                env=env,
                mock_repak=True,
            )
            self.assertEqual(code, 0, stderr)
            self.assertTrue(
                (game / "Record/Content/Paks/alpha-mod_P.pak").is_file()
            )

        patcher, opened = self.network({})
        with patcher:
            code, stdout, stderr = self.run_cli(
                [
                    "catalog",
                    "install",
                    str(self.catalog_path),
                    "alpha-mod",
                    "--download",
                ],
                env=env,
                mock_repak=True,
            )
            self.assertEqual(code, 1)
            self.assertIn("only applies to remote", stderr)
        self.assertEqual(opened, [])

    def test_cli_catalog_page_local_and_hosted(self):
        local_output = self.dist / "index.html"
        code, stdout, stderr = self.run_cli(
            [
                "catalog",
                "page",
                str(self.catalog_path),
                "--output",
                str(local_output),
                "--title",
                "My <Catalog>",
            ]
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Wrote catalog page:", stdout)
        self.assertIn("entries=2", stdout)
        page = local_output.read_text(encoding="utf-8")
        self.assertIn("<title>My &lt;Catalog&gt;</title>", page)
        self.assertIn("bundles/alpha-mod.moonmod", page)
        self.assertNotIn(str(self.base), page)
        self.assertIn("catalog.json", page)

        code, stdout, stderr = self.run_cli(
            [
                "catalog",
                "page",
                str(self.catalog_path),
                "--output",
                str(local_output),
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("already exists", stderr)

        hosted_output = self.dist / "hosted.html"
        patcher, opened = self.network(
            {self.catalog_url: self.catalog_bytes}
        )
        with patcher:
            code, stdout, stderr = self.run_cli(
                [
                    "catalog",
                    "page",
                    self.catalog_url,
                    "--output",
                    str(hosted_output),
                ]
            )
        self.assertEqual(code, 0, stderr)
        self.assertEqual(opened, [self.catalog_url])
        hosted = hosted_output.read_text(encoding="utf-8")
        self.assertIn(self.url_a, hosted)
        self.assertIn(self.url_b, hosted)
        self.assertIn(
            f'catalog download &quot;{self.catalog_url}&quot; '
            '&quot;alpha-mod&quot; --output &quot;alpha-mod.moonmod&quot;',
            hosted,
        )
        self.assertIn("--download", hosted)
        self.assertNotIn(str(self.base), hosted)

        bad_output = self.dist / "bad.html"
        code, stdout, stderr = self.run_cli(
            [
                "catalog",
                "page",
                "http://example.test/catalog.json",
                "--output",
                str(bad_output),
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("local path or https:// URL", stderr)
        self.assertFalse(bad_output.exists())

        code, stdout, stderr = self.run_cli(
            [
                "catalog",
                "page",
                str(self.catalog_path),
                "--output",
                str(bad_output),
                "--title",
                "   ",
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn("page title", stderr)
        self.assertFalse(bad_output.exists())


class CatalogPageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.dist = self.base / "dist"
        self.bundles = self.dist / "bundles"
        self.bundles.mkdir(parents=True)
        built_a, _, _ = build_bundle(self.base, mod_id="alpha-mod")
        built_b, _, _ = build_bundle(
            self.base, mod_id="beta-mod", pak_bytes=b"other pak bytes"
        )
        self.bundle_a = self.bundles / "alpha-mod.moonmod"
        self.bundle_b = self.bundles / "beta-mod.moonmod"
        built_a.replace(self.bundle_a)
        built_b.replace(self.bundle_b)
        self.catalog_path = self.dist / "catalog.json"

    def test_render_page_escapes_text_and_has_no_scripts(self):
        metadata = {
            "beta-mod": ModCatalogDisplay(name="Beta Mod"),
            "alpha-mod": ModCatalogDisplay(
                name='Alpha <script>alert("x")</script>',
                description="Uses & <b>bold</b> safely.",
                author='A "Quoted" <Author>',
                version="1.0.0",
                homepage="https://example.test/mod?a=1&b=2",
                tags=("<tag>", "quality&life"),
            ),
        }
        catalog = build_mod_catalog(
            [self.bundle_a, self.bundle_b],
            self.catalog_path,
            metadata=metadata,
        )
        page = render_catalog_page(catalog)
        self.assertEqual(page, render_catalog_page(catalog))
        self.assertTrue(page.startswith("<!DOCTYPE html>\n"))
        self.assertIn("default-src 'none'", page)
        self.assertIn("style-src 'unsafe-inline'", page)
        self.assertNotIn("<script", page)
        self.assertNotIn("<b>", page)
        self.assertIn(
            "Alpha &lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;", page
        )
        self.assertIn("Uses &amp; &lt;b&gt;bold&lt;/b&gt; safely.", page)
        self.assertIn("A &quot;Quoted&quot; &lt;Author&gt;", page)
        self.assertIn(
            'href="https://example.test/mod?a=1&amp;b=2"', page
        )
        self.assertIn("<li>&lt;tag&gt;</li><li>quality&amp;life</li>", page)
        self.assertIn("href=\"bundles/alpha-mod.moonmod\"", page)
        self.assertIn("bundles/beta-mod.moonmod", page)
        self.assertIn(catalog.entries[0].bundle_sha256, page)
        self.assertIn("catalog.json", page)
        self.assertIn("--apply", page)
        self.assertNotIn(str(self.base), page)
        self.assertNotIn("<img", page)
        self.assertNotIn("@import", page)
        self.assertEqual(page.count('<li class="entry">'), 2)
        self.assertIn("Profile record.pc", page)
        self.assertIn("Catalog format version 2", page)

    def test_write_page_validates_title_paths_and_no_overwrite(self):
        catalog = build_mod_catalog(
            [self.bundle_a, self.bundle_b], self.catalog_path
        )
        output = self.dist / "index.html"
        result = write_catalog_page(
            catalog, output, title="Catalog & <Index>"
        )
        self.assertEqual(result, output)
        content = output.read_text(encoding="utf-8")
        self.assertEqual(content, render_catalog_page(catalog, title="Catalog & <Index>"))
        self.assertIn("<title>Catalog &amp; &lt;Index&gt;</title>", content)
        with self.assertRaisesRegex(ModCatalogError, "already exists"):
            write_catalog_page(catalog, output)
        self.assertEqual(output.read_text(encoding="utf-8"), content)

        missing_parent = self.base / "missing" / "page.html"
        with self.assertRaisesRegex(ModCatalogError, "does not exist"):
            write_catalog_page(catalog, missing_parent)
        with self.assertRaisesRegex(ModCatalogError, "must be a path"):
            write_catalog_page(catalog, 42)  # type: ignore[arg-type]
        with self.assertRaisesRegex(ModCatalogError, "must be a ModCatalog"):
            render_catalog_page("not a catalog")  # type: ignore[arg-type]

        for bad_title in ("", "  spaced  ", "bad\x07title", "x" * 201):
            with self.subTest(title=bad_title[:20]):
                bad_output = self.dist / "bad.html"
                with self.assertRaisesRegex(ModCatalogError, "page title"):
                    write_catalog_page(catalog, bad_output, title=bad_title)
                self.assertFalse(bad_output.exists())

        with mock.patch.object(
            mod_catalog_module, "_MAX_CATALOG_PAGE_BYTES", 10
        ):
            with self.assertRaisesRegex(ModCatalogError, "exceeds 8 MiB"):
                render_catalog_page(catalog)
            never = self.dist / "never.html"
            with self.assertRaisesRegex(ModCatalogError, "exceeds 8 MiB"):
                write_catalog_page(catalog, never)
            self.assertFalse(never.exists())


if __name__ == "__main__":
    unittest.main()
