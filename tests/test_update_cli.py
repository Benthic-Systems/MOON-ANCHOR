import hashlib
import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import InstallPayload, InstallPayloadFile, Installer, cli, updater


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def payload(mod_id: str, files: dict[str, bytes], *, allow_replace=False):
    return InstallPayload(
        mod_id,
        tuple(
            InstallPayloadFile(
                path=path,
                data=data,
                sha256=sha256(data),
                size=len(data),
            )
            for path, data in files.items()
        ),
        allow_replace=allow_replace,
    )


class UpdateCliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        self.root.mkdir()
        self.state = self.base / "state"
        self.old = payload(
            "demo-mod",
            {"Record/Content/Paks/demo-mod_P.pak": b"old pak"},
        )
        self.new = payload(
            "demo-mod",
            {"Record/Content/Paks/demo-mod_P.pak": b"new pak"},
            allow_replace=True,
        )
        Installer(self.root, self.state).apply_install(self.old)
        self.bundle_path = self.base / "demo-mod.moonmod"
        self.bundle_path.write_bytes(b"bundle")
        self.bundle = SimpleNamespace(
            mod_id="demo-mod",
            archive_sha256=sha256(b"bundle"),
            archive_size=6,
        )

    def run_cli(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_update_mod_dry_run_and_apply(self):
        import moonanchor.adapters.record as record_adapter

        args = [
            "update-mod",
            str(self.bundle_path),
            "--game-root",
            str(self.root),
            "--state-dir",
            str(self.state),
            "--repak",
            "repak.exe",
        ]
        with mock.patch.object(
            record_adapter, "load_mod_bundle", return_value=self.bundle
        ), mock.patch.object(
            record_adapter, "verify_mod_bundle", return_value=self.new
        ), mock.patch.object(
            cli, "_resolve_repak", return_value="repak.exe"
        ):
            code, out, err = self.run_cli(args)
            self.assertEqual(code, 0, err)
            self.assertIn("Update plan: demo-mod", out)
            self.assertIn("replace: Record/Content/Paks/demo-mod_P.pak", out)
            self.assertIn("Dry run", out)
            self.assertEqual(
                (self.root / "Record/Content/Paks/demo-mod_P.pak").read_bytes(),
                b"old pak",
            )
            with mock.patch.object(
                cli, "ensure_game_not_running"
            ) as guard:
                code, out, err = self.run_cli(args + ["--apply"])
            self.assertEqual(code, 0, err)
            guard.assert_called_once()
            self.assertIn("Updated demo-mod", out)
            self.assertEqual(
                (self.root / "Record/Content/Paks/demo-mod_P.pak").read_bytes(),
                b"new pak",
            )
            code, out, err = self.run_cli(args + ["--apply"])
            self.assertEqual(code, 1)
            self.assertIn("already up to date", err)

    def test_update_mod_sha_pin_mismatch(self):
        import moonanchor.adapters.record as record_adapter

        with mock.patch.object(
            record_adapter, "load_mod_bundle", return_value=self.bundle
        ):
            code, _out, err = self.run_cli(
                [
                    "update-mod",
                    str(self.bundle_path),
                    "--sha256",
                    "0" * 64,
                    "--game-root",
                    str(self.root),
                    "--state-dir",
                    str(self.state),
                ]
            )
        self.assertEqual(code, 1)
        self.assertIn("bundle SHA-256 mismatch", err)

    def test_self_update_check_and_apply(self):
        up_to_date = updater.UpdateCheck(
            current_version="1.11.0",
            latest_version="1.11.0",
            update_available=False,
            tag_name="v1.11.0",
            release_url="https://example.test/release",
            notes="",
        )
        available = updater.UpdateCheck(
            current_version="1.11.0",
            latest_version="1.12.0",
            update_available=True,
            tag_name="v1.12.0",
            release_url="https://example.test/release",
            notes="notes",
            asset_name="moonanchor-1.12.0-win64.zip",
            asset_size=1234,
            asset_url="https://example.test/asset.zip",
            checksum_url="https://example.test/SHA256SUMS-windows-exe",
        )
        with mock.patch.object(
            updater, "check_for_update", return_value=up_to_date
        ):
            code, out, err = self.run_cli(["self-update", "--check"])
        self.assertEqual(code, 0, err)
        self.assertIn("is up to date", out)
        with mock.patch.object(
            updater, "check_for_update", return_value=available
        ):
            code, out, err = self.run_cli(["self-update", "--check"])
        self.assertEqual(code, 0, err)
        self.assertIn("Update available: 1.12.0", out)
        self.assertIn("1234 bytes", out)
        target = self.base / "install"
        target.mkdir()
        (target / "moonanchor.exe").write_bytes(b"exe")
        staged = updater.StagedUpdate(
            version="1.12.0",
            staging_dir=self.base / "stage",
            source_dir=self.base / "stage/moonanchor-1.12.0-win64",
            archive_path=self.base / "stage/archive.zip",
            archive_sha256="a" * 64,
            archive_size=1234,
        )
        with mock.patch.object(
            updater, "check_for_update", return_value=available
        ), mock.patch.object(
            updater, "self_update_install_dir", return_value=target
        ), mock.patch.object(
            updater, "stage_update", return_value=staged
        ) as stage, mock.patch.object(
            updater, "launch_update_helper"
        ) as launch:
            code, out, err = self.run_cli(["self-update", "--apply"])
        self.assertEqual(code, 0, err)
        stage.assert_called_once_with(available, target.parent)
        self.assertTrue(launch.call_args.kwargs["relaunch"] is False)
        self.assertIn("restart MOON ANCHOR", out)
        with mock.patch.object(
            updater,
            "check_for_update",
            side_effect=updater.UpdateError("offline"),
        ):
            code, _out, err = self.run_cli(["self-update", "--check"])
        self.assertEqual(code, 1)
        self.assertIn("offline", err)

    def test_hidden_apply_update_command_is_dispatched(self):
        with mock.patch.object(
            updater, "run_update_helper", return_value=0
        ) as helper:
            code = cli.main(
                ["__apply-update", "--source", "s", "--target", "t", "--old-pid", "1"]
            )
        self.assertEqual(code, 0)
        helper.assert_called_once_with(
            ["--source", "s", "--target", "t", "--old-pid", "1"]
        )

    def test_parser_includes_update_commands(self):
        parser = cli.build_parser()
        self.assertEqual(
            parser.parse_args(["self-update", "--check"]).command,
            "self-update",
        )
        args = parser.parse_args(
            [
                "update-mod",
                "demo.moonmod",
                "--game-root",
                "game",
                "--apply",
            ]
        )
        self.assertEqual(args.command, "update-mod")
        self.assertTrue(args.apply)
        self.assertEqual(args.bundle, Path("demo.moonmod"))


if __name__ == "__main__":
    unittest.main()
