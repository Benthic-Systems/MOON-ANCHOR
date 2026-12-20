from contextlib import redirect_stderr
import hashlib
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import InstallPayload, InstallPayloadFile
from moonanchor import cli as cli_module
from moonanchor import launcher as launcher_module
from moonanchor.install import Installer


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class GuidedLauncherTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        self.root.mkdir()
        self.state = self.base / "state"
        self.data = b"mod pak data"
        self.payload = InstallPayload(
            "demo-mod",
            (
                InstallPayloadFile(
                    path="Record/Content/Paks/demo-mod_P.pak",
                    data=self.data,
                    sha256=sha256(self.data),
                    size=len(self.data),
                ),
            ),
            allow_replace=False,
        )
        self.bundle = SimpleNamespace(
            mod_id="demo-mod",
            path=self.base / "demo.moonmod",
            archive_sha256=sha256(b"bundle data"),
            archive_size=123,
        )
        splash_data = b"splash pak data"
        self.splash_payload = InstallPayload(
            launcher_module.SPLASH_MOD_ID,
            (
                InstallPayloadFile(
                    path=(
                        "Record/Content/Paks/"
                        f"{launcher_module.SPLASH_MOD_ID}_P.pak"
                    ),
                    data=splash_data,
                    sha256=sha256(splash_data),
                    size=len(splash_data),
                ),
            ),
            allow_replace=False,
        )
        self.splash_pak = (
            self.base
            / "extras"
            / launcher_module.SPLASH_MOD_ID
            / f"{launcher_module.SPLASH_MOD_ID}.pak"
        )

    def run_menu(
        self,
        answers,
        *,
        opener=None,
        env=None,
        pause_on_exit=False,
        prompt_log=None,
    ):
        outputs = []
        prompts = prompt_log if prompt_log is not None else []
        iterator = iter(list(answers))

        def input_fn(prompt):
            prompts.append(prompt)
            try:
                return next(iterator)
            except StopIteration:
                raise EOFError

        code = launcher_module.run_launcher(
            game_root=self.root,
            state_dir=self.state,
            repak_path="fake-repak",
            input_fn=input_fn,
            output_fn=outputs.append,
            opener=opener or (lambda url: True),
            pause_on_exit=pause_on_exit,
            env={} if env is None else env,
        )
        return code, "\n".join(outputs), prompts

    def installed_pak(self, mod_id):
        return (
            self.root
            / "Record/Content/Paks"
            / f"{mod_id}_P.pak"
        )

    def test_menu_starts_and_exits_on_zero(self):
        code, out, _ = self.run_menu(["0"])
        self.assertEqual(code, 0)
        self.assertIn("guided player menu", out)
        self.assertIn("Game folder:", out)
        self.assertIn("State folder:", out)
        self.assertIn("Install a mod (.moonmod file)", out)
        self.assertIn("Open AP Planner website (online)", out)
        self.assertNotIn("MOON ANCHOR startup splash", out)
        self.assertFalse(self.state.exists())

    def test_install_mod_dry_run_confirm_and_remove_restores(self):
        mod_file = self.base / "demo mod.moonmod"
        mod_file.write_bytes(b"bundle bytes")
        answers = [
            "1",
            f'  "{mod_file}"  ',
            "y",
            "2",
            "1",
            "y",
            "0",
        ]
        with (
            mock.patch.object(
                launcher_module, "_resolve_repak", return_value="repak.exe"
            ) as resolve,
            mock.patch.object(
                launcher_module,
                "_prepare_bundle",
                return_value=(self.bundle, self.payload),
            ) as prepare,
            mock.patch.object(
                launcher_module, "ensure_game_not_running"
            ) as guard,
        ):
            code, out, _ = self.run_menu(answers)
        self.assertEqual(code, 0)
        resolve.assert_called_once_with("fake-repak", {})
        prepare.assert_called_once_with(mod_file, "repak.exe")
        self.assertEqual(guard.call_count, 2)
        self.assertIn("Install plan: demo-mod", out)
        self.assertIn("create: Record/Content/Paks/demo-mod_P.pak", out)
        self.assertIn("Installed demo-mod: 1 file(s)", out)
        self.assertIn("Installed mods: 1", out)
        self.assertIn("Uninstall plan: demo-mod", out)
        self.assertIn("Uninstalled demo-mod: 1 file(s)", out)
        self.assertFalse(self.installed_pak("demo-mod").exists())
        self.assertFalse(
            (self.state / "installs/demo-mod.json").exists()
        )

    def test_install_cancelled_writes_nothing(self):
        mod_file = self.base / "demo.moonmod"
        mod_file.write_bytes(b"bundle bytes")
        with (
            mock.patch.object(
                launcher_module, "_resolve_repak", return_value="repak.exe"
            ),
            mock.patch.object(
                launcher_module,
                "_prepare_bundle",
                return_value=(self.bundle, self.payload),
            ),
            mock.patch.object(
                launcher_module, "ensure_game_not_running"
            ) as guard,
        ):
            code, out, _ = self.run_menu(
                ["1", str(mod_file), "n", "0"]
            )
        self.assertEqual(code, 0)
        self.assertIn("Install plan: demo-mod", out)
        self.assertIn("Cancelled.", out)
        guard.assert_not_called()
        self.assertFalse(self.installed_pak("demo-mod").exists())
        self.assertFalse(self.state.exists())

    def test_install_blocked_when_game_is_running(self):
        mod_file = self.base / "demo.moonmod"
        mod_file.write_bytes(b"bundle bytes")
        with (
            mock.patch.object(
                launcher_module, "_resolve_repak", return_value="repak.exe"
            ),
            mock.patch.object(
                launcher_module,
                "_prepare_bundle",
                return_value=(self.bundle, self.payload),
            ),
            mock.patch.object(
                launcher_module,
                "ensure_game_not_running",
                side_effect=ValueError(
                    "Fate/EXTRA Record is running; close the game first"
                ),
            ),
        ):
            code, out, _ = self.run_menu(
                ["1", str(mod_file), "y", "0"]
            )
        self.assertEqual(code, 0)
        self.assertIn("Could not install:", out)
        self.assertIn("close the game first", out)
        self.assertFalse(self.installed_pak("demo-mod").exists())

    def test_bad_menu_input_and_missing_paths_are_friendly(self):
        code, out, _ = self.run_menu(
            [
                "9",
                "1",
                "0",
                "1",
                str(self.base / "missing.moonmod"),
                "2",
                "0",
            ]
        )
        self.assertEqual(code, 0)
        self.assertIn("Please choose a number from the menu.", out)
        self.assertIn("Cancelled.", out)
        self.assertIn("Mod file not found:", out)
        self.assertIn("No mods are installed. Nothing to remove.", out)
        self.assertFalse(self.state.exists())

    def test_check_setup_reports_ok_and_failed_mods(self):
        Installer(self.root, self.state).apply_install(self.payload)
        code, out, _ = self.run_menu(["3", "0"])
        self.assertEqual(code, 0)
        self.assertIn("[ok] demo-mod: 1 file(s), 0 backup(s)", out)
        self.installed_pak("demo-mod").write_bytes(b"tampered")
        code, out, _ = self.run_menu(["3", "0"])
        self.assertEqual(code, 0)
        self.assertIn("[failed] demo-mod:", out)

    def test_optional_local_splash_installs_and_removes(self):
        self.splash_pak.parent.mkdir(parents=True)
        self.splash_pak.write_bytes(b"local splash pak")
        with (
            mock.patch.object(
                launcher_module, "_resolve_repak", return_value="repak.exe"
            ),
            mock.patch.object(
                launcher_module,
                "_prepare_splash",
                return_value=self.splash_payload,
            ) as prepare,
            mock.patch.object(
                launcher_module, "ensure_game_not_running"
            ) as guard,
        ):
            code, out, _ = self.run_menu(
                ["5", "y", "5", "y", "0"]
            )
        self.assertEqual(code, 0)
        prepare.assert_called_once()
        called_path, called_repak = prepare.call_args.args
        self.assertEqual(called_path.resolve(), self.splash_pak.resolve())
        self.assertEqual(called_repak, "repak.exe")
        self.assertEqual(guard.call_count, 2)
        self.assertIn(
            "Install MOON ANCHOR startup splash (optional local patch)",
            out,
        )
        self.assertIn("Optional local MOON ANCHOR splash:", out)
        self.assertIn(
            f"Installed {launcher_module.SPLASH_MOD_ID}: 1 file(s)", out
        )
        self.assertIn("Remove MOON ANCHOR startup splash", out)
        self.assertIn(
            f"Uninstalled {launcher_module.SPLASH_MOD_ID}: 1 file(s)", out
        )
        self.assertFalse(
            self.installed_pak(launcher_module.SPLASH_MOD_ID).exists()
        )

    def test_local_splash_patch_path_resolution(self):
        env_root = self.base / "appbase" / "roots" / "abc"
        expected = (
            self.base
            / "appbase"
            / "extras"
            / launcher_module.SPLASH_MOD_ID
            / f"{launcher_module.SPLASH_MOD_ID}.pak"
        )
        self.assertEqual(
            launcher_module.local_splash_patch_path(env_root, env={}),
            expected,
        )
        override = self.base / "custom" / "splash.pak"
        self.assertEqual(
            launcher_module.local_splash_patch_path(
                env_root, env={launcher_module.SPLASH_PATCH_ENV: str(override)}
            ),
            override,
        )

    def test_ap_planner_opens_only_on_explicit_choice(self):
        calls = []

        def opener(url):
            calls.append(url)
            return True

        code, out, _ = self.run_menu(["4", "0"], opener=opener)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [launcher_module.AP_PLANNER_URL])
        self.assertIn("Opening AP Planner in your browser", out)

        def failing_opener(url):
            raise RuntimeError("no browser available")

        code, out, _ = self.run_menu(
            ["4", "0"], opener=failing_opener
        )
        self.assertEqual(code, 0)
        self.assertIn("Could not open a browser automatically:", out)
        self.assertIn(
            f"Open this address manually: {launcher_module.AP_PLANNER_URL}",
            out,
        )

        code, out, _ = self.run_menu(
            ["4", "0"], opener=lambda url: False
        )
        self.assertEqual(code, 0)
        self.assertIn("No browser was opened automatically.", out)

    def test_eof_and_keyboard_interrupt_exit_cleanly(self):
        outputs = []

        def eof(prompt):
            raise EOFError

        code = launcher_module.run_launcher(
            game_root=self.root,
            state_dir=self.state,
            input_fn=eof,
            output_fn=outputs.append,
            env={},
            pause_on_exit=True,
        )
        self.assertEqual(code, 0)
        self.assertIn("guided player menu", "\n".join(outputs))

        def interrupt(prompt):
            raise KeyboardInterrupt

        code = launcher_module.run_launcher(
            game_root=self.root,
            state_dir=self.state,
            input_fn=interrupt,
            output_fn=outputs.append,
            env={},
        )
        self.assertEqual(code, 0)

    def test_startup_discovery_error_is_friendly_and_pauses(self):
        outputs = []
        prompts = []

        def input_fn(prompt):
            prompts.append(prompt)
            return ""

        with mock.patch.object(
            launcher_module,
            "_discover_game_root",
            side_effect=ValueError(
                "could not find a Record installation automatically"
            ),
        ):
            code = launcher_module.run_launcher(
                input_fn=input_fn,
                output_fn=outputs.append,
                pause_on_exit=True,
                env={},
            )
        self.assertEqual(code, 1)
        text = "\n".join(outputs)
        self.assertIn("Cannot start:", text)
        self.assertIn("could not find a Record installation", text)
        self.assertEqual(prompts, ["Press Enter to close..."])

    def test_cli_menu_command_and_frozen_no_arg_launch(self):
        parser = cli_module.build_parser()
        args = parser.parse_args(
            [
                "menu",
                "--game-root",
                str(self.root),
                "--state-dir",
                str(self.state),
                "--repak",
                "repak.exe",
            ]
        )
        self.assertEqual(args.command, "menu")
        with (
            mock.patch.object(
                cli_module, "_is_frozen", return_value=False
            ),
            mock.patch.object(
                launcher_module, "run_launcher", return_value=0
            ) as run,
        ):
            code = cli_module.main(
                [
                    "menu",
                    "--game-root",
                    str(self.root),
                    "--state-dir",
                    str(self.state),
                    "--repak",
                    "repak.exe",
                ]
            )
        self.assertEqual(code, 0)
        run.assert_called_once_with(
            game_root=self.root,
            state_dir=self.state,
            repak_path=Path("repak.exe"),
            pause_on_exit=False,
        )

        with (
            mock.patch.object(
                cli_module, "_is_frozen", return_value=True
            ),
            mock.patch.object(
                launcher_module, "run_launcher", return_value=0
            ) as run,
            mock.patch.object(
                sys, "argv", ["moonanchor.exe"]
            ),
        ):
            from moonanchor import gui as gui_module

            with mock.patch.object(
                gui_module, "run_gui", return_value=0
            ) as run_gui:
                code = cli_module.main()
        self.assertEqual(code, 0)
        run_gui.assert_called_once_with(hide_console_if_owned=True)
        run.assert_not_called()

        with (
            mock.patch.object(
                cli_module, "_is_frozen", return_value=True
            ),
            mock.patch.object(
                launcher_module, "run_launcher", return_value=0
            ) as run,
            mock.patch.object(
                sys, "argv", ["moonanchor.exe"]
            ),
        ):
            from moonanchor import gui as gui_module

            with mock.patch.object(
                gui_module,
                "run_gui",
                side_effect=gui_module.GuiUnavailableError("no Tk"),
            ):
                code = cli_module.main()
        self.assertEqual(code, 0)
        run.assert_called_once_with(pause_on_exit=True)

        from moonanchor import gui as gui_module

        with (
            mock.patch.object(
                cli_module, "_is_frozen", return_value=False
            ),
            mock.patch.object(
                gui_module, "run_gui", return_value=0
            ) as run_gui,
        ):
            code = cli_module.main(
                [
                    "gui",
                    "--game-root",
                    str(self.root),
                    "--state-dir",
                    str(self.state),
                    "--repak",
                    "repak.exe",
                ]
            )
        self.assertEqual(code, 0)
        run_gui.assert_called_once_with(
            game_root=self.root,
            state_dir=self.state,
            repak_path=Path("repak.exe"),
            hide_console_if_owned=False,
        )

        with (
            mock.patch.object(
                cli_module, "_is_frozen", return_value=True
            ),
            mock.patch.object(
                gui_module,
                "run_gui",
                side_effect=gui_module.GuiUnavailableError("no Tk"),
            ),
        ):
            err = io.StringIO()
            with redirect_stderr(err):
                code = cli_module.main(
                    [
                        "gui",
                        "--game-root",
                        str(self.root),
                        "--state-dir",
                        str(self.state),
                    ]
                )
        self.assertEqual(code, 1)
        self.assertIn("terminal menu", err.getvalue())
        self.assertIn("no Tk", err.getvalue())

        with (
            mock.patch.object(
                cli_module, "_is_frozen", return_value=False
            ),
            redirect_stderr(io.StringIO()),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cli_module.main([])
        self.assertEqual(ctx.exception.code, 2)

    def test_remove_cancelled_and_game_running_leave_mod_intact(self):
        Installer(self.root, self.state).apply_install(self.payload)
        with mock.patch.object(
            launcher_module,
            "ensure_game_not_running",
            side_effect=ValueError(
                "Fate/EXTRA Record is running; close the game first"
            ),
        ):
            code, out, _ = self.run_menu(["2", "1", "y", "0"])
        self.assertEqual(code, 0)
        self.assertIn("Could not remove mod:", out)
        self.assertIn("close the game first", out)
        self.assertTrue(self.installed_pak("demo-mod").exists())
        self.assertTrue((self.state / "installs/demo-mod.json").exists())

        with mock.patch.object(
            launcher_module, "ensure_game_not_running"
        ) as guard:
            code, out, _ = self.run_menu(["2", "1", "n", "0"])
        self.assertEqual(code, 0)
        self.assertIn("Cancelled.", out)
        guard.assert_not_called()
        self.assertTrue(self.installed_pak("demo-mod").exists())

    def test_manage_mods_rejects_non_ascii_and_huge_numbers(self):
        Installer(self.root, self.state).apply_install(self.payload)
        code, out, _ = self.run_menu(
            ["2", "\u00b2", "2", "9" * 5000, "0", "0"]
        )
        self.assertEqual(code, 0)
        self.assertGreaterEqual(
            out.count("Please choose a listed number."), 2
        )
        self.assertTrue(self.installed_pak("demo-mod").exists())

    def test_splash_override_cancel_and_verification_failure(self):
        custom = self.base / "custom" / "local-splash.pak"
        custom.parent.mkdir(parents=True)
        custom.write_bytes(b"custom pak")
        env = {launcher_module.SPLASH_PATCH_ENV: str(custom)}
        with (
            mock.patch.object(
                launcher_module, "_resolve_repak", return_value="repak.exe"
            ),
            mock.patch.object(
                launcher_module,
                "_prepare_splash",
                side_effect=ValueError("bad splash patch"),
            ) as prepare,
        ):
            code, out, _ = self.run_menu(["5", "0"], env=env)
        self.assertEqual(code, 0)
        prepare.assert_called_once_with(custom, "repak.exe")
        self.assertIn(
            "Install MOON ANCHOR startup splash (optional local patch)",
            out,
        )
        self.assertIn("Could not read local splash patch:", out)
        self.assertIn("bad splash patch", out)

        with (
            mock.patch.object(
                launcher_module, "_resolve_repak", return_value="repak.exe"
            ),
            mock.patch.object(
                launcher_module,
                "_prepare_splash",
                return_value=self.splash_payload,
            ),
            mock.patch.object(
                launcher_module, "ensure_game_not_running"
            ) as guard,
        ):
            code, out, _ = self.run_menu(["5", "n", "0"], env=env)
        self.assertEqual(code, 0)
        self.assertIn("Optional local MOON ANCHOR splash:", out)
        self.assertIn("Cancelled.", out)
        guard.assert_not_called()
        self.assertFalse(
            self.installed_pak(launcher_module.SPLASH_MOD_ID).exists()
        )

    def test_prepare_wrappers_call_adapter_apis(self):
        import moonanchor.adapters.record as record_adapter

        bundle = SimpleNamespace(mod_id="demo-mod")
        payload = SimpleNamespace(mod_id="demo-mod")
        with (
            mock.patch.object(
                record_adapter, "load_mod_bundle", return_value=bundle
            ) as load,
            mock.patch.object(
                record_adapter, "verify_mod_bundle", return_value=payload
            ) as verify,
        ):
            result = launcher_module._prepare_bundle(
                Path("demo.moonmod"), "repak.exe"
            )
        self.assertEqual(result, (bundle, payload))
        load.assert_called_once_with(Path("demo.moonmod"))
        verify.assert_called_once()
        self.assertIs(verify.call_args.args[0], bundle)
        self.assertIsInstance(
            verify.call_args.args[1], record_adapter.RepakCli
        )

        verified = SimpleNamespace(mod_id=launcher_module.SPLASH_MOD_ID)
        with (
            mock.patch.object(
                record_adapter, "verify_patch_pak", return_value=verified
            ) as verify_pak,
            mock.patch.object(
                record_adapter,
                "patch_pak_install_payload",
                return_value=payload,
            ) as payload_fn,
        ):
            result = launcher_module._prepare_splash(
                Path("splash.pak"), "repak.exe"
            )
        self.assertIs(result, payload)
        verify_pak.assert_called_once()
        self.assertEqual(verify_pak.call_args.args[0], Path("splash.pak"))
        self.assertIsInstance(
            verify_pak.call_args.args[1], record_adapter.RepakCli
        )
        self.assertEqual(
            verify_pak.call_args.kwargs["mod_id"],
            launcher_module.SPLASH_MOD_ID,
        )
        payload_fn.assert_called_once_with(verified)

    def test_resolve_repak_passes_injected_env(self):
        import moonanchor.adapters.record as record_adapter

        with mock.patch.object(
            record_adapter,
            "find_repak_executable",
            return_value="resolved-repak.exe",
        ) as finder:
            resolved = launcher_module._resolve_repak(
                "repak.exe", {"MOONANCHOR_REPAK": "env-repak.exe"}
            )
        self.assertEqual(resolved, "resolved-repak.exe")
        finder.assert_called_once_with(
            "repak.exe", env={"MOONANCHOR_REPAK": "env-repak.exe"}
        )


if __name__ == "__main__":
    unittest.main()
