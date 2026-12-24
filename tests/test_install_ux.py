from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from moonanchor import (
    Installer,
    InstallPayload,
    InstallPayloadFile,
    ProcessCheckError,
    default_state_dir,
    ensure_game_not_running,
    find_running_game_processes,
)
from moonanchor import processes as processes_module
from moonanchor import cli as cli_module
from moonanchor.adapters.record import (
    PakInfo,
    ProfileError,
    RECORD_PAK_MOUNT_POINT,
    RECORD_PAK_VERSION,
    RepakCli,
    RepakError,
    discover_record_game_root,
    find_record_game_roots,
    find_repak_executable,
)
from moonanchor.adapters.record import repak as repak_module


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def make_record_root(root):
    files = {
        "Record/Binaries/Win64/Record-Win64-Shipping.exe": b"exe",
        "Record/Content/Paks/Record-WindowsNoEditor.pak": b"base pak",
        "Record/Content/Script.uep": b"uep",
    }
    for relative, data in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


class DefaultStateDirTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)

    def test_env_override_and_platform_defaults(self):
        self.assertEqual(
            default_state_dir(
                self.base / "game", {"MOONANCHOR_STATE_DIR": "custom/state"}
            ),
            Path("custom/state"),
        )
        windows = default_state_dir(
            self.base / "game",
            {
                "MOONANCHOR_STATE_DIR": "",
                "LOCALAPPDATA": str(self.base / "local"),
            },
            platform="win32",
            home=self.base / "home",
        )
        self.assertEqual(
            windows.parent.parent,
            self.base / "local" / "MOON ANCHOR",
        )
        self.assertEqual(windows.parent.name, "roots")
        self.assertRegex(windows.name, r"^[0-9a-f]{16}$")
        fallback = default_state_dir(
            self.base / "game", {}, platform="win32", home=self.base / "home"
        )
        self.assertEqual(
            fallback.parent.parent,
            self.base / "home" / "AppData" / "Local" / "MOON ANCHOR",
        )
        darwin = default_state_dir(
            self.base / "game", {}, platform="darwin", home=self.base / "home"
        )
        self.assertEqual(
            darwin.parent.parent,
            self.base
            / "home"
            / "Library"
            / "Application Support"
            / "MOON ANCHOR",
        )
        xdg = default_state_dir(
            self.base / "game",
            {"XDG_STATE_HOME": str(self.base / "xdg")},
            platform="linux",
            home=self.base / "home",
        )
        self.assertEqual(
            xdg.parent.parent, self.base / "xdg" / "moonanchor"
        )
        default = default_state_dir(
            self.base / "game", {}, platform="linux", home=self.base / "home"
        )
        self.assertEqual(
            default.parent.parent,
            self.base / "home" / ".local" / "state" / "moonanchor",
        )

    def test_state_dir_is_scoped_to_normalized_game_root(self):
        first = default_state_dir(
            self.base / "games" / "first",
            {},
            platform="linux",
            home=self.base / "home",
        )
        second = default_state_dir(
            self.base / "games" / "second",
            {},
            platform="linux",
            home=self.base / "home",
        )
        self.assertNotEqual(first, second)
        self.assertEqual(
            first,
            default_state_dir(
                self.base / "games" / "." / "first",
                {},
                platform="linux",
                home=self.base / "home",
            ),
        )

    def test_relative_xdg_state_home_is_ignored(self):
        for value in ("relative", "   "):
            with self.subTest(value=value):
                state = default_state_dir(
                    self.base / "game",
                    {"XDG_STATE_HOME": value},
                    platform="linux",
                    home=self.base / "home",
                )
                self.assertEqual(
                    state.parent.parent,
                    self.base / "home" / ".local" / "state" / "moonanchor",
                )

    def test_invalid_state_override_is_rejected(self):
        for value in ("   ", "bad\x00path", 123):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    default_state_dir(
                        self.base / "game",
                        {"MOONANCHOR_STATE_DIR": value},
                    )
        for value in ("", "bad\x00path", 123):
            with self.subTest(game_root=value):
                with self.assertRaises(ValueError):
                    default_state_dir(value, {})


class InstallerListTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        self.root.mkdir()
        self.state = self.base / "state"

    def make_payload(self, mod_id, path="Record/Content/Test/a.txt"):
        data = f"new:{mod_id}".encode("utf-8")
        return InstallPayload(
            mod_id=mod_id,
            files=(
                InstallPayloadFile(
                    path=path,
                    data=data,
                    sha256=sha256(data),
                    size=len(data),
                ),
            ),
        )

    def test_list_installs_is_read_only_and_sorted(self):
        installer = Installer(self.root, self.state)
        self.assertEqual(installer.list_installs(), ())
        self.assertFalse(self.state.exists())

        installer.apply_install(self.make_payload("beta-mod"))
        installer.apply_install(
            self.make_payload("alpha-mod", "Record/Content/Test/b.txt")
        )
        installer.apply_install(
            self.make_payload("mod-extra", "Record/Content/Test/c.txt")
        )
        installer.apply_install(
            self.make_payload("mod", "Record/Content/Test/d.txt")
        )
        records = installer.list_installs()
        self.assertEqual(
            [item.mod_id for item in records],
            ["alpha-mod", "beta-mod", "mod", "mod-extra"],
        )
        self.assertEqual(records[0].files[0].path, "Record/Content/Test/b.txt")

        installer.apply_uninstall("alpha-mod")
        self.assertEqual(
            [item.mod_id for item in installer.list_installs()],
            ["beta-mod", "mod", "mod-extra"],
        )


class RecordGameDiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)

    def make_game(self, path, *, complete=True):
        path.mkdir(parents=True, exist_ok=True)
        make_record_root(path)
        if not complete:
            (path / "Record/Content/Script.uep").unlink()
        return path

    def test_environment_override_and_validation(self):
        game = self.make_game(self.base / "env game")
        self.assertEqual(
            find_record_game_roots(env={"MOONANCHOR_RECORD_DIR": str(game)}),
            (game.resolve(),),
        )
        with self.assertRaises(ProfileError) as ctx:
            find_record_game_roots(
                env={"MOONANCHOR_RECORD_DIR": str(self.base / "missing")}
            )
        self.assertIn("not an existing directory", str(ctx.exception))
        incomplete = self.base / "incomplete"
        incomplete.mkdir()
        with self.assertRaises(ProfileError) as ctx:
            find_record_game_roots(
                env={"MOONANCHOR_RECORD_DIR": str(incomplete)}
            )
        self.assertIn("does not contain the Record game layout", str(ctx.exception))
        for value in ("   ", "bad\x00path"):
            with self.subTest(value=value):
                with self.assertRaises(ProfileError):
                    find_record_game_roots(
                        env={"MOONANCHOR_RECORD_DIR": value}
                    )

    def test_script_archive_is_optional_for_discovery(self):
        game = self.make_game(self.base / "no script", complete=False)
        self.assertEqual(
            find_record_game_roots(env={"MOONANCHOR_RECORD_DIR": str(game)}),
            (game.resolve(),),
        )
        self.assertEqual(
            discover_record_game_root(
                env={"MOONANCHOR_RECORD_DIR": str(game)}
            ),
            game.resolve(),
        )

    def test_discovery_still_requires_executable_and_pak(self):
        for label, relative in (
            ("executable", "Record/Binaries/Win64/Record-Win64-Shipping.exe"),
            ("pak", "Record/Content/Paks/Record-WindowsNoEditor.pak"),
        ):
            with self.subTest(label=label):
                game = self.make_game(self.base / f"missing-{label}")
                (game / relative).unlink()
                with self.assertRaises(ProfileError) as ctx:
                    find_record_game_roots(
                        env={"MOONANCHOR_RECORD_DIR": str(game)}
                    )
                self.assertIn(
                    "does not contain the Record game layout",
                    str(ctx.exception),
                )

    def test_steam_libraries_find_unique_and_multiple_roots(self):
        steam = self.base / "steam"
        game_one = self.make_game(steam / "steamapps" / "common" / "Game One")
        other = self.make_game(self.base / "other library" / "steamapps" / "common" / "Game Two")
        incomplete = self.base / "other library" / "steamapps" / "common" / "Not a game"
        incomplete.mkdir(parents=True)
        vdf = steam / "steamapps" / "libraryfolders.vdf"
        vdf.parent.mkdir(parents=True, exist_ok=True)
        escaped_other = str(self.base / "other library").replace("\\", "\\\\")
        vdf.write_text(
            '"libraryfolders"\n{\n'
            f'\t"1"\n\t{{\n\t\t"path"\t\t"{escaped_other}"\n\t}}\n'
            '}\n',
            encoding="utf-8",
        )
        roots = find_record_game_roots(steam_roots=(steam,))
        self.assertEqual(
            sorted(item.name for item in roots), ["Game One", "Game Two"]
        )
        with self.assertRaises(ProfileError) as ctx:
            discover_record_game_root(steam_roots=(steam,))
        self.assertIn("multiple Record installations", str(ctx.exception))
        self.assertIn("--game-root", str(ctx.exception))

        game_two = other
        # Removing one candidate makes the discovered root unique.
        shutil.rmtree(game_two)
        self.assertEqual(
            discover_record_game_root(steam_roots=(steam,)),
            game_one.resolve(),
        )
        vdf.write_text("", encoding="utf-8")
        self.assertEqual(
            find_record_game_roots(steam_roots=(steam,)),
            (game_one.resolve(),),
        )
        shutil.rmtree(game_one)
        with self.assertRaises(ProfileError) as ctx:
            discover_record_game_root(steam_roots=(steam,))
        self.assertIn("could not find a Record installation", str(ctx.exception))
        self.assertIn("MOONANCHOR_RECORD_DIR", str(ctx.exception))

    def test_default_linux_steam_root_uses_home(self):
        home = self.base / "home"
        game = self.make_game(
            home / ".local" / "share" / "Steam" / "steamapps" / "common" / "Record"
        )
        self.assertEqual(
            discover_record_game_root(
                env={},
                platform="linux",
                home=home,
            ),
            game.resolve(),
        )

    def test_oversized_libraryfolders_is_ignored(self):
        steam = self.base / "steam"
        steam.mkdir()
        vdf = steam / "steamapps" / "libraryfolders.vdf"
        vdf.parent.mkdir()
        library = self.base / "library"
        self.make_game(library / "steamapps" / "common" / "Record")
        escaped = str(library).replace("\\", "\\\\")
        vdf.write_text(
            f'"path" "{escaped}"\n' + ("x" * (1024 * 1024 + 10)),
            encoding="utf-8",
        )
        self.assertEqual(find_record_game_roots(steam_roots=(steam,)), ())


class RepakDiscoveryTests(unittest.TestCase):
    def test_explicit_environment_path_precedence(self):
        self.assertEqual(find_repak_executable("explicit.exe"), "explicit.exe")
        self.assertEqual(
            find_repak_executable(
                None, env={"MOONANCHOR_REPAK": "env.exe", "PATH": ""}
            ),
            "env.exe",
        )
        with mock.patch.object(
            repak_module.shutil, "which", return_value="/path/repak"
        ) as which:
            self.assertEqual(
                find_repak_executable(None, env={"PATH": "/bin"}),
                "/path/repak",
            )
        which.assert_called_once_with("repak", path="/bin")

    def test_invalid_and_missing_repak_paths_are_actionable(self):
        for value in ("", "   ", "bad\x00path", 123):
            with self.subTest(value=value):
                with self.assertRaises(RepakError) as ctx:
                    find_repak_executable(value)
                self.assertIn("repak executable is required", str(ctx.exception))
        with mock.patch.object(repak_module.shutil, "which", return_value=None):
            with self.assertRaises(RepakError) as ctx:
                find_repak_executable(None, env={"PATH": "/bin"})
        message = str(ctx.exception)
        self.assertIn("repak executable is required", message)
        self.assertIn("--repak", message)
        self.assertIn("MOONANCHOR_REPAK", message)
        self.assertIn("PATH", message)

    def test_bundled_repak_is_used_when_frozen_after_explicit_env(self):
        name = "repak.exe" if os.name == "nt" else "repak"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            executable = root / "moonanchor.exe"
            executable.write_bytes(b"exe")
            repak = root / name
            repak.write_bytes(b"repak")
            with (
                mock.patch.object(repak_module.sys, "frozen", True, create=True),
                mock.patch.object(
                    repak_module.sys, "executable", str(executable)
                ),
            ):
                self.assertEqual(
                    find_repak_executable(None, env={"PATH": ""}),
                    str(repak),
                )
                self.assertEqual(
                    find_repak_executable("explicit.exe", env={"PATH": ""}),
                    "explicit.exe",
                )
                self.assertEqual(
                    find_repak_executable(
                        None,
                        env={"MOONANCHOR_REPAK": "env.exe", "PATH": ""},
                    ),
                    "env.exe",
                )
        with mock.patch.object(
            repak_module.sys, "frozen", False, create=True
        ):
            with mock.patch.object(
                repak_module.shutil, "which", return_value=None
            ):
                with self.assertRaises(RepakError):
                    find_repak_executable(None, env={"PATH": ""})


class ProcessCheckTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        self.root.mkdir()
        self.other = self.base / "game-other"
        self.other.mkdir()

    def test_matches_only_processes_under_game_root(self):
        entries = (
            (321, self.root / "Record" / "Game.exe"),
            (100, self.root / "nested" / "Helper.exe"),
            (200, self.other / "Game.exe"),
            (0, self.root / "zero.exe"),
            (True, self.root / "bool.exe"),
            (400, ""),
            (500, "bad\x00path"),
            ("not-a-tuple",),
            (600, Path(self.root / "PathLike.exe")),
            (700, ("/outside/wine64", self.root / "candidate.exe")),
        )
        matches = find_running_game_processes(self.root, processes=lambda: entries)
        self.assertEqual(
            [(item.pid, Path(item.executable).name) for item in matches],
            [
                (100, "Helper.exe"),
                (321, "Game.exe"),
                (600, "PathLike.exe"),
                (700, "candidate.exe"),
            ],
        )

    def test_process_candidate_parsers(self):
        paths = processes_module._extract_cmdline_paths(
            b"/outside/wine64\x00Z:\\games\\Record\\Game.exe\x00"
            b"--config=/etc/config.toml\x00VALUE=1\x00"
        )
        self.assertEqual(
            paths,
            (
                "/outside/wine64",
                "/games/Record/Game.exe",
                "/etc/config.toml",
            ),
        )
        self.assertEqual(
            processes_module._wine_path_to_host(r"Z:\games\a.exe"),
            "/games/a.exe",
        )
        self.assertIsNone(processes_module._wine_path_to_host("C:\\games"))
        self.assertTrue(
            processes_module._is_wine_or_proton_process(
                "/usr/bin/wine64-preloader", None
            )
        )
        self.assertTrue(
            processes_module._is_wine_or_proton_process(
                "/opt/Proton - Experimental/files/bin/wine", None
            )
        )
        self.assertFalse(
            processes_module._is_wine_or_proton_process(
                "/usr/bin/python3",
                b"python3\x00--root\x00/home/wine/game\x00",
            )
        )
        maps = processes_module._extract_maps_paths(
            b"7f00-7f01 r-xp 00000000 08:01 123 /games/root/Game.exe\n"
            b"7f02-7f03 rw-p 00000000 00:00 0 [heap]\n"
            b"7f04-7f05 r-xp 00000000 08:01 124 /games/root/Old.exe (deleted)\n"
        )
        self.assertEqual(
            maps, (("/games/root/Game.exe", "/games/root/Old.exe"), False)
        )

    def test_provider_errors_and_unsupported_platform_fail_closed(self):
        def broken():
            raise OSError("process enumeration failed")

        with self.assertRaises(ProcessCheckError) as ctx:
            find_running_game_processes(self.root, processes=broken)
        self.assertIn("cannot check running processes", str(ctx.exception))

        with mock.patch.object(
            processes_module.sys, "platform", "plan9"
        ):
            with self.assertRaises(ProcessCheckError) as ctx:
                list(processes_module.iter_running_processes())
        self.assertIn("running-game check is unavailable", str(ctx.exception))

    def test_scan_is_complete_for_normal_enumeration(self):
        scan = processes_module.scan_running_game_processes(
            self.root,
            processes=lambda: (
                (1, self.root / "a.exe"),
                (2, self.other / "b.exe"),
            ),
        )
        self.assertTrue(scan.complete)
        self.assertIsNone(scan.reason)
        self.assertEqual([item.pid for item in scan.matches], [1])

    def test_scan_reports_incomplete_enumeration_with_partial_matches(self):
        def partial():
            yield 11, self.root / "found.exe"
            raise processes_module.ProcessScanIncomplete(
                "1 process image(s) could not be inspected"
            )

        scan = processes_module.scan_running_game_processes(
            self.root, processes=partial
        )
        self.assertFalse(scan.complete)
        self.assertIn("could not be inspected", scan.reason)
        self.assertEqual(
            [(item.pid, Path(item.executable).name) for item in scan.matches],
            [(11, "found.exe")],
        )
        # find_running_game_processes keeps its best-effort contract.
        matches = find_running_game_processes(self.root, processes=partial)
        self.assertEqual([item.pid for item in matches], [11])

    def test_scan_reports_process_next_failure_as_incomplete(self):
        def truncated():
            yield 5, self.root / "seen.exe"
            raise processes_module.ProcessScanIncomplete(
                "the process list ended before every entry was read"
            )

        scan = processes_module.scan_running_game_processes(
            self.root, processes=truncated
        )
        self.assertFalse(scan.complete)
        self.assertIn("process list ended", scan.reason)
        self.assertEqual([item.pid for item in scan.matches], [5])

    def test_scan_propagates_initial_enumeration_failure(self):
        def broken():
            raise processes_module.ProcessCheckError("cannot enumerate")

        with self.assertRaises(ProcessCheckError):
            processes_module.scan_running_game_processes(
                self.root, processes=broken
            )

    def test_ensure_raises_with_pid_and_close_instruction(self):
        ensure_game_not_running(self.root, processes=lambda: ())
        matches = lambda: (
            (7, self.root / "a.exe"),
            (8, self.root / "b.exe"),
        )
        with self.assertRaises(ProcessCheckError) as ctx:
            ensure_game_not_running(self.root, processes=matches)
        message = str(ctx.exception)
        self.assertIn("game appears to be running", message)
        self.assertIn("pid 7", message)
        self.assertIn("a.exe", message)
        self.assertIn("and 1 more process(es)", message)
        self.assertIn("close the game", message)

    def test_ensure_blocks_incomplete_scan_without_matches(self):
        def partial():
            raise processes_module.ProcessScanIncomplete(
                "1 process image(s) could not be inspected"
            )

        with self.assertRaises(ProcessCheckError) as ctx:
            ensure_game_not_running(self.root, processes=partial)
        self.assertIn("cannot confirm", str(ctx.exception))
        self.assertIn("could not be inspected", str(ctx.exception))
        self.assertFalse(ctx.exception.complete)
        self.assertEqual(ctx.exception.matches, ())

    def test_ensure_blocks_incomplete_scan_with_matches(self):
        def partial():
            yield 11, self.root / "found.exe"
            raise processes_module.ProcessScanIncomplete(
                "1 process image(s) could not be inspected"
            )

        with self.assertRaises(ProcessCheckError) as ctx:
            ensure_game_not_running(self.root, processes=partial)
        self.assertIn("identified process(es): 11", str(ctx.exception))
        self.assertEqual(
            [item.pid for item in ctx.exception.matches], [11]
        )

    def test_ensure_permits_complete_scan_without_matches(self):
        ensure_game_not_running(self.root, processes=lambda: ())

    def test_ensure_blocks_unavailable_scan(self):
        def broken():
            raise processes_module.ProcessCheckError("cannot enumerate")

        with self.assertRaises(ProcessCheckError):
            ensure_game_not_running(self.root, processes=broken)

    @unittest.skipUnless(sys.platform.startswith("linux"), "procfs test requires Linux")
    def test_linux_inaccessible_executable_marks_scan_incomplete_with_partial_matches(self):
        proc = self.base / "proc"
        pid = proc / "201"
        pid.mkdir(parents=True)
        game_exe = self.root / "Record" / "Game.exe"
        game_exe.parent.mkdir(parents=True, exist_ok=True)
        game_exe.write_bytes(b"")
        os.symlink(game_exe, pid / "exe")
        real_readlink = os.readlink
        def deny(relink_path, *args, **kwargs):
            if str(relink_path).endswith("200/exe"):
                raise PermissionError("access denied")
            return real_readlink(relink_path, *args, **kwargs)
        blocked = proc / "200"
        blocked.mkdir(parents=True)
        with mock.patch.object(os, "readlink", deny):
            scan = processes_module.scan_running_game_processes(
                self.root,
                processes=lambda: processes_module._iter_proc_processes(proc),
            )
        self.assertFalse(scan.complete)
        self.assertEqual([item.pid for item in scan.matches], [201])

    def test_unavailable_enumeration_blocks_installation_guard(self):
        def unavailable():
            raise processes_module.ProcessCheckError("enumeration unavailable")
        with self.assertRaises(ProcessCheckError):
            ensure_game_not_running(self.root, processes=unavailable)

    def test_native_process_scan_observes_a_child_process(self):
        if (
            sys.platform != "win32"
            and not sys.platform.startswith("linux")
            and sys.platform != "darwin"
        ):
            self.skipTest("native process scan is Windows/Linux/macOS only")
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time; time.sleep(60)"]
        )
        try:
            # Scan from the filesystem root so path canonicalization differences
            # (for example a macOS framework/symlinked interpreter) cannot hide
            # the child process; the native scan itself still does the matching.
            root = Path(Path(sys.executable).resolve().anchor)
            deadline = time.monotonic() + 30
            pids: set[int] = set()
            while time.monotonic() < deadline:
                pids = {
                    item.pid
                    for item in find_running_game_processes(root)
                }
                if child.pid in pids:
                    break
                time.sleep(0.02)
            self.assertIn(
                child.pid,
                pids,
                f"child pid not observed under {root}; "
                f"exit={child.poll()} scanned={len(pids)}",
            )
            if sys.platform.startswith("linux") or sys.platform == "darwin":
                self.assertNotIn(os.getpid(), pids)
        finally:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)

    @unittest.skipUnless(
        sys.platform.startswith("linux"), "procfs test requires Linux"
    )
    def test_linux_proc_cmdline_and_maps_detection(self):
        proc = self.base / "proc"
        wine = self.base / "wine" / "wine64"
        wine.parent.mkdir(parents=True)
        wine.write_bytes(b"")

        cmdline_pid = proc / "101"
        cmdline_pid.mkdir(parents=True)
        os.symlink(wine, cmdline_pid / "exe")
        game_exe = self.root / "Record" / "Game.exe"
        game_exe.parent.mkdir(parents=True, exist_ok=True)
        game_exe.write_bytes(b"")
        wine_path = "Z:" + str(game_exe).replace("/", "\\")
        (cmdline_pid / "cmdline").write_bytes(
            f"wine64\x00{wine_path}\x00".encode("utf-8")
        )

        maps_pid = proc / "102"
        maps_pid.mkdir()
        os.symlink(wine, maps_pid / "exe")
        (maps_pid / "cmdline").write_bytes(b"wine64\x00")
        (maps_pid / "maps").write_text(
            f"7f00-7f01 r-xp 00000000 08:01 99 {game_exe}\n",
            encoding="utf-8",
        )

        outside_pid = proc / "103"
        outside_pid.mkdir()
        shell = self.base / "bin" / "sh"
        shell.parent.mkdir()
        shell.write_bytes(b"")
        os.symlink(shell, outside_pid / "exe")
        (outside_pid / "cmdline").write_bytes(
            f"sh\x00{game_exe}\x00".encode("utf-8")
        )

        self_pid = proc / str(os.getpid())
        self_pid.mkdir()
        os.symlink(wine, self_pid / "exe")
        (self_pid / "cmdline").write_bytes(
            f"wine64\x00{wine_path}\x00".encode("utf-8")
        )

        matches = find_running_game_processes(
            self.root,
            processes=lambda: processes_module._iter_proc_processes(proc),
        )
        self.assertEqual({item.pid for item in matches}, {101, 102})


class CliInstallUxTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "game"
        make_record_root(self.root)
        self.paks = self.root / "Record/Content/Paks"
        self.state = self.base / "state"
        self.pak_path = self.base / "dist" / "my-mod.pak"
        self.pak_path.parent.mkdir(parents=True)
        self.pak_bytes = b"cli patch pak bytes"
        self.pak_path.write_bytes(self.pak_bytes)
        self.listing = {
            "Record/Content/Test/DT_Test.uasset": sha256(b"uasset"),
        }
        self.info = PakInfo(RECORD_PAK_MOUNT_POINT, RECORD_PAK_VERSION, 1)

    def run_cli(self, args, *, env=None, ensure_effect=None):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.dict(os.environ, env or {}, clear=True),
            mock.patch.object(RepakCli, "pak_info", return_value=self.info),
            mock.patch.object(
                RepakCli, "hash_list", return_value=dict(self.listing)
            ),
            mock.patch.object(
                cli_module,
                "ensure_game_not_running",
                side_effect=ensure_effect,
            ) as ensure,
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = cli_module.main(args)
        return code, stdout.getvalue(), stderr.getvalue(), ensure

    def env(self):
        return {
            "MOONANCHOR_RECORD_DIR": str(self.root),
            "MOONANCHOR_STATE_DIR": str(self.state),
            "MOONANCHOR_REPAK": "fake-repak.exe",
        }

    def test_cli_auto_locations_lifecycle_list_and_status(self):
        env = self.env()
        code, stdout, stderr, ensure = self.run_cli(
            ["install-pak", str(self.pak_path)], env=env
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("State directory:", stdout)
        self.assertIn("Dry run", stdout)
        self.assertIn("Close the game", stdout)
        self.assertFalse(self.state.exists())
        self.assertFalse((self.paks / "my-mod_P.pak").exists())
        ensure.assert_not_called()

        code, stdout, stderr, ensure = self.run_cli(
            ["install-pak", str(self.pak_path), "--apply"], env=env
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Installed my-mod", stdout)
        ensure.assert_called_once_with(self.root.resolve())
        destination = self.paks / "my-mod_P.pak"
        self.assertEqual(destination.read_bytes(), self.pak_bytes)

        code, stdout, stderr, ensure = self.run_cli(["list"], env=env)
        self.assertEqual(code, 0, stderr)
        self.assertIn("Installed mods: 1", stdout)
        self.assertIn("my-mod: 1 file(s)", stdout)
        self.assertIn("backups: 0 file(s), 0 bytes", stdout)
        ensure.assert_not_called()

        code, stdout, stderr, ensure = self.run_cli(["status"], env=env)
        self.assertEqual(code, 0, stderr)
        self.assertIn("[ok] my-mod: 1 file(s), 0 backup(s)", stdout)

        code, stdout, stderr, ensure = self.run_cli(
            ["status", "my-mod"], env=env
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Verified install my-mod: 1 file(s)", stdout)
        self.assertIn("backups: 0 file(s), 0 bytes", stdout)

        destination.write_bytes(b"tampered")
        code, stdout, stderr, ensure = self.run_cli(["status"], env=env)
        self.assertEqual(code, 1)
        self.assertIn("[failed] my-mod:", stdout)
        self.assertIn("hash mismatch", stdout)

        destination.write_bytes(self.pak_bytes)
        code, stdout, stderr, ensure = self.run_cli(
            ["uninstall", "my-mod", "--apply"], env=env
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Uninstalled my-mod", stdout)
        self.assertEqual(ensure.call_count, 1)
        self.assertFalse(destination.exists())

        code, stdout, stderr, ensure = self.run_cli(["list"], env=env)
        self.assertEqual(code, 0, stderr)
        self.assertIn("Installed mods: 0", stdout)

    def test_cli_default_state_dir_is_used_when_state_option_omitted(self):
        with (
            mock.patch.dict(
                os.environ,
                {"MOONANCHOR_RECORD_DIR": str(self.root)},
                clear=True,
            ),
            mock.patch.object(
                cli_module, "default_state_dir", return_value=self.state
            ) as default,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            code = cli_module.main(
                ["list", "--game-root", str(self.root)]
            )
        self.assertEqual(code, 0)
        default.assert_called_once_with(self.root)

    def test_cli_default_state_is_scoped_per_game_root(self):
        root_b = self.base / "game-b"
        make_record_root(root_b)
        other_pak = self.base / "dist" / "other-mod.pak"
        other_pak.write_bytes(self.pak_bytes)
        env = {
            "MOONANCHOR_REPAK": "fake-repak.exe",
            "LOCALAPPDATA": str(self.base / "appdata"),
            "XDG_STATE_HOME": str(self.base / "xdg"),
            "HOME": str(self.base / "home"),
            "USERPROFILE": str(self.base / "home"),
        }
        code, stdout, stderr, _ = self.run_cli(
            [
                "install-pak",
                str(self.pak_path),
                "--game-root",
                str(self.root),
                "--apply",
            ],
            env=env,
        )
        self.assertEqual(code, 0, stderr)
        code, stdout, stderr, _ = self.run_cli(
            [
                "install-pak",
                str(other_pak),
                "--game-root",
                str(root_b),
                "--apply",
            ],
            env=env,
        )
        self.assertEqual(code, 0, stderr)
        code, stdout, stderr, _ = self.run_cli(
            ["list", "--game-root", str(self.root)], env=env
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Installed mods: 1", stdout)
        self.assertIn("my-mod:", stdout)
        self.assertNotIn("other-mod:", stdout)
        code, stdout, stderr, _ = self.run_cli(
            ["list", "--game-root", str(root_b)], env=env
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("Installed mods: 1", stdout)
        self.assertIn("other-mod:", stdout)
        self.assertNotIn("my-mod:", stdout)

    def test_cli_missing_game_root_error_and_missing_repak_error(self):
        # No Steam install and no env override: discovery reports a clear error.
        # Patch discovery directly so the test is independent of the host Steam.
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch(
                "moonanchor.adapters.record.discover_record_game_root",
                side_effect=ProfileError("could not find a Record installation"),
            ),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = cli_module.main(["list"])
        self.assertEqual(code, 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("could not find a Record installation", stderr.getvalue())

        env = {
            "MOONANCHOR_RECORD_DIR": str(self.root),
            "MOONANCHOR_STATE_DIR": str(self.state),
        }
        with mock.patch.object(repak_module.shutil, "which", return_value=None):
            code, stdout, stderr, _ = self.run_cli(
                ["install-pak", str(self.pak_path)], env=env
            )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("repak executable is required", stderr)
        self.assertIn("--repak", stderr)
        self.assertIn("MOONANCHOR_REPAK", stderr)

    def test_cli_running_game_blocks_apply_but_not_dry_run(self):
        env = self.env()
        error = ProcessCheckError(
            "game appears to be running (pid 7: game.exe); "
            "close the game before applying changes\x1b[31m"
        )
        code, stdout, stderr, ensure = self.run_cli(
            ["install-pak", str(self.pak_path), "--apply"],
            env=env,
            ensure_effect=error,
        )
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("game appears to be running", stderr)
        self.assertIn(r"\x1b", stderr)
        self.assertFalse((self.paks / "my-mod_P.pak").exists())
        ensure.assert_called_once()

        code, stdout, stderr, ensure = self.run_cli(
            ["install-pak", str(self.pak_path)], env=env, ensure_effect=error
        )
        self.assertEqual(code, 0, stderr)
        ensure.assert_not_called()

        code, stdout, stderr, _ = self.run_cli(
            ["install-pak", str(self.pak_path), "--apply"], env=env
        )
        self.assertEqual(code, 0, stderr)
        code, stdout, stderr, ensure = self.run_cli(
            ["uninstall", "my-mod", "--apply"], env=env, ensure_effect=error
        )
        self.assertEqual(code, 1)
        self.assertIn("game appears to be running", stderr)
        self.assertTrue((self.paks / "my-mod_P.pak").exists())
        ensure.assert_called_once()


if __name__ == "__main__":
    unittest.main()
