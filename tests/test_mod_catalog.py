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
    ModCatalogError,
    PakInfo,
    RECORD_PAK_MOUNT_POINT,
    RECORD_PAK_VERSION,
    RepakCli,
    build_mod_bundle,
    build_mod_catalog,
    load_mod_catalog,
    verify_mod_catalog,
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


if __name__ == "__main__":
    unittest.main()
