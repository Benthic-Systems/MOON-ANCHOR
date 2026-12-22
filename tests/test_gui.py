import hashlib
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import AssetCache, InstallPayload, InstallPayloadFile
from moonanchor import gui as gui_module
from moonanchor.install import Installer
from tests.test_mod_creator import DT_TARGET, write_assets
from tests.test_record_data_asset import build_asset_fixture
from tests.test_record_datatable import build_fixture


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class GuiSessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        self.root.mkdir()
        self.state = self.base / "state"
        self.data = b"gui mod data"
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
        self.mod_file = self.base / "demo mod.moonmod"
        self.mod_file.write_bytes(b"bundle bytes")
        splash = b"splash data"
        self.splash_payload = InstallPayload(
            gui_module.SPLASH_MOD_ID,
            (
                InstallPayloadFile(
                    path=(
                        "Record/Content/Paks/"
                        f"{gui_module.SPLASH_MOD_ID}_P.pak"
                    ),
                    data=splash,
                    sha256=sha256(splash),
                    size=len(splash),
                ),
            ),
            allow_replace=False,
        )
        self.splash_pak = (
            self.base
            / "extras"
            / gui_module.SPLASH_MOD_ID
            / f"{gui_module.SPLASH_MOD_ID}.pak"
        )
        self.opened = []
        self.session = gui_module.ModManagerSession(
            Installer(self.root, self.state),
            repak_path="fake-repak",
            env={},
            opener=self.opener,
        )

    def opener(self, url):
        self.opened.append(url)
        return True

    def installed_pak(self, mod_id):
        return self.root / "Record/Content/Paks" / f"{mod_id}_P.pak"

    def test_format_helpers_and_empty_snapshot(self):
        self.assertEqual(gui_module.format_size(512), "512 bytes")
        self.assertEqual(gui_module.format_size(403410), "394.0 KB")
        self.assertEqual(gui_module.format_size(8299488), "7.9 MB")
        self.assertEqual(gui_module.display_name_for("demo-mod"), "demo-mod")
        self.assertEqual(
            gui_module.display_name_for(gui_module.SPLASH_MOD_ID),
            gui_module.SPLASH_DISPLAY_NAME,
        )
        snapshot = self.session.snapshot()
        self.assertEqual(snapshot.game_root, self.root.resolve())
        self.assertEqual(snapshot.mods, ())
        self.assertFalse(snapshot.splash_installed)
        self.assertFalse(snapshot.splash_available)

    def test_prepare_install_shows_exact_plan_then_applies_and_removes(self):
        with mock.patch.object(
            gui_module, "_resolve_repak", return_value="repak.exe"
        ) as resolve, mock.patch.object(
            gui_module,
            "_prepare_bundle",
            return_value=(self.bundle, self.payload),
        ) as prepare:
            change = self.session.prepare_install_mod(
                f' "{self.mod_file}" '
            )
        resolve.assert_called_once_with("fake-repak", {})
        prepare.assert_called_once_with(self.mod_file, "repak.exe")
        self.assertEqual(change.action, "install")
        self.assertEqual(change.mod_id, "demo-mod")
        self.assertEqual(change.confirm_label, "Install mod")
        self.assertEqual(change.title, "Install plan: demo-mod")
        plan_text = "\n".join(change.plan_lines)
        self.assertIn("mod id: demo-mod", plan_text)
        self.assertIn(f"mod file: {self.mod_file}", plan_text)
        self.assertIn(
            f"mod file sha256: {self.bundle.archive_sha256}", plan_text
        )
        self.assertIn("mod file size: 123 bytes", plan_text)
        self.assertIn(
            "create: Record/Content/Paks/demo-mod_P.pak", plan_text
        )
        self.assertIn(f"size: {len(self.data)} bytes", plan_text)
        self.assertIn(f"sha256: {sha256(self.data)}", plan_text)
        self.assertFalse(self.state.exists())
        self.assertFalse(self.installed_pak("demo-mod").exists())

        with mock.patch.object(
            gui_module, "ensure_game_not_running"
        ) as guard:
            record = self.session.apply_change(change)
        guard.assert_called_once_with(self.root.resolve())
        self.assertEqual(record.mod_id, "demo-mod")
        self.assertTrue(self.installed_pak("demo-mod").is_file())

        snapshot = self.session.snapshot()
        self.assertEqual(len(snapshot.mods), 1)
        summary = snapshot.mods[0]
        self.assertEqual(summary.mod_id, "demo-mod")
        self.assertEqual(summary.file_count, 1)
        self.assertEqual(summary.size, len(self.data))
        self.assertEqual(summary.backup_count, 0)

        change = self.session.prepare_remove("demo-mod")
        self.assertEqual(change.action, "remove")
        self.assertEqual(change.confirm_label, "Remove mod")
        text = "\n".join(change.plan_lines)
        self.assertIn("Uninstall plan", change.title)
        self.assertIn("remove: Record/Content/Paks/demo-mod_P.pak", text)
        self.assertIn(f"installed sha256: {sha256(self.data)}", text)
        with mock.patch.object(
            gui_module, "ensure_game_not_running"
        ) as guard:
            record = self.session.apply_change(change)
        self.assertEqual(record.mod_id, "demo-mod")
        self.assertFalse(self.installed_pak("demo-mod").exists())
        self.assertEqual(self.session.snapshot().mods, ())

    def test_install_blocked_when_game_running_leaves_files_untouched(self):
        with mock.patch.object(
            gui_module, "_resolve_repak", return_value="repak.exe"
        ), mock.patch.object(
            gui_module,
            "_prepare_bundle",
            return_value=(self.bundle, self.payload),
        ):
            change = self.session.prepare_install_mod(str(self.mod_file))
        with mock.patch.object(
            gui_module,
            "ensure_game_not_running",
            side_effect=ValueError(
                "Fate/EXTRA Record is running; close the game first"
            ),
        ) as guard:
            with self.assertRaises(gui_module.ManagerError) as ctx:
                self.session.apply_change(change)
        guard.assert_called_once()
        self.assertIn("Could not install:", str(ctx.exception))
        self.assertIn("close the game first", str(ctx.exception))
        self.assertFalse(self.installed_pak("demo-mod").exists())
        self.assertFalse(self.state.exists())

    def test_prepare_install_errors_are_friendly(self):
        with self.assertRaisesRegex(
            gui_module.ManagerError, "Choose a .moonmod"
        ):
            self.session.prepare_install_mod("  ")
        with self.assertRaisesRegex(
            gui_module.ManagerError, "Mod file not found"
        ):
            self.session.prepare_install_mod(
                str(self.base / "missing.moonmod")
            )
        with mock.patch.object(
            gui_module, "_resolve_repak", return_value="repak.exe"
        ), mock.patch.object(
            gui_module,
            "_prepare_bundle",
            side_effect=ValueError("bad bundle"),
        ):
            with self.assertRaisesRegex(
                gui_module.ManagerError, "Could not read mod file: bad bundle"
            ):
                self.session.prepare_install_mod(str(self.mod_file))
        with mock.patch.object(
            gui_module, "_resolve_repak", return_value="repak.exe"
        ), mock.patch.object(
            gui_module,
            "_prepare_bundle",
            return_value=(self.bundle, self.payload),
        ), mock.patch.object(
            Installer,
            "plan_install",
            side_effect=ValueError("bad plan"),
        ):
            with self.assertRaisesRegex(
                gui_module.ManagerError, "Could not prepare install: bad plan"
            ):
                self.session.prepare_install_mod(str(self.mod_file))

    def test_rejected_apply_payload_and_missing_mod_remove(self):
        with mock.patch.object(
            gui_module, "_resolve_repak", return_value="repak.exe"
        ), mock.patch.object(
            gui_module,
            "_prepare_bundle",
            return_value=(self.bundle, self.payload),
        ):
            change = self.session.prepare_install_mod(str(self.mod_file))
        broken = gui_module.PreparedChange(
            **{**change.__dict__, "payload": None}
        )
        with mock.patch.object(gui_module, "ensure_game_not_running"):
            with self.assertRaisesRegex(
                gui_module.ManagerError, "Install request is incomplete"
            ):
                self.session.apply_change(broken)
        with self.assertRaisesRegex(
            gui_module.ManagerError, "Could not plan removal"
        ):
            self.session.prepare_remove("missing-mod")

    def test_check_setup_reports_ok_and_failed(self):
        Installer(self.root, self.state).apply_install(self.payload)
        rows = self.session.check_setup()
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].ok)
        self.assertEqual(rows[0].mod_id, "demo-mod")
        self.assertEqual(rows[0].file_count, 1)
        self.assertIn("Files match", rows[0].detail)
        self.installed_pak("demo-mod").write_bytes(b"tampered")
        rows = self.session.check_setup()
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0].ok)
        self.assertIn("hash mismatch", rows[0].detail)
        self.assertFalse(self.session.check_setup() is None)

    def test_splash_install_plan_and_remove(self):
        with self.assertRaisesRegex(
            gui_module.ManagerError, "No local MOON ANCHOR splash patch"
        ):
            self.session.prepare_install_splash()
        self.splash_pak.parent.mkdir(parents=True)
        self.splash_pak.write_bytes(b"local splash pak")
        snapshot = self.session.snapshot()
        self.assertTrue(snapshot.splash_available)
        self.assertFalse(snapshot.splash_installed)

        with mock.patch.object(
            gui_module, "_resolve_repak", return_value="repak.exe"
        ), mock.patch.object(
            gui_module,
            "_prepare_splash",
            return_value=self.splash_payload,
        ) as prepare:
            change = self.session.prepare_install_splash()
        prepare.assert_called_once()
        called_path, called_repak = prepare.call_args.args
        self.assertEqual(called_path.resolve(), self.splash_pak.resolve())
        self.assertEqual(called_repak, "repak.exe")
        self.assertTrue(change.is_splash)
        self.assertEqual(change.display_name, gui_module.SPLASH_DISPLAY_NAME)
        self.assertEqual(change.confirm_label, "Install splash")
        text = "\n".join(change.plan_lines)
        self.assertIn(f"mod id: {gui_module.SPLASH_MOD_ID}", text)
        self.assertIn(
            f"local patch: {self.splash_pak.resolve()}", text
        )
        self.assertTrue(
            any("local-only extra" in note for note in change.notes)
        )
        with mock.patch.object(gui_module, "ensure_game_not_running"):
            self.session.apply_change(change)
        snapshot = self.session.snapshot()
        self.assertTrue(snapshot.splash_installed)
        self.assertEqual(
            snapshot.mods[0].display_name, gui_module.SPLASH_DISPLAY_NAME
        )
        remove = self.session.prepare_remove(gui_module.SPLASH_MOD_ID)
        self.assertEqual(remove.confirm_label, "Remove splash")
        self.assertTrue(remove.is_splash)
        self.assertIn("Uninstall plan: MOON ANCHOR", remove.title)
        with mock.patch.object(gui_module, "ensure_game_not_running"):
            self.session.apply_change(remove)
        self.assertFalse(
            self.installed_pak(gui_module.SPLASH_MOD_ID).exists()
        )
        self.assertFalse(self.session.snapshot().splash_installed)

    def test_open_planner_only_when_called_and_reports_failures(self):
        self.assertEqual(self.opened, [])
        self.session.open_planner()
        self.assertEqual(self.opened, [gui_module.AP_PLANNER_URL])

        def failing(url):
            raise RuntimeError("no browser")

        session = gui_module.ModManagerSession(
            Installer(self.root, self.state),
            repak_path="fake-repak",
            env={},
            opener=failing,
        )
        with self.assertRaises(gui_module.ManagerError) as ctx:
            session.open_planner()
        self.assertIn("Could not open a browser", str(ctx.exception))
        self.assertIn(gui_module.AP_PLANNER_URL, str(ctx.exception))

        session = gui_module.ModManagerSession(
            Installer(self.root, self.state),
            repak_path="fake-repak",
            env={},
            opener=lambda url: False,
        )
        with self.assertRaisesRegex(
            gui_module.ManagerError, "No browser was opened"
        ):
            session.open_planner()


    def test_prepare_update_mod_preserves_stock_backup_and_replaces(self):
        stock = self.root / "Record" / "Data" / "config.bin"
        stock.parent.mkdir(parents=True)
        stock.write_bytes(b"original config")
        initial = InstallPayload(
            "demo-mod",
            (
                InstallPayloadFile(
                    path="Record/Data/config.bin",
                    data=b"mod v1",
                    sha256=sha256(b"mod v1"),
                    size=len(b"mod v1"),
                ),
            ),
            allow_replace=True,
        )
        updated = InstallPayload(
            "demo-mod",
            (
                InstallPayloadFile(
                    path="Record/Data/config.bin",
                    data=b"mod v2",
                    sha256=sha256(b"mod v2"),
                    size=len(b"mod v2"),
                ),
            ),
            allow_replace=True,
        )
        Installer(self.root, self.state).apply_install(initial)
        with mock.patch.object(
            gui_module, "_resolve_repak", return_value="repak.exe"
        ), mock.patch.object(
            gui_module,
            "_prepare_bundle",
            return_value=(self.bundle, updated),
        ):
            change = self.session.prepare_update_mod(
                "demo-mod", str(self.mod_file)
            )
        self.assertEqual(change.action, "update")
        self.assertEqual(change.confirm_label, "Update mod")
        self.assertEqual(change.title, "Update plan: demo-mod")
        text = "\n".join(change.plan_lines)
        self.assertIn("replace: Record/Data/config.bin", text)
        self.assertIn(f"current sha256: {sha256(b'mod v1')}", text)
        self.assertIn(f"new sha256: {sha256(b'mod v2')}", text)
        self.assertTrue(any("stay backed up" in note for note in change.notes))
        self.assertEqual(stock.read_bytes(), b"mod v1")
        with mock.patch.object(gui_module, "ensure_game_not_running"):
            record = self.session.apply_change(change)
        self.assertEqual(record.mod_id, "demo-mod")
        self.assertEqual(stock.read_bytes(), b"mod v2")
        with mock.patch.object(gui_module, "ensure_game_not_running"):
            self.session.apply_change(self.session.prepare_remove("demo-mod"))
        self.assertEqual(stock.read_bytes(), b"original config")

    def test_update_mod_rejects_wrong_bundle_and_duplicate_install(self):
        Installer(self.root, self.state).apply_install(self.payload)
        with mock.patch.object(
            gui_module, "_resolve_repak", return_value="repak.exe"
        ), mock.patch.object(
            gui_module,
            "_prepare_bundle",
            return_value=(self.bundle, self.payload),
        ):
            with self.assertRaisesRegex(
                gui_module.ManagerError, "already installed"
            ):
                self.session.prepare_install_mod(str(self.mod_file))
            with self.assertRaisesRegex(
                gui_module.ManagerError, "This file is for mod demo-mod, not other-mod"
            ):
                self.session.prepare_update_mod(
                    "other-mod", str(self.mod_file)
                )
        with self.assertRaisesRegex(
            gui_module.ManagerError, "Choose a newer .moonmod"
        ):
            self.session.prepare_update_mod("demo-mod", " ")

    def test_catalog_update_check_and_prepare(self):
        class FakeCatalog:
            def __init__(self, entry):
                self.entries = (entry,)
                self._entry = entry

            def entry(self, mod_id):
                if mod_id != self._entry.mod_id:
                    raise ValueError("missing")
                return self._entry

        Installer(self.root, self.state).apply_install(self.payload)
        entry = SimpleNamespace(
            mod_id="demo-mod",
            pak_sha256="f" * 64,
            bundle_size=123,
            bundle_sha256="a" * 64,
            display=SimpleNamespace(
                name="Demo Mod", description="desc", version="2.0"
            ),
        )
        import moonanchor.adapters.record as record_adapter

        with mock.patch.object(
            record_adapter,
            "load_mod_catalog_url",
            return_value=FakeCatalog(entry),
        ):
            updates = self.session.check_mod_updates(
                "https://example.test/catalog.json"
            )
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0].mod_id, "demo-mod")
        self.assertEqual(updates[0].available_version, "2.0")
        entry.pak_sha256 = sha256(self.data)
        with mock.patch.object(
            record_adapter,
            "load_mod_catalog_url",
            return_value=FakeCatalog(entry),
        ):
            self.assertEqual(
                self.session.check_mod_updates(
                    "https://example.test/catalog.json"
                ),
                (),
            )
        updated = InstallPayload(
            "demo-mod",
            (
                InstallPayloadFile(
                    path="Record/Content/Paks/demo-mod_P.pak",
                    data=b"new data",
                    sha256=sha256(b"new data"),
                    size=len(b"new data"),
                ),
            ),
            allow_replace=True,
        )
        downloaded = []

        def fake_download(catalog, mod_id, output_path):
            downloaded.append((mod_id, Path(output_path)))
            Path(output_path).write_bytes(b"downloaded bundle")
            return Path(output_path)

        with mock.patch.object(
            record_adapter,
            "load_mod_catalog_url",
            return_value=FakeCatalog(entry),
        ), mock.patch.object(
            record_adapter, "download_catalog_bundle", side_effect=fake_download
        ), mock.patch.object(
            gui_module, "_resolve_repak", return_value="repak.exe"
        ), mock.patch.object(
            gui_module,
            "_prepare_bundle",
            return_value=(self.bundle, updated),
        ):
            change = self.session.prepare_update_from_catalog(
                "https://example.test/catalog.json", "demo-mod"
            )
        self.assertEqual(change.action, "update")
        self.assertEqual(downloaded[0][0], "demo-mod")
        self.assertFalse(downloaded[0][1].exists())
        self.assertIn(
            "catalog: https://example.test/catalog.json",
            "\n".join(change.plan_lines),
        )
        with mock.patch.object(gui_module, "ensure_game_not_running"):
            self.session.apply_change(change)
        self.assertEqual(
            self.installed_pak("demo-mod").read_bytes(), b"new data"
        )
        with self.assertRaisesRegex(gui_module.ManagerError, "https URL"):
            self.session.check_mod_updates("  ")

    def test_run_gui_without_tk_raises_unavailable(self):
        with mock.patch.object(gui_module, "tk", None), mock.patch.object(
            gui_module, "ttk", None
        ), mock.patch.object(gui_module, "messagebox", None):
            with self.assertRaises(gui_module.GuiUnavailableError):
                gui_module.run_gui(
                    game_root=self.root, state_dir=self.state, env={}
                )
            with self.assertRaises(gui_module.GuiUnavailableError):
                gui_module.run_creator(env={})


def _tk_root_or_none():
    if gui_module.tk is None:
        return None
    try:
        root = gui_module.tk.Tk()
    except Exception:
        return None
    root.withdraw()
    return root


class TkWindowSmokeTests(unittest.TestCase):
    def setUp(self):
        self.root = _tk_root_or_none()
        if self.root is None:
            self.skipTest("Tk display is not available")
        self.addCleanup(self._destroy_root)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.game_root = self.base / "game"
        self.game_root.mkdir()
        self.state = self.base / "state"
        self.data = b"tk mod data"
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
            archive_sha256=sha256(b"bundle bytes"),
            archive_size=123,
        )
        self.mod_file = self.base / "demo mod.moonmod"
        self.mod_file.write_bytes(b"bundle bytes")
        self.opened = []
        self.session = gui_module.ModManagerSession(
            Installer(self.game_root, self.state),
            repak_path="fake-repak",
            env={},
            opener=self.opener,
        )
        self.settings_path = self.base / "settings.json"
        self.window = gui_module.ModManagerWindow(
            self.root, self.session, settings_path=self.settings_path
        )
        self.root.update_idletasks()

    def _destroy_root(self):
        try:
            self.root.destroy()
        except Exception:
            pass

    def opener(self, url):
        self.opened.append(url)
        return True

    def test_empty_state_and_splash_action_visibility(self):
        self.assertEqual(self.window._tree.get_children(), ())
        self.assertEqual(self.window._empty_label.winfo_manager(), "place")
        self.assertEqual(self.window._splash_button.winfo_manager(), "")
        self.assertTrue(self.window._remove_button.instate(["disabled"]))
        splash_pak = (
            self.base
            / "extras"
            / gui_module.SPLASH_MOD_ID
            / f"{gui_module.SPLASH_MOD_ID}.pak"
        )
        splash_pak.parent.mkdir(parents=True)
        splash_pak.write_bytes(b"local splash")
        self.assertTrue(self.window.refresh())
        self.assertEqual(self.window._splash_button.winfo_manager(), "pack")
        self.assertEqual(
            str(self.window._splash_button.cget("text")),
            "Install startup splash...",
        )
        self.window.open_planner()
        self.assertEqual(self.opened, [gui_module.AP_PLANNER_URL])
        self.assertIn("Opened AP Planner", self.window._status_var.get())

    def test_install_remove_cancel_and_setup_report(self):
        with mock.patch.object(
            gui_module.filedialog,
            "askopenfilename",
            return_value=str(self.mod_file),
        ), mock.patch.object(
            gui_module, "_resolve_repak", return_value="repak.exe"
        ), mock.patch.object(
            gui_module,
            "_prepare_bundle",
            return_value=(self.bundle, self.payload),
        ), mock.patch.object(
            gui_module, "ensure_game_not_running"
        ), mock.patch.object(
            self.window, "_show_plan_dialog", return_value=True
        ):
            self.window.install_mod()
        self.assertEqual(
            self.window._tree.get_children(), ("demo-mod",)
        )
        self.assertIn(
            "Installed demo-mod (1 file(s)).",
            self.window._status_var.get(),
        )
        self.assertTrue(self.window._remove_button.instate(["disabled"]))
        self.window._tree.selection_set("demo-mod")
        self.window._update_actions()
        self.assertFalse(self.window._remove_button.instate(["disabled"]))

        reports = []
        self.window._show_report = (
            lambda title, heading, body: reports.append((title, heading, body))
        )
        self.window.check_setup()
        self.assertEqual(len(reports), 1)
        self.assertIn("[ok] demo-mod", reports[0][2])
        self.assertIn("Setup check passed", self.window._status_var.get())

        self.window._tree.selection_set("demo-mod")
        self.window._update_actions()
        with mock.patch.object(
            gui_module, "ensure_game_not_running"
        ), mock.patch.object(
            self.window, "_show_plan_dialog", return_value=False
        ):
            self.window.remove_selected()
        self.assertEqual(
            self.window._tree.get_children(), ("demo-mod",)
        )
        self.assertIn("Cancelled", self.window._status_var.get())
        with mock.patch.object(
            gui_module, "ensure_game_not_running"
        ), mock.patch.object(
            self.window, "_show_plan_dialog", return_value=True
        ):
            self.window.remove_selected()
        self.assertEqual(self.window._tree.get_children(), ())
        self.assertIn(
            "Removed demo-mod (1 file(s)).",
            self.window._status_var.get(),
        )

    def test_update_selected_flow_and_settings_save(self):
        updated = InstallPayload(
            "demo-mod",
            (
                InstallPayloadFile(
                    path="Record/Content/Paks/demo-mod_P.pak",
                    data=b"updated data",
                    sha256=sha256(b"updated data"),
                    size=len(b"updated data"),
                ),
            ),
            allow_replace=True,
        )
        with mock.patch.object(
            gui_module.filedialog,
            "askopenfilename",
            return_value=str(self.mod_file),
        ), mock.patch.object(
            gui_module, "_resolve_repak", return_value="repak.exe"
        ), mock.patch.object(
            gui_module,
            "_prepare_bundle",
            return_value=(self.bundle, self.payload),
        ), mock.patch.object(
            gui_module, "ensure_game_not_running"
        ), mock.patch.object(
            self.window, "_show_plan_dialog", return_value=True
        ):
            self.window.install_mod()
        self.window._tree.selection_set("demo-mod")
        self.window._update_actions()
        self.assertFalse(self.window._update_button.instate(["disabled"]))
        with mock.patch.object(
            gui_module.filedialog,
            "askopenfilename",
            return_value=str(self.mod_file),
        ), mock.patch.object(
            gui_module, "_resolve_repak", return_value="repak.exe"
        ), mock.patch.object(
            gui_module,
            "_prepare_bundle",
            return_value=(self.bundle, updated),
        ), mock.patch.object(
            gui_module, "ensure_game_not_running"
        ), mock.patch.object(
            self.window, "_show_plan_dialog", return_value=True
        ):
            self.window.update_selected()
        self.assertEqual(
            (self.game_root / "Record/Content/Paks/demo-mod_P.pak").read_bytes(),
            b"updated data",
        )
        self.assertIn("Updated demo-mod", self.window._status_var.get())
        settings = gui_module.updater_module.AppSettings(
            auto_check_updates=False, mod_catalog_url=None
        )
        self.assertTrue(self.window._save_settings(settings))
        loaded = gui_module.updater_module.load_settings(self.settings_path)
        self.assertFalse(loaded.auto_check_updates)
        with mock.patch.object(
            gui_module.updater_module, "check_for_update"
        ) as check:
            self.window.startup_update_check()
        check.assert_not_called()

    def test_updates_dialog_opens_and_checks_for_app_update(self):
        seen = {}
        available = gui_module.updater_module.UpdateCheck(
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

        def find_dialog():
            return [
                child
                for child in self.root.winfo_children()
                if isinstance(child, gui_module.tk.Toplevel)
            ]

        def buttons_of(dialog):
            buttons = []
            _walk(dialog, buttons, "TButton")
            return {str(button.cget("text")): button for button in buttons}

        def interact():
            dialogs = find_dialog()
            if not dialogs:
                self.root.after(20, interact)
                return
            buttons = buttons_of(dialogs[0])
            seen["buttons"] = sorted(buttons)
            buttons["Check now"].invoke()
            self.root.after(30, finish)

        def finish():
            dialogs = find_dialog()
            if not dialogs:
                self.root.after(20, finish)
                return
            buttons = buttons_of(dialogs[0])
            seen["install_enabled"] = not buttons["Install update"].instate(
                ["disabled"]
            )
            buttons["Close"].invoke()

        def open_and_quit():
            self.window.open_updates_dialog()
            self.root.quit()

        with mock.patch.object(
            gui_module.updater_module, "check_for_update", return_value=available
        ):
            self.root.after(20, interact)
            self.root.after(60, open_and_quit)
            self.root.after(5000, self.root.quit)
            self.root.mainloop()
        self.assertIn("Check now", seen.get("buttons", []))
        self.assertIn("Install update", seen.get("buttons", []))
        self.assertIn("Check mod updates", seen.get("buttons", []))
        self.assertTrue(seen.get("install_enabled"))

    def test_plan_dialog_buttons_and_cancel(self):
        with mock.patch.object(
            gui_module, "_resolve_repak", return_value="repak.exe"
        ), mock.patch.object(
            gui_module,
            "_prepare_bundle",
            return_value=(self.bundle, self.payload),
        ):
            change = self.session.prepare_install_mod(str(self.mod_file))
        observed = {}
        result = {}

        def inspect_and_cancel():
            dialogs = [
                child
                for child in self.root.winfo_children()
                if isinstance(child, gui_module.tk.Toplevel)
            ]
            if not dialogs:
                self.root.after(20, inspect_and_cancel)
                return
            dialog = dialogs[0]
            dialog.update_idletasks()
            observed["title"] = dialog.title()
            buttons = []
            _walk(dialog, buttons, "TButton")
            observed["labels"] = sorted(
                str(button.cget("text")) for button in buttons
            )
            observed["heights_ok"] = all(
                button.winfo_height() >= button.winfo_reqheight()
                for button in buttons
            )
            text_widgets = []
            _walk(dialog, text_widgets, "Text")
            observed["body"] = text_widgets[0].get("1.0", "end")
            cancel = next(
                button
                for button in buttons
                if str(button.cget("text")) == "Cancel"
            )
            cancel.invoke()

        def open_dialog():
            result["value"] = self.window._show_plan_dialog(change)
            self.root.quit()

        self.root.deiconify()
        self.root.update_idletasks()
        self.root.after(20, inspect_and_cancel)
        self.root.after(50, open_dialog)
        self.root.after(5000, self.root.quit)
        self.root.mainloop()
        self.assertIn("value", result)
        self.assertFalse(result["value"])
        self.assertIn("Confirm mod install", observed.get("title", ""))
        self.assertIn("Install mod", observed.get("labels", []))
        self.assertIn("Cancel", observed.get("labels", []))
        self.assertTrue(observed.get("heights_ok"))
        self.assertIn("demo-mod", observed.get("body", ""))
        self.assertIn("demo-mod_P.pak", observed.get("body", ""))

    def test_mod_creator_entry_point_editing_and_preflight_smoke(self):
        self.assertTrue(
            self.window._creator_button.instate(["!disabled"])
        )
        self.assertEqual(
            str(self.window._creator_button.cget("text")),
            "Mod Creator...",
        )
        self.window.open_mod_creator()
        self.root.update_idletasks()
        creator = self.window._creator_window
        self.assertIsNotNone(creator)
        self.assertTrue(creator.exists())
        self.assertIn("Mod Creator", creator._window.title())

        dt_bundle = build_fixture()["bundle"]
        da_bundle = build_asset_fixture()["bundle"]
        dt_dir = self.base / "local" / "Record" / "Content" / "Test"
        dt_dir.mkdir(parents=True)
        dt_path = dt_dir / "DT_Test.uasset"
        dt_path.write_bytes(dt_bundle.files["DT_Test.uasset"])
        (dt_dir / "DT_Test.uexp").write_bytes(
            dt_bundle.files["DT_Test.uexp"]
        )
        da_dir = (
            self.base
            / "local"
            / "Record"
            / "Content"
            / "Record"
            / "Data"
            / "Item"
        )
        da_dir.mkdir(parents=True)
        da_path = da_dir / "DA_ITEM_CON_0001.uasset"
        da_path.write_bytes(da_bundle.files["DA_ITEM_CON_0001.uasset"])
        (da_dir / "DA_ITEM_CON_0001.uexp").write_bytes(
            da_bundle.files["DA_ITEM_CON_0001.uexp"]
        )

        with mock.patch.object(
            gui_module.filedialog,
            "askopenfilename",
            return_value=str(dt_path),
        ):
            creator.browse_asset_file()
        self.assertEqual(
            creator._asset_target_var.get(),
            "Record/Content/Test/DT_Test.uasset",
        )
        self.assertIsNotNone(creator.add_asset())
        self.assertIn("Loaded DataTable", creator._status_var.get())

        creator._asset_file_var.set(str(da_path))
        creator._asset_target_var.set(
            "Record/Content/Record/Data/Item/DA_ITEM_CON_0001.uasset"
        )
        self.assertIsNotNone(creator.add_asset())
        self.assertIn("Loaded DataAsset", creator._status_var.get())

        fields = creator._session.fields()
        level = next(
            field
            for field in fields
            if field.display_path == "Alpha.Level"
        )
        creator._tree.selection_set(creator._field_items[level.field_id])
        creator._on_tree_select()
        self.assertEqual(creator._selected_path_var.get(), "Alpha.Level")
        creator._editor_var.set("9")
        self.assertTrue(creator.apply_field_change())
        self.assertIn("Updated Alpha.Level", creator._status_var.get())
        self.assertEqual(
            creator._tree.item(
                creator._field_items[level.field_id], "values"
            )[2],
            "9",
        )

        nested = next(
            field
            for field in fields
            if field.display_path
            == "InFieldUse.InFieldEffects[0].NumericValues[0]"
        )
        creator._tree.selection_set(creator._field_items[nested.field_id])
        creator._on_tree_select()
        self.assertEqual(
            creator._selected_path_var.get(),
            "InFieldUse.InFieldEffects[0].NumericValues[0]",
        )
        creator._editor_var.set("50")
        self.assertTrue(creator.apply_field_change())
        self.assertEqual(
            creator._tree.item(
                creator._field_items[nested.field_id], "values"
            )[2],
            "50.0",
        )

        creator._mod_id_var.set("creator-smoke")
        creator._title_var.set("Creator Smoke")
        creator._description_var.set("Synthetic GUI smoke test.")
        preview = creator._manifest_text.get("1.0", "end")
        self.assertIn('"datatable.set_cell"', preview)
        self.assertIn('"dataasset.set_property"', preview)
        self.assertIn(
            "InFieldUse.InFieldEffects[0].NumericValues[0]", preview
        )

        # Invalid values show an inline error and do not alter the edit.
        creator._editor_var.set("not-a-number")
        self.assertFalse(creator.apply_field_change())
        self.assertIn("enter a number", creator._field_error_var.get())
        self.assertEqual(creator._session.modified_count, 2)

        # Unsupported fields are visible and explain why they cannot be
        # edited.
        unsupported = next(
            field
            for field in fields
            if field.display_path == "Alpha.Caption"
        )
        self.assertFalse(unsupported.editable)
        creator._tree.selection_set(
            creator._field_items[unsupported.field_id]
        )
        creator._on_tree_select()
        self.assertIn("Unsupported field", creator._status_var.get())
        self.assertIn("FText", creator._status_var.get())
        self.assertTrue(
            creator._apply_button.instate(["disabled"])
        )

        result = creator.run_preflight()
        self.assertIsNotNone(result)
        self.assertIn("Preflight passed", creator._status_var.get())
        report = creator._report_text.get("1.0", "end")
        self.assertIn("datatable.set_cell", report)
        self.assertIn("dataasset.set_property", report)

        creator._tree.selection_set(creator._field_items[level.field_id])
        creator._on_tree_select()
        creator._reset_selected_button.invoke()
        self.assertIn(
            "Reset Alpha.Level", creator._status_var.get()
        )
        creator._reset_all_button.invoke()
        self.assertIn("Reset 1 edit(s).", creator._status_var.get())
        self.assertEqual(creator._session.operations(), [])

        # Closing with edits asks first; refusing keeps the window open.
        creator._tree.selection_set(creator._field_items[level.field_id])
        creator._on_tree_select()
        creator._editor_var.set("11")
        self.assertTrue(creator.apply_field_change())
        with mock.patch.object(
            gui_module.messagebox, "askyesno", return_value=False
        ) as askyesno:
            creator.close()
        askyesno.assert_called_once()
        self.assertTrue(creator.exists())
        # Closing the manager goes through the Creator confirmation too.
        with mock.patch.object(
            gui_module.messagebox, "askyesno", return_value=False
        ) as askyesno:
            self.window.close()
        askyesno.assert_called_once()
        self.assertTrue(creator.exists())
        with mock.patch.object(
            gui_module.messagebox, "askyesno", return_value=True
        ):
            self.window.close()
        self.assertIsNone(self.window._creator_window)
        self.assertTrue(creator._closed)
        self.assertTrue(self.window._closing)

    def test_project_controls_and_asset_browser_smoke(self):
        project = gui_module.WorkbenchProject.create(
            mod_id="gui-project",
            title="GUI Project",
            description="Synthetic GUI project.",
            env={},
        )
        creator = gui_module.ModCreatorWindow(
            self.root, project.session, project=project
        )
        self.addCleanup(creator.close, confirm=False)
        self.assertTrue(hasattr(creator, "_undo_button"))
        self.assertTrue(hasattr(creator, "_preset_combo"))
        self.assertEqual(creator._project_path_var.get(), "Untitled project")

        dt_path, _, _, _ = write_assets(self.base)
        creator._asset_file_var.set(str(dt_path))
        creator._asset_target_var.set("Record/Content/Test/DT_Test.uasset")
        self.assertIsNotNone(creator.add_asset())
        self.assertEqual(len(project.assets()), 1)

        level = next(
            field
            for field in project.session.fields()
            if field.display_path == "Alpha.Level"
        )
        creator._tree.selection_set(creator._field_items[level.field_id])
        creator._on_tree_select()
        creator._editor_var.set("9")
        self.assertTrue(creator.apply_field_change())
        self.assertEqual(project.edits()[0].value, 9)

        path = self.base / "gui.moonproject"
        project.save(path)
        loaded = gui_module.WorkbenchProject.load(path, env={})
        creator._adopt_project(loaded)
        self.assertIn("gui.moonproject", creator._project_path_var.get())
        self.assertTrue(creator._tree.get_children())

        opened = []
        browser = gui_module.AssetBrowserWindow(
            self.root, opened.append, env={}
        )
        self.addCleanup(browser.close)
        browser._folder_var.set(
            str((self.base / "local-assets").resolve())
        )
        browser._load_folder()
        self.assertTrue(browser._items)
        supported = next(
            iid
            for iid, asset in browser._items.items()
            if asset.supported and asset.path.endswith("DT_Test.uasset")
        )
        browser._tree.selection_set(supported)
        browser._open_selected()
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened[0].kind, "datatable")

    def test_project_health_review_recovery_and_asset_undo_smoke(self):
        from dataclasses import replace

        project = gui_module.WorkbenchProject.create(
            mod_id="gui-project",
            title="GUI Project",
            description="Synthetic GUI project.",
            env={},
        )
        creator = gui_module.ModCreatorWindow(
            self.root, project.session, project=project
        )
        self.addCleanup(creator.close, confirm=False)
        dt_path, da_path, _dt_bundle, _da_bundle = write_assets(self.base)
        creator._asset_file_var.set(str(dt_path))
        creator._asset_target_var.set("Record/Content/Test/DT_Test.uasset")
        self.assertIsNotNone(creator.add_asset())
        level = next(
            field
            for field in project.session.fields()
            if field.display_path == "Alpha.Level"
        )
        creator._tree.selection_set(creator._field_items[level.field_id])
        creator._on_tree_select()
        creator._editor_var.set("9")
        self.assertTrue(creator.apply_field_change())

        # Asset history is reachable from the project bar buttons.
        creator._undo_button.invoke()
        self.assertEqual(project.edits(), ())
        creator._redo_button.invoke()
        self.assertEqual(len(project.edits()), 1)
        creator._asset_file_var.set(str(da_path))
        creator._asset_target_var.set("Record/Content/Test/DA_Test.uasset")
        self.assertIsNotNone(creator.add_asset())
        self.assertEqual(len(project.assets()), 2)
        creator._undo_button.invoke()
        self.assertEqual(len(project.assets()), 1)
        creator._redo_button.invoke()
        self.assertEqual(len(project.assets()), 2)

        # A stale edit stays visible in the health and review windows.
        key = project.edits()[0].key
        project._edits[key] = replace(
            project.edits()[0],
            status="stale",
            detail="Synthetic stale edit for the GUI smoke test.",
        )
        creator._refresh_project_state()
        creator.open_project_health()
        self.addCleanup(creator._health_window.close)
        self.assertTrue(creator._health_window.exists())
        self.assertTrue(creator._health_window._tree.get_children())
        creator.open_edit_review()
        self.addCleanup(creator._review_window.close)
        self.assertTrue(creator._review_window.exists())
        rows = creator._review_window._tree.get_children()
        self.assertTrue(rows)
        creator._review_window._tree.selection_set(rows[0])
        creator._review_window._on_select()
        self.assertTrue(
            creator._review_window._reapply_button.instate(["!disabled"])
        )

        # Unsaved changes are snapshotted locally and offered on reopen.
        path = self.base / "gui.moonproject"
        project.save(path)
        creator._tree.selection_set(creator._field_items[level.field_id])
        creator._on_tree_select()
        creator._editor_var.set("11")
        self.assertTrue(creator.apply_field_change())
        creator._write_recovery()
        self.assertTrue(project.recovery_path().is_file())
        creator._undo_button.invoke()
        self.assertFalse(project.dirty)
        self.assertFalse(project.recovery_path().exists())
        creator._redo_button.invoke()
        self.assertTrue(project.dirty)
        creator._write_recovery()
        self.assertTrue(project.recovery_path().is_file())
        saved_bytes = path.read_bytes()
        loaded = gui_module.WorkbenchProject.load(path, env={})
        with mock.patch.object(
            gui_module.messagebox, "askyesno", return_value=True
        ):
            recovered = creator._resolve_recovery(loaded)
        self.assertTrue(recovered.dirty)
        self.assertEqual(path.read_bytes(), saved_bytes)
        recovered.dismiss_recovery()

    def test_close_confirmation_covers_project_changes_without_edits(self):
        project = gui_module.WorkbenchProject.create(
            mod_id="gui-project",
            title="GUI Project",
            description="Synthetic GUI project.",
            env={},
        )
        creator = gui_module.ModCreatorWindow(
            self.root, project.session, project=project
        )
        self.addCleanup(creator.close, confirm=False)
        dt_path, _da_path, _dt_bundle, _da_bundle = write_assets(self.base)
        creator._asset_file_var.set(str(dt_path))
        creator._asset_target_var.set("Record/Content/Test/DT_Test.uasset")
        self.assertIsNotNone(creator.add_asset())
        self.assertEqual(project.session.modified_count, 0)
        self.assertTrue(project.dirty)
        with mock.patch.object(
            gui_module.messagebox, "askyesno", return_value=False
        ) as askyesno:
            creator.close()
        askyesno.assert_called_once()
        self.assertTrue(creator.exists())
        with mock.patch.object(
            gui_module.messagebox, "askyesno", return_value=True
        ):
            creator.close()
        self.assertFalse(creator.exists())
    def test_preloaded_project_keeps_an_available_recovery_snapshot(self):
        project = gui_module.WorkbenchProject.create(
            mod_id="gui-project",
            title="GUI Project",
            description="Synthetic GUI project.",
            env={},
        )
        dt_path, _da_path, _dt_bundle, _da_bundle = write_assets(self.base)
        project.add_asset_file(dt_path, target=DT_TARGET)
        level = next(
            field
            for field in project.session.fields()
            if field.display_path == "Alpha.Level"
        )
        project.set_field_text(level.field_id, "9")
        path = self.base / "preloaded.moonproject"
        project.save(path)
        project.set_field_text(level.field_id, "11")
        recovery = project.write_recovery()
        self.assertTrue(recovery.is_file())

        loaded = gui_module.WorkbenchProject.load(path, env={})
        self.assertTrue(loaded.recovery.available)
        creator = gui_module.ModCreatorWindow(
            self.root, loaded.session, project=loaded
        )
        self.addCleanup(creator.close, confirm=False)
        creator._refresh_project_state()
        self.assertTrue(recovery.is_file())
        loaded.dismiss_recovery()

    def test_confirming_close_discards_the_owned_recovery_snapshot(self):
        project = gui_module.WorkbenchProject.create(
            mod_id="gui-project",
            title="GUI Project",
            description="Synthetic GUI project.",
            env={},
        )
        dt_path, _da_path, _dt_bundle, _da_bundle = write_assets(self.base)
        project.add_asset_file(dt_path, target=DT_TARGET)
        level = next(
            field
            for field in project.session.fields()
            if field.display_path == "Alpha.Level"
        )
        project.set_field_text(level.field_id, "9")
        project.save(self.base / "closing.moonproject")
        project.set_field_text(level.field_id, "11")
        recovery = project.write_recovery()
        self.assertTrue(recovery.is_file())
        creator = gui_module.ModCreatorWindow(
            self.root, project.session, project=project
        )
        self.addCleanup(creator.close, confirm=False)
        with mock.patch.object(
            gui_module.messagebox, "askyesno", return_value=True
        ) as askyesno:
            creator.close()
        askyesno.assert_called_once()
        self.assertFalse(recovery.exists())

    def test_replacing_a_loaded_asset_asks_before_accepting_changes(self):
        from dataclasses import replace

        project = gui_module.WorkbenchProject.create(
            mod_id="gui-project",
            title="GUI Project",
            description="Synthetic GUI project.",
            env={},
        )
        creator = gui_module.ModCreatorWindow(
            self.root, project.session, project=project
        )
        self.addCleanup(creator.close, confirm=False)
        dt_path, _da_path, _dt_bundle, _da_bundle = write_assets(self.base)
        creator._asset_file_var.set(str(dt_path))
        creator._asset_target_var.set(DT_TARGET)
        self.assertIsNotNone(creator.add_asset())
        asset = project.assets()[0]
        tampered = replace(
            asset, files={name: "0" * 64 for name in asset.files}
        )
        project._assets[asset.target] = tampered
        project._asset_status[asset.target] = ("changed", "synthetic")
        project._rebind_all()

        creator._asset_file_var.set(str(dt_path))
        creator._asset_target_var.set(asset.target)
        with mock.patch.object(
            gui_module.messagebox, "askyesno", return_value=False
        ) as askyesno:
            self.assertIsNone(creator.add_asset())
        askyesno.assert_called_once()
        message = askyesno.call_args.args[1]
        self.assertIn("saved:", message)
        self.assertIn("current:", message)
        self.assertNotIn("\\n", message)
        self.assertIn("0" * 64, message)
        self.assertIn(
            hashlib.sha256(
                _dt_bundle.files["DT_Test.uasset"]
            ).hexdigest(),
            message,
        )
        self.assertEqual(
            dict(project.assets()[0].files), dict(tampered.files)
        )
        creator._asset_file_var.set(str(dt_path))
        creator._asset_target_var.set(asset.target)
        with mock.patch.object(
            gui_module.messagebox, "askyesno", return_value=True
        ):
            self.assertIsNotNone(creator.add_asset())
        self.assertNotEqual(
            dict(project.assets()[0].files), dict(tampered.files)
        )
    def test_switching_projects_discards_old_owned_recovery(self):
        project = gui_module.WorkbenchProject.create(
            mod_id="gui-project",
            title="GUI Project",
            description="Synthetic GUI project.",
            env={},
        )
        dt_path, _da_path, _dt_bundle, _da_bundle = write_assets(self.base)
        project.add_asset_file(dt_path, target=DT_TARGET)
        level = next(
            field
            for field in project.session.fields()
            if field.display_path == "Alpha.Level"
        )
        project.set_field_text(level.field_id, "9")
        project.save(self.base / "switching.moonproject")
        project.set_field_text(level.field_id, "11")
        recovery = project.write_recovery()
        creator = gui_module.ModCreatorWindow(
            self.root, project.session, project=project
        )
        self.addCleanup(creator.close, confirm=False)
        with mock.patch.object(
            gui_module.messagebox, "askyesno", return_value=True
        ):
            creator.new_project()
        self.assertFalse(recovery.exists())

    def test_cache_replacement_prompt_shows_hashes(self):
        from dataclasses import replace

        project = gui_module.WorkbenchProject.create(
            mod_id="gui-project",
            title="GUI Project",
            description="Synthetic GUI project.",
            env={},
        )
        creator = gui_module.ModCreatorWindow(
            self.root, project.session, project=project
        )
        self.addCleanup(creator.close, confirm=False)
        dt_path, _da_path, dt_bundle, _da_bundle = write_assets(self.base)
        creator._asset_file_var.set(str(dt_path))
        creator._asset_target_var.set(DT_TARGET)
        self.assertIsNotNone(creator.add_asset())
        asset = project.assets()[0]
        tampered = replace(
            asset, files={name: "0" * 64 for name in asset.files}
        )
        project._assets[asset.target] = tampered
        project._asset_status[asset.target] = ("changed", "synthetic")
        project._rebind_all()
        cache = AssetCache(self.base / "prompt-cache")
        cache.write_asset(DT_TARGET, dt_bundle)

        with mock.patch.object(
            gui_module.messagebox, "askyesno", return_value=False
        ) as askyesno:
            self.assertIsNone(
                creator._load_project_asset_bundle(
                    DT_TARGET, dt_bundle, cache.root, DT_TARGET
                )
            )
        askyesno.assert_called_once()
        message = askyesno.call_args.args[1]
        self.assertIn(
            hashlib.sha256(dt_bundle.files["DT_Test.uasset"]).hexdigest(),
            message,
        )
        self.assertIn("0" * 64, message)
        self.assertNotIn("\\n", message)
    def test_reopening_and_recovering_the_same_project_keeps_recovery(self):
        project = gui_module.WorkbenchProject.create(
            mod_id="gui-project",
            title="GUI Project",
            description="Synthetic GUI project.",
            env={},
        )
        dt_path, _da_path, _dt_bundle, _da_bundle = write_assets(self.base)
        project.add_asset_file(dt_path, target=DT_TARGET)
        level = next(
            field
            for field in project.session.fields()
            if field.display_path == "Alpha.Level"
        )
        project.set_field_text(level.field_id, "9")
        path = self.base / "same.moonproject"
        project.save(path)
        project.set_field_text(level.field_id, "11")
        recovery = project.write_recovery()
        creator = gui_module.ModCreatorWindow(
            self.root, project.session, project=project
        )
        self.addCleanup(creator.close, confirm=False)
        with mock.patch.object(
            gui_module.messagebox, "askyesno", return_value=True
        ):
            self.assertTrue(creator._open_project_path(path))
        self.assertTrue(recovery.is_file())
        self.assertTrue(creator._project.dirty)
        creator._project.dismiss_recovery()
    def test_recovery_path_comparison_resolves_aliases(self):
        left = self.base / "project.moonproject.recovery"
        right = self.base / "alias.moonproject.recovery"
        resolved = self.base / "resolved.moonproject.recovery"
        with mock.patch.object(
            gui_module.os.path,
            "realpath",
            side_effect=lambda _value: str(resolved),
        ):
            self.assertTrue(gui_module._same_path(left, right))
        self.assertFalse(gui_module._same_path(left, right))
    def test_in_app_update_consults_creator_edits(self):
        check = SimpleNamespace(
            update_available=True,
            latest_version="9.9.9",
            release_url="https://example.invalid",
        )
        creator = SimpleNamespace(
            confirm_discard=mock.Mock(return_value=False)
        )
        self.window._creator_window = creator
        self.addCleanup(setattr, self.window, "_creator_window", None)
        with mock.patch.object(
            gui_module.updater_module,
            "self_update_install_dir",
            return_value=self.base / "app",
        ), mock.patch.object(
            gui_module.updater_module, "stage_update"
        ) as stage_update, mock.patch.object(
            gui_module.updater_module, "launch_update_helper"
        ) as launch_helper:
            self.assertFalse(self.window._install_app_update(check))
        creator.confirm_discard.assert_called_once()
        stage_update.assert_not_called()
        launch_helper.assert_not_called()
        self.assertIn("Update cancelled", self.window._status_var.get())

        creator.confirm_discard.reset_mock()
        creator.confirm_discard.return_value = True
        with mock.patch.object(
            gui_module.updater_module,
            "self_update_install_dir",
            return_value=self.base / "app",
        ), mock.patch.object(
            gui_module.updater_module,
            "stage_update",
            return_value=self.base / "staged",
        ), mock.patch.object(
            gui_module.updater_module, "launch_update_helper"
        ) as launch_helper, mock.patch.object(
            self.window._root, "destroy"
        ):
            self.assertTrue(self.window._install_app_update(check))
        creator.confirm_discard.assert_called_once()
        launch_helper.assert_called_once()


class ModCreatorTreeLabelTests(unittest.TestCase):
    def test_root_array_index_is_visible_for_dataasset_fields(self):
        self.assertEqual(
            gui_module._field_tree_label(
                "dataasset",
                SimpleNamespace(
                    path="Root.Child",
                    display_path="Root.Child",
                    array_index=2,
                ),
            ),
            "Root.Child (array_index 2)",
        )
        # An index already present in the display path is not duplicated.
        self.assertEqual(
            gui_module._field_tree_label(
                "dataasset",
                SimpleNamespace(
                    path="Root.Child",
                    display_path="Root.Child (array_index 2)",
                    array_index=2,
                ),
            ),
            "Root.Child (array_index 2)",
        )
        self.assertEqual(
            gui_module._field_tree_label(
                "datatable",
                SimpleNamespace(
                    path="Level",
                    display_path="Alpha.Level",
                    array_index=1,
                ),
            ),
            "Level (array_index 1)",
        )


def _walk(widget, found, class_name):
    for child in widget.winfo_children():
        if child.winfo_class() == class_name:
            found.append(child)
        _walk(child, found, class_name)


if __name__ == "__main__":
    unittest.main()
