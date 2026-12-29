"""Unified command-line entry point for MOON ANCHOR."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

from . import __version__
from .build import build_mod, load_staged_build, preflight_mod, stage_build
from .importer import main as importer_main
from .install import Installer
from .paths import default_state_dir
from .preview import main as preview_main
from .processes import ensure_game_not_running
from .registry import PLUGIN_ENTRY_POINT_GROUP
from .terminal import terminal_text
from .validate_cli import main as validate_main


def build_parser():
    parser = argparse.ArgumentParser(
        prog="moonanchor",
        description="Inspect, validate, build, package, and install MOON ANCHOR mod packages",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    for name, help_text in (
        ("validate", "validate a manifest and its content files"),
        ("inspect", "print validated mod content as JSON"),
        ("preview", "render validated mod content for the terminal"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("manifest", type=Path)

    build = commands.add_parser(
        "build", help="build and stage a Record mod from its manifest"
    )
    build.add_argument("manifest", type=Path)
    build.add_argument("--stage", type=Path, required=True)
    build.add_argument(
        "--plugins",
        action="store_true",
        help=(
            "explicitly load installed moonanchor.plugins entry points "
            "before building (executes installed plugin code)"
        ),
    )
    _add_script_archive_argument(build)

    preflight = commands.add_parser(
        "preflight",
        help="validate and resolve a Record mod without staging build artifacts",
    )
    preflight.add_argument("manifest", type=Path)
    preflight.add_argument(
        "--plugins",
        action="store_true",
        help=(
            "explicitly load installed moonanchor.plugins entry points "
            "before preflighting (executes installed plugin code)"
        ),
    )
    _add_script_archive_argument(preflight)

    install = commands.add_parser(
        "install",
        help="dry-run or apply a staged build or .moonmod bundle to a game root",
    )
    install.add_argument("build", type=Path)
    install.add_argument("--repak", type=Path, default=None)
    install.add_argument("--sha256", default=None)
    install.add_argument("--apply", action="store_true")
    _add_location_arguments(install)

    uninstall = commands.add_parser(
        "uninstall", help="dry-run or restore an installed mod"
    )
    uninstall.add_argument("mod_id")
    uninstall.add_argument("--apply", action="store_true")
    _add_location_arguments(uninstall)

    update_mod = commands.add_parser(
        "update-mod",
        help=(
            "dry-run or apply an in-place update to an installed mod from "
            "a .moonmod bundle"
        ),
    )
    update_mod.add_argument("bundle", type=Path)
    update_mod.add_argument("--repak", type=Path, default=None)
    update_mod.add_argument("--sha256", default=None)
    update_mod.add_argument("--apply", action="store_true")
    _add_location_arguments(update_mod)

    self_update = commands.add_parser(
        "self-update",
        help="check for or install MOON ANCHOR application updates",
    )
    self_update.add_argument("--check", action="store_true")
    self_update.add_argument("--apply", action="store_true")

    install_pak = commands.add_parser(
        "install-pak",
        help="dry-run or apply a verified Record patch pak to a game root",
    )
    install_pak.add_argument("pak", type=Path)
    install_pak.add_argument("--mod-id", default=None)
    install_pak.add_argument("--repak", type=Path, default=None)
    install_pak.add_argument("--apply", action="store_true")
    _add_location_arguments(install_pak)

    verify = commands.add_parser(
        "verify-install", help="verify installed files and backup metadata"
    )
    verify.add_argument("mod_id")
    _add_location_arguments(verify)

    list_command = commands.add_parser(
        "list", help="list installed mods and backups"
    )
    _add_location_arguments(list_command)

    status = commands.add_parser(
        "status", help="verify installed mods and their backups"
    )
    status.add_argument("mod_id", nargs="?")
    _add_location_arguments(status)

    menu = commands.add_parser(
        "menu",
        help="open the guided terminal menu for installing and managing mods",
    )
    _add_location_arguments(menu)
    menu.add_argument("--repak", type=Path, default=None)

    gui = commands.add_parser(
        "gui",
        help="open the desktop mod manager window",
    )
    _add_location_arguments(gui)
    gui.add_argument("--repak", type=Path, default=None)

    creator = commands.add_parser(
        "creator",
        help="open the desktop Mod Creator window",
    )
    creator.add_argument("--repak", type=Path, default=None)
    creator.add_argument("--check-studio", action="store_true",
                         help="verify installed Studio preview resources without opening the editor")

    doctor = commands.add_parser(
        "doctor",
        help="check the Record installation, dependencies, cache, and runtime",
    )
    _add_location_arguments(doctor)
    doctor.add_argument("--repak", type=Path, default=None)

    project = commands.add_parser(
        "project",
        help="validate, inspect, or export a Workbench project",
    )
    project_commands = project.add_subparsers(
        dest="project_command", required=True
    )
    project_validate = project_commands.add_parser(
        "validate", help="validate a .moonproject file"
    )
    project_validate.add_argument("project", type=Path)
    project_assets = project_commands.add_parser(
        "assets", help="list assets referenced by a project"
    )
    project_assets.add_argument("project", type=Path)
    project_health = project_commands.add_parser(
        "health", help="summarize project issues and export blockers"
    )
    project_health.add_argument("project", type=Path)
    project_export = project_commands.add_parser(
        "export", help="build a project into a .moonmod bundle"
    )
    project_export.add_argument("project", type=Path)
    project_export.add_argument("--output", type=Path, required=True)
    project_export.add_argument("--repak", type=Path, default=None)
    project_export.add_argument("--overwrite", action="store_true")

    package = commands.add_parser(
        "package", help="package a staged build into a verified Record patch pak"
    )
    package.add_argument("build", type=Path)
    package.add_argument("--output", type=Path, required=True)
    package.add_argument("--repak", type=Path, default=None)

    bundle = commands.add_parser(
        "bundle",
        help="package a staged build and manifest into a .moonmod bundle",
    )
    bundle.add_argument("build", type=Path)
    bundle.add_argument("--manifest", type=Path, required=True)
    bundle.add_argument("--output", type=Path, required=True)
    bundle.add_argument("--repak", type=Path, default=None)

    catalog = commands.add_parser(
        "catalog",
        help="build, verify, inspect, or install from a static mod catalog",
    )
    catalog_commands = catalog.add_subparsers(
        dest="catalog_command", required=True
    )
    catalog_build = catalog_commands.add_parser(
        "build", help="build a deterministic catalog from local .moonmod bundles"
    )
    catalog_build.add_argument("bundles", type=Path, nargs="+")
    catalog_build.add_argument("--output", type=Path, required=True)
    catalog_build.add_argument("--metadata", type=Path, default=None)
    catalog_verify = catalog_commands.add_parser(
        "verify", help="verify catalog bundles and metadata"
    )
    catalog_verify.add_argument("catalog")
    catalog_verify.add_argument("--bundle-dir", type=Path, default=None)
    verify_remote = catalog_verify.add_mutually_exclusive_group()
    verify_remote.add_argument(
        "--skip-remote",
        action="store_true",
        help="verify local entries and report skipped remote entries",
    )
    verify_remote.add_argument(
        "--download",
        action="store_true",
        help="explicitly download and verify remote https entries",
    )
    catalog_list = catalog_commands.add_parser(
        "list", help="list entries in a static mod catalog"
    )
    catalog_list.add_argument("catalog")
    catalog_list.add_argument("--json", action="store_true")
    catalog_show = catalog_commands.add_parser(
        "show", help="show one catalog entry and its install or download steps"
    )
    catalog_show.add_argument("catalog")
    catalog_show.add_argument("mod_id")
    catalog_download = catalog_commands.add_parser(
        "download",
        help="download and verify one remote catalog bundle",
    )
    catalog_download.add_argument("catalog")
    catalog_download.add_argument("mod_id")
    catalog_download.add_argument("--output", type=Path, required=True)
    catalog_page = catalog_commands.add_parser(
        "page",
        help="write a static hosted catalog browser HTML page",
    )
    catalog_page.add_argument("catalog")
    catalog_page.add_argument("--output", type=Path, required=True)
    catalog_page.add_argument("--title", default=None)
    catalog_install = catalog_commands.add_parser(
        "install",
        help="dry-run or apply a verified local or downloaded catalog bundle",
    )
    catalog_install.add_argument("catalog")
    catalog_install.add_argument("mod_id")
    catalog_install.add_argument("--repak", type=Path, default=None)
    catalog_install.add_argument(
        "--download",
        action="store_true",
        help="explicitly download and verify a remote https bundle first",
    )
    catalog_install.add_argument("--apply", action="store_true")
    _add_location_arguments(catalog_install)

    plugins = commands.add_parser(
        "plugins", help="inspect installed MOON ANCHOR plugin entry points"
    )
    plugins_commands = plugins.add_subparsers(
        dest="plugins_command", required=True
    )
    plugins_list = plugins_commands.add_parser(
        "list",
        help="list installed plugin entry points without loading plugin code",
    )
    plugins_list.add_argument("--group", default=PLUGIN_ENTRY_POINT_GROUP)
    plugins_list.add_argument("--json", action="store_true")
    return parser


def _add_script_archive_argument(command) -> None:
    command.add_argument(
        "--script-archive",
        action="store_true",
        help=(
            "explicitly expose the loose Record/Content/Script.uep file as a "
            "read-only build target; install the staged build as a loose file "
            "(patch-pak packaging rejects this target)"
        ),
    )


def _add_location_arguments(command) -> None:
    command.add_argument("--game-root", type=Path, default=None)
    command.add_argument("--state-dir", type=Path, default=None)


def _resolve_game_root(args):
    if args.game_root is not None:
        return args.game_root
    from .adapters.record import discover_record_game_root

    return discover_record_game_root()


def _installer(args) -> Installer:
    root = _resolve_game_root(args)
    if args.state_dir is not None:
        state_dir = args.state_dir
    else:
        state_dir = default_state_dir(root)
    return Installer(root, state_dir)


def _resolve_repak(args) -> str:
    from .adapters.record import RepakError, find_repak_executable

    try:
        return find_repak_executable(args.repak)
    except RepakError as exc:
        raise ValueError(str(exc)) from exc


def _fail(exc: Exception) -> int:
    print(f"Invalid: {terminal_text(str(exc))}", file=sys.stderr)
    return 1


def _render_install_plan(plan) -> str:
    lines = [
        f"Install plan: {terminal_text(plan.mod_id)}",
        f"Game root: {terminal_text(str(plan.root))}",
    ]
    for item in plan.files:
        lines.append(
            f"  {item.action}: {terminal_text(item.path)} "
            f"sha256={item.new_sha256} size={item.size}"
        )
    return "\n".join(lines)


def _render_update_plan(plan) -> str:
    lines = [
        f"Update plan: {terminal_text(plan.mod_id)}",
        f"Game root: {terminal_text(str(plan.root))}",
    ]
    for item in plan.files:
        line = f"  {item.action}: {terminal_text(item.path)}"
        if item.current_sha256 is not None:
            line += f" current_sha256={item.current_sha256}"
        if item.new_sha256 is not None:
            line += f" new_sha256={item.new_sha256}"
        if item.size is not None:
            line += f" size={item.size}"
        lines.append(line)
    return "\n".join(lines)


def _render_uninstall_plan(plan) -> str:
    lines = [
        f"Uninstall plan: {terminal_text(plan.mod_id)}",
        f"Game root: {terminal_text(str(plan.root))}",
    ]
    for item in plan.files:
        lines.append(f"  {item.action}: {terminal_text(item.path)}")
    return "\n".join(lines)


def _build_registry(args):
    from .adapters.record import record_registry

    registry = record_registry()
    if getattr(args, "plugins", False):
        registry.load_plugin_entry_points()
    return registry


def _run_build(args) -> int:
    from .adapters.record import RecordProfile

    profile = RecordProfile.from_environment()
    if args.script_archive:
        source = profile.asset_source(include_script_archive=True)
    else:
        source = profile.asset_source()
    registry = _build_registry(args)
    result = build_mod(args.manifest, source, registry)
    stage_build(result, args.stage)
    print(result.report(), end="")
    return 0


def _run_preflight(args) -> int:
    from .adapters.record import RecordProfile

    profile = RecordProfile.from_environment()
    if args.script_archive:
        source = profile.asset_source(include_script_archive=True)
    else:
        source = profile.asset_source()
    registry = _build_registry(args)
    result = preflight_mod(args.manifest, source, registry)
    print(result.report(), end="")
    print(
        "Preflight only: no build artifacts were written "
        "(local asset cache may be updated)."
    )
    return 0


def _is_bundle_path(path: Path) -> bool:
    if path.suffix.casefold() == ".moonmod":
        return True
    try:
        return path.is_file()
    except OSError:
        return False


def _parse_bundle_sha256(value: str) -> str:
    expected = value.strip().lower()
    if len(expected) != 64 or any(
        char not in "0123456789abcdef" for char in expected
    ):
        raise ValueError("--sha256 must be a 64-character hex digest")
    return expected


def _install_bundle(
    args, bundle_path: Path, expected_sha256: str | None = None
) -> int:
    from .adapters.record import (
        RepakCli,
        load_mod_bundle,
        verify_mod_bundle,
    )

    bundle = load_mod_bundle(bundle_path)
    if expected_sha256 is not None and bundle.archive_sha256 != expected_sha256:
        raise ValueError(
            "bundle SHA-256 mismatch: "
            f"expected {expected_sha256}, got {bundle.archive_sha256}"
        )
    repak_path = _resolve_repak(args)
    payload = verify_mod_bundle(bundle, RepakCli(repak_path))
    installer = _installer(args)
    plan = installer.plan_install(payload)
    if not args.apply:
        print(_render_install_plan(plan))
        print(
            f"Bundle: {terminal_text(bundle.mod_id)} "
            f"sha256={bundle.archive_sha256} size={bundle.archive_size}"
        )
        print(f"State directory: {terminal_text(str(installer.state_root))}")
        print(
            "Dry run: no files were written. Close the game, then re-run "
            "with --apply to install."
        )
        return 0
    ensure_game_not_running(installer.root)
    record = installer.apply_install(payload)
    print(f"Installed {terminal_text(record.mod_id)}: {len(record.files)} file(s)")
    return 0


def _run_install_bundle(args) -> int:
    expected = (
        _parse_bundle_sha256(args.sha256)
        if args.sha256 is not None
        else None
    )
    return _install_bundle(args, args.build, expected)


def _run_install(args) -> int:
    if _is_bundle_path(args.build):
        return _run_install_bundle(args)
    if args.sha256 is not None:
        raise ValueError("--sha256 is only supported for .moonmod bundles")
    staged = load_staged_build(args.build)
    installer = _installer(args)
    plan = installer.plan_install(staged)
    if not args.apply:
        print(_render_install_plan(plan))
        print(f"State directory: {terminal_text(str(installer.state_root))}")
        print(
            "Dry run: no files were written. Close the game, then re-run "
            "with --apply to install."
        )
        return 0
    ensure_game_not_running(installer.root)
    record = installer.apply_install(staged)
    print(f"Installed {terminal_text(record.mod_id)}: {len(record.files)} file(s)")
    return 0


def _default_pak_mod_id(path: Path) -> str:
    stem = path.stem
    if stem.casefold().endswith("_p"):
        stem = stem[:-2]
    return stem


def _run_install_pak(args) -> int:
    from .adapters.record import (
        RepakCli,
        patch_pak_install_payload,
        verify_patch_pak,
    )

    repak_path = _resolve_repak(args)
    mod_id = args.mod_id if args.mod_id is not None else _default_pak_mod_id(args.pak)
    patch_pak = verify_patch_pak(args.pak, RepakCli(repak_path), mod_id=mod_id)
    payload = patch_pak_install_payload(patch_pak)
    installer = _installer(args)
    plan = installer.plan_install(payload)
    if not args.apply:
        print(_render_install_plan(plan))
        print(f"State directory: {terminal_text(str(installer.state_root))}")
        print(
            "Dry run: no files were written. Close the game, then re-run "
            "with --apply to install."
        )
        return 0
    ensure_game_not_running(installer.root)
    record = installer.apply_install(payload)
    print(f"Installed {terminal_text(record.mod_id)}: {len(record.files)} file(s)")
    return 0


def _run_uninstall(args) -> int:
    installer = _installer(args)
    plan = installer.plan_uninstall(args.mod_id)
    if not args.apply:
        print(_render_uninstall_plan(plan))
        print(f"State directory: {terminal_text(str(installer.state_root))}")
        print(
            "Dry run: no files were written. Close the game, then re-run "
            "with --apply to uninstall."
        )
        return 0
    ensure_game_not_running(installer.root)
    record = installer.apply_uninstall(args.mod_id)
    print(f"Uninstalled {terminal_text(record.mod_id)}: {len(record.files)} file(s)")
    return 0



def _run_update_mod(args) -> int:
    from .adapters.record import (
        RepakCli,
        load_mod_bundle,
        verify_mod_bundle,
    )

    expected = (
        _parse_bundle_sha256(args.sha256)
        if args.sha256 is not None
        else None
    )
    bundle = load_mod_bundle(args.bundle)
    if expected is not None and bundle.archive_sha256 != expected:
        raise ValueError(
            "bundle SHA-256 mismatch: "
            f"expected {expected}, got {bundle.archive_sha256}"
        )
    repak_path = _resolve_repak(args)
    payload = verify_mod_bundle(bundle, RepakCli(repak_path))
    installer = _installer(args)
    plan = installer.plan_update(bundle.mod_id, payload)
    if not args.apply:
        print(_render_update_plan(plan))
        print(
            f"Bundle: {terminal_text(bundle.mod_id)} "
            f"sha256={bundle.archive_sha256} size={bundle.archive_size}"
        )
        print(f"State directory: {terminal_text(str(installer.state_root))}")
        print(
            "Dry run: no files were written. Close the game, then re-run "
            "with --apply to update."
        )
        return 0
    ensure_game_not_running(installer.root)
    record = installer.apply_update(bundle.mod_id, payload)
    print(f"Updated {terminal_text(record.mod_id)}: {len(record.files)} file(s)")
    return 0


def _run_self_update(args) -> int:
    from . import updater

    if args.check and args.apply:
        print("error: choose either --check or --apply", file=sys.stderr)
        return 1
    try:
        check = updater.check_for_update()
    except updater.UpdateError as exc:
        print(f"error: {terminal_text(str(exc))}", file=sys.stderr)
        return 1
    if not check.update_available:
        print(
            f"MOON ANCHOR {terminal_text(check.current_version)} is up to date."
        )
        return 0
    print(
        f"Update available: {terminal_text(check.latest_version)} "
        f"(current {terminal_text(check.current_version)})"
    )
    print(
        f"Asset: {terminal_text(check.asset_name or '')} "
        f"({check.asset_size} bytes)"
    )
    print(f"Release: {terminal_text(check.release_url)}")
    if not args.apply:
        return 0
    try:
        target = updater.self_update_install_dir()
        staged = updater.stage_update(check, target.parent)
        updater.launch_update_helper(
            staged,
            target_dir=target,
            old_pid=os.getpid(),
            relaunch=False,
        )
    except updater.UpdateError as exc:
        print(f"error: {terminal_text(str(exc))}", file=sys.stderr)
        return 1
    print(
        "Update downloaded and verified. It will be installed after this "
        "process exits; restart MOON ANCHOR."
    )
    return 0

def _run_verify_install(args) -> int:
    installer = _installer(args)
    record = installer.verify_install(args.mod_id)
    print(f"Verified install {terminal_text(record.mod_id)}: {len(record.files)} file(s)")
    return 0


def _backup_counts(record) -> tuple[int, int]:
    backups = [item for item in record.files if item.existed_before]
    backup_size = sum(item.original_size or 0 for item in backups)
    return len(backups), backup_size


def _run_list(args) -> int:
    installer = _installer(args)
    records = installer.list_installs()
    print(f"Game root: {terminal_text(str(installer.root))}")
    print(f"State directory: {terminal_text(str(installer.state_root))}")
    print(f"Installed mods: {len(records)}")
    for record in records:
        size = sum(item.size for item in record.files)
        backups, backup_size = _backup_counts(record)
        print(
            f"  {terminal_text(record.mod_id)}: {len(record.files)} file(s), "
            f"{size} bytes; backups: {backups} file(s), {backup_size} bytes"
        )
    return 0


def _run_status(args) -> int:
    installer = _installer(args)
    if args.mod_id is not None:
        record = installer.verify_install(args.mod_id)
        backups, backup_size = _backup_counts(record)
        print(
            f"Verified install {terminal_text(record.mod_id)}: "
            f"{len(record.files)} file(s); backups: {backups} file(s), "
            f"{backup_size} bytes"
        )
        return 0
    records = installer.list_installs()
    print(f"Game root: {terminal_text(str(installer.root))}")
    print(f"State directory: {terminal_text(str(installer.state_root))}")
    if not records:
        print("Installed mods: 0")
        return 0
    failures = 0
    for record in records:
        try:
            installer.verify_install(record.mod_id)
        except (ValueError, OSError) as exc:
            failures += 1
            print(
                f"  [failed] {terminal_text(record.mod_id)}: "
                f"{terminal_text(str(exc))}"
            )
        else:
            backups, _ = _backup_counts(record)
            print(
                f"  [ok] {terminal_text(record.mod_id)}: "
                f"{len(record.files)} file(s), {backups} backup(s)"
            )
    return 1 if failures else 0


def _run_package(args) -> int:
    from .adapters.record import RepakCli, build_patch_pak

    staged = load_staged_build(args.build)
    repak_path = _resolve_repak(args)
    result = build_patch_pak(staged, args.output, RepakCli(repak_path))
    print(
        f"Packaged {terminal_text(result.mod_id)}: "
        f"{terminal_text(str(result.path))} sha256={result.sha256} "
        f"size={result.size} files={len(result.files)}"
    )
    return 0


def _run_bundle(args) -> int:
    from .adapters.record import RepakCli, build_mod_bundle

    staged = load_staged_build(args.build)
    repak_path = _resolve_repak(args)
    result = build_mod_bundle(
        staged, args.manifest, args.output, RepakCli(repak_path)
    )
    print(
        f"Bundled {terminal_text(result.mod_id)}: "
        f"{terminal_text(str(result.path))} sha256={result.archive_sha256} "
        f"size={result.archive_size} source_files={len(result.source_files)}"
    )
    return 0


def _catalog_download_filename(entry) -> str:
    return f"{entry.mod_id}.moonmod"


def _catalog_bundle_command(entry, bundle_name: str) -> str:
    return (
        f'python -B -m moonanchor install "{bundle_name}" '
        f"--sha256 {entry.bundle_sha256}"
    )


def _load_catalog_argument(location):
    from .adapters.record import load_mod_catalog, load_mod_catalog_url

    text = str(location)
    if "://" in text:
        if not text.startswith("https://"):
            raise ValueError("catalog must be a local path or https:// URL")
        return load_mod_catalog_url(text)
    return load_mod_catalog(Path(text))


def _run_catalog_build(args) -> int:
    from .adapters.record import build_mod_catalog, load_catalog_metadata

    metadata = (
        load_catalog_metadata(args.metadata)
        if args.metadata is not None
        else None
    )
    catalog = build_mod_catalog(args.bundles, args.output, metadata=metadata)
    print(f"Built catalog: {terminal_text(str(catalog.path))}")
    print(
        f"Catalog entries: {len(catalog.entries)} "
        f"profile={terminal_text(catalog.profile)} "
        f"format_version={catalog.format_version}"
    )
    return 0


def _run_catalog_verify(args) -> int:
    from .adapters.record import (
        resolve_catalog_bundle_url,
        verify_mod_catalog,
    )

    catalog = _load_catalog_argument(args.catalog)
    entries = verify_mod_catalog(
        catalog,
        args.bundle_dir,
        skip_remote=args.skip_remote,
        download=args.download,
    )
    skipped = len(catalog.entries) - len(entries) if args.skip_remote else 0
    if args.download:
        summary = (
            f"Verified catalog {terminal_text(catalog.location)}: "
            f"{len(entries)} bundle(s)"
        )
    else:
        summary = (
            f"Verified catalog {terminal_text(catalog.location)}: "
            f"{len(entries)} local bundle(s)"
        )
    if skipped:
        word = "entry" if skipped == 1 else "entries"
        summary += f", skipped {skipped} remote {word}"
    print(summary)
    for entry in entries:
        shown_url = resolve_catalog_bundle_url(catalog, entry) or entry.url
        print(
            f"  {terminal_text(entry.mod_id)}: "
            f"{terminal_text(shown_url)} sha256={entry.bundle_sha256}"
        )
    return 0


def _run_catalog_list(args) -> int:
    from .adapters.record import resolve_catalog_bundle_url

    catalog = _load_catalog_argument(args.catalog)
    if args.json:
        print(
            json.dumps(
                catalog.to_json_object(),
                indent=2,
                sort_keys=True,
                ensure_ascii=False,
            )
        )
        return 0
    remote_flags = [
        resolve_catalog_bundle_url(catalog, entry) is not None
        for entry in catalog.entries
    ]
    remote_count = sum(1 for flag in remote_flags if flag)
    local_count = len(catalog.entries) - remote_count
    print(f"Catalog: {terminal_text(catalog.location)}")
    print(f"Profile: {terminal_text(catalog.profile)}")
    print(
        f"Entries: {len(catalog.entries)} "
        f"(local: {local_count}, remote: {remote_count})"
    )
    for entry, is_remote in zip(catalog.entries, remote_flags):
        display = entry.display
        if display is None:
            name = "(no display name)"
            version = ""
        else:
            name = display.name
            version = (
                f" version={display.version}"
                if display.version is not None
                else ""
            )
        source = "remote" if is_remote else "local"
        print(
            f"  {terminal_text(entry.mod_id)}: {terminal_text(name)}"
            f"{terminal_text(version)} size={entry.bundle_size} "
            f"source={source}"
        )
    return 0


def _run_catalog_show(args) -> int:
    from .adapters.record import resolve_catalog_bundle_url

    catalog = _load_catalog_argument(args.catalog)
    entry = catalog.entry(args.mod_id)
    lines = [f"Mod: {terminal_text(entry.mod_id)}"]
    display = entry.display
    if display is None:
        lines.append("Display: (none)")
    else:
        lines.append(f"Name: {terminal_text(display.name)}")
        if display.description is not None:
            lines.append(
                f"Description: {terminal_text(display.description)}"
            )
        if display.author is not None:
            lines.append(f"Author: {terminal_text(display.author)}")
        if display.version is not None:
            lines.append(f"Version: {terminal_text(display.version)}")
        if display.homepage is not None:
            lines.append(f"Homepage: {terminal_text(display.homepage)}")
        if display.tags:
            lines.append(
                "Tags: " + ", ".join(
                    terminal_text(tag) for tag in display.tags
                )
            )
    lines.extend(
        [
            f"Profile: {terminal_text(entry.profile)}",
            f"Bundle format: {entry.bundle_format_version}",
            f"Manifest format: {terminal_text(entry.manifest_format_version)}",
            f"Bundle path: {terminal_text(entry.url)}",
            f"Bundle size: {entry.bundle_size} bytes",
            f"Bundle SHA-256: {entry.bundle_sha256}",
            f"Pak: size={entry.pak_size} bytes sha256={entry.pak_sha256} "
            f"version={terminal_text(entry.pak_version)} "
            f"mount_point={terminal_text(entry.mount_point)}",
            f"Source: files={entry.source_file_count} "
            f"manifest_size={entry.source_manifest_size} bytes "
            f"manifest_sha256={entry.source_manifest_sha256}",
        ]
    )
    remote_url = resolve_catalog_bundle_url(catalog, entry)
    if remote_url is not None:
        filename = _catalog_download_filename(entry)
        lines.extend(
            [
                "Bundle kind: remote (offline install requires downloading)",
                f"Download URL: {terminal_text(remote_url)}",
                f"Expected size: {entry.bundle_size} bytes",
                f"Expected SHA-256: {entry.bundle_sha256}",
                "Download and verify with:",
                f'  python -B -m moonanchor catalog download '
                f'"{catalog.location}" "{entry.mod_id}" '
                f'--output "{filename}"',
                "Or download and dry-run install with:",
                f'  python -B -m moonanchor catalog install '
                f'"{catalog.location}" "{entry.mod_id}" --download',
                "After downloading, verify and install with:",
                f"  {_catalog_bundle_command(entry, filename)}",
            ]
        )
    else:
        from .adapters.record import resolve_catalog_bundle_path

        path = resolve_catalog_bundle_path(catalog, entry)
        lines.extend(
            [
                "Bundle kind: local",
                f"Resolved bundle: {terminal_text(str(path))}",
                "Install with:",
                f"  {_catalog_bundle_command(entry, str(path))}",
            ]
        )
    print("\n".join(lines))
    return 0


def _run_catalog_page(args) -> int:
    from .adapters.record import write_catalog_page

    catalog = _load_catalog_argument(args.catalog)
    path = write_catalog_page(catalog, args.output, title=args.title)
    print(
        f"Wrote catalog page: {terminal_text(str(path))} "
        f"entries={len(catalog.entries)}"
    )
    return 0


def _run_catalog_download(args) -> int:
    from .adapters.record import download_catalog_bundle

    catalog = _load_catalog_argument(args.catalog)
    entry = catalog.entry(args.mod_id)
    path = download_catalog_bundle(catalog, args.mod_id, args.output)
    print(
        f"Downloaded {terminal_text(entry.mod_id)}: "
        f"{terminal_text(str(path))} sha256={entry.bundle_sha256} "
        f"size={entry.bundle_size}"
    )
    return 0


def _run_catalog_install(args) -> int:
    from .adapters.record import (
        download_catalog_bundle,
        resolve_catalog_bundle_path,
        resolve_catalog_bundle_url,
        verify_mod_catalog_entry,
    )

    catalog = _load_catalog_argument(args.catalog)
    entry = catalog.entry(args.mod_id)
    remote_url = resolve_catalog_bundle_url(catalog, entry)
    if remote_url is not None:
        if not args.download:
            filename = _catalog_download_filename(entry)
            raise ValueError(
                "catalog entry is remote; offline catalog install requires a "
                f"local bundle or explicit --download. Download {remote_url} "
                "and run: "
                + _catalog_bundle_command(entry, filename)
                + ", or re-run with --download."
            )
        with tempfile.TemporaryDirectory(
            prefix="moonanchor-catalog-"
        ) as temp:
            destination = Path(temp) / _catalog_download_filename(entry)
            download_catalog_bundle(catalog, entry.mod_id, destination)
            print(
                f"Downloaded {terminal_text(entry.mod_id)}: "
                f"{terminal_text(remote_url)} "
                f"sha256={entry.bundle_sha256} size={entry.bundle_size}"
            )
            return _install_bundle(args, destination, entry.bundle_sha256)
    if args.download:
        raise ValueError(
            "--download only applies to remote catalog entries; this entry "
            "is local"
        )
    verify_mod_catalog_entry(catalog, entry.mod_id)
    bundle_path = resolve_catalog_bundle_path(catalog, entry)
    return _install_bundle(args, bundle_path, entry.bundle_sha256)


def _run_catalog(args) -> int:
    if args.catalog_command == "build":
        return _run_catalog_build(args)
    if args.catalog_command == "verify":
        return _run_catalog_verify(args)
    if args.catalog_command == "list":
        return _run_catalog_list(args)
    if args.catalog_command == "show":
        return _run_catalog_show(args)
    if args.catalog_command == "page":
        return _run_catalog_page(args)
    if args.catalog_command == "download":
        return _run_catalog_download(args)
    if args.catalog_command == "install":
        return _run_catalog_install(args)
    raise AssertionError(
        f"unhandled catalog command: {args.catalog_command}"
    )


def _run_plugins_list(args) -> int:
    from .registry import discover_plugin_entry_points

    entries = discover_plugin_entry_points(args.group)
    if args.json:
        document = {
            "entry_points": [entry.to_dict() for entry in entries],
            "group": args.group,
        }
        print(
            json.dumps(
                document,
                indent=2,
                sort_keys=True,
                ensure_ascii=False,
            )
        )
        return 0
    print(f"Plugin group: {terminal_text(args.group)}")
    print(f"Installed entry points: {len(entries)}")
    for entry in entries:
        distribution = ""
        if entry.distribution_name is not None:
            distribution = f" ({terminal_text(entry.distribution_name)}"
            if entry.distribution_version is not None:
                distribution += (
                    f" {terminal_text(entry.distribution_version)}"
                )
            distribution += ")"
        print(
            f"  {terminal_text(entry.name)}: "
            f"{terminal_text(entry.value)}{distribution}"
        )
    return 0


def _run_plugins(args) -> int:
    if args.plugins_command == "list":
        return _run_plugins_list(args)
    raise AssertionError(
        f"unhandled plugins command: {args.plugins_command}"
    )


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _run_menu(args) -> int:
    from .launcher import run_launcher

    return run_launcher(
        game_root=args.game_root,
        state_dir=args.state_dir,
        repak_path=args.repak,
        pause_on_exit=_is_frozen(),
    )


def _run_gui(args) -> int:
    from .gui import GuiUnavailableError, run_gui

    try:
        return run_gui(
            game_root=args.game_root,
            state_dir=args.state_dir,
            repak_path=args.repak,
            hide_console_if_owned=_is_frozen(),
        )
    except GuiUnavailableError as exc:
        print(f"moonanchor {__version__}: {exc}.", file=sys.stderr)
        print(
            "Run 'moonanchor menu' for the terminal menu instead.",
            file=sys.stderr,
        )
        return 1


def _run_project(args) -> int:
    from .workbench import WorkbenchProject

    project = WorkbenchProject.load(
        args.project, repak_path=getattr(args, "repak", None)
    )
    if args.project_command == "assets":
        for asset in project.assets():
            state, detail = project.asset_status(asset.target)
            suffix = f" ({detail})" if detail else ""
            print(f"{asset.target}\t{asset.kind}\t{state}{suffix}")
        return 0
    if args.project_command == "export":
        result = project.export_bundle(
            args.output, overwrite=args.overwrite
        )
        print(f"Exported {result.mod_id} to {result.path}")
        print(f"Size: {result.size} bytes")
        print(f"SHA-256: {result.sha256}")
        return 0
    if args.project_command == "health":
        health = project.health()
        print(f"Project: {args.project}")
        print(f"Health: {health.summary()}")
        for label, entries in (
            ("asset", health.assets),
            ("edit", health.edits),
            ("conflict", health.conflicts),
            ("export", health.export),
        ):
            for issue in entries:
                print(
                    f"  {label} [{issue.severity}] {issue.message} "
                    f"(action: {issue.action})"
                )
        if not health.ok:
            print("Project has unresolved issues.")
            return 1
        print("Project is healthy.")
        return 0
    issues = project.issues()
    print(f"Project: {args.project}")
    print(f"Profile: {project.profile}")
    print(f"Mod: {project.metadata.mod_id}")
    print(f"Assets: {len(project.assets())}")
    print(f"Edits: {len(project.edits())}")
    missing = False
    for asset in project.assets():
        state, detail = project.asset_status(asset.target)
        print(f"  asset {asset.target}: {state}")
        if detail:
            print(f"    {detail}")
        if state == "missing":
            missing = True
    for issue in issues:
        print(f"  issue: {issue}")
    if issues or missing:
        print("Project has unresolved issues.")
        return 1
    print("Project is valid.")
    return 0


def _run_doctor(args) -> int:
    from .doctor import READINESS_DEGRADED, READINESS_READY, run_doctor

    report = run_doctor(
        game_root=args.game_root,
        state_dir=args.state_dir,
        repak_path=args.repak,
    )
    print(report.render(), end="")
    ready = report.readiness in (READINESS_READY, READINESS_DEGRADED)
    return 0 if ready else 1


def _run_creator(args) -> int:
    if args.check_studio:
        from .studio_preview import _static_files, STUDIO

        _static_files(STUDIO)
        print("Studio preview resources verified.")
        return 0
    from .gui import GuiUnavailableError, run_creator

    try:
        return run_creator(
            repak_path=args.repak,
            hide_console_if_owned=_is_frozen(),
        )
    except GuiUnavailableError as exc:
        print(f"moonanchor {__version__}: {exc}.", file=sys.stderr)
        print(
            "Run 'moonanchor menu' or use the manifest CLI instead.",
            file=sys.stderr,
        )
        return 1


def main(argv=None):
    if argv is None:
        argv = list(sys.argv[1:])
        if not argv and _is_frozen():
            from .gui import GuiUnavailableError, run_gui

            try:
                return run_gui(hide_console_if_owned=True)
            except GuiUnavailableError:
                from .launcher import run_launcher

                return run_launcher(pause_on_exit=True)
    else:
        argv = list(argv)
    if argv and argv[0] == "__apply-update":
        from .updater import run_update_helper

        return run_update_helper(argv[1:])
    args = build_parser().parse_args(argv)
    if args.command == "validate":
        return validate_main([str(args.manifest)])
    if args.command == "inspect":
        return importer_main([str(args.manifest)])
    if args.command == "preview":
        return preview_main([str(args.manifest)])
    try:
        if args.command == "menu":
            return _run_menu(args)
        if args.command == "gui":
            return _run_gui(args)
        if args.command == "creator":
            return _run_creator(args)
        if args.command == "project":
            return _run_project(args)
        if args.command == "doctor":
            return _run_doctor(args)
        if args.command == "build":
            return _run_build(args)
        if args.command == "preflight":
            return _run_preflight(args)
        if args.command == "install":
            return _run_install(args)
        if args.command == "install-pak":
            return _run_install_pak(args)
        if args.command == "uninstall":
            return _run_uninstall(args)
        if args.command == "update-mod":
            return _run_update_mod(args)
        if args.command == "self-update":
            return _run_self_update(args)
        if args.command == "verify-install":
            return _run_verify_install(args)
        if args.command == "list":
            return _run_list(args)
        if args.command == "status":
            return _run_status(args)
        if args.command == "package":
            return _run_package(args)
        if args.command == "bundle":
            return _run_bundle(args)
        if args.command == "catalog":
            return _run_catalog(args)
        if args.command == "plugins":
            return _run_plugins(args)
    except (ValueError, OSError, RecursionError) as exc:
        return _fail(exc)
    raise AssertionError(f"unhandled command: {args.command}")
