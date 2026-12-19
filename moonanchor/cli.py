"""Unified command-line entry point for MOON ANCHOR."""
import argparse
from pathlib import Path
import sys

from . import __version__
from .build import build_mod, load_staged_build, preflight_mod, stage_build
from .importer import main as importer_main
from .install import Installer
from .paths import default_state_dir
from .preview import main as preview_main
from .processes import ensure_game_not_running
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

    preflight = commands.add_parser(
        "preflight",
        help="validate and resolve a Record mod without staging build artifacts",
    )
    preflight.add_argument("manifest", type=Path)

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
        "catalog", help="build or verify a static mod catalog"
    )
    catalog_commands = catalog.add_subparsers(
        dest="catalog_command", required=True
    )
    catalog_build = catalog_commands.add_parser(
        "build", help="build a deterministic catalog from local .moonmod bundles"
    )
    catalog_build.add_argument("bundles", type=Path, nargs="+")
    catalog_build.add_argument("--output", type=Path, required=True)
    catalog_verify = catalog_commands.add_parser(
        "verify", help="verify local catalog bundles and metadata"
    )
    catalog_verify.add_argument("catalog", type=Path)
    catalog_verify.add_argument("--bundle-dir", type=Path, default=None)
    return parser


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


def _render_uninstall_plan(plan) -> str:
    lines = [
        f"Uninstall plan: {terminal_text(plan.mod_id)}",
        f"Game root: {terminal_text(str(plan.root))}",
    ]
    for item in plan.files:
        lines.append(f"  {item.action}: {terminal_text(item.path)}")
    return "\n".join(lines)


def _run_build(args) -> int:
    from .adapters.record import RecordProfile, record_registry

    profile = RecordProfile.from_environment()
    source = profile.asset_source()
    registry = record_registry()
    result = build_mod(args.manifest, source, registry)
    stage_build(result, args.stage)
    print(result.report(), end="")
    return 0


def _run_preflight(args) -> int:
    from .adapters.record import RecordProfile, record_registry

    profile = RecordProfile.from_environment()
    source = profile.asset_source()
    registry = record_registry()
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


def _run_install_bundle(args) -> int:
    from .adapters.record import (
        RepakCli,
        load_mod_bundle,
        verify_mod_bundle,
    )

    if args.sha256 is not None:
        expected = args.sha256.strip().lower()
        if len(expected) != 64 or any(
            char not in "0123456789abcdef" for char in expected
        ):
            raise ValueError("--sha256 must be a 64-character hex digest")
    else:
        expected = None
    bundle = load_mod_bundle(args.build)
    if expected is not None and bundle.archive_sha256 != expected:
        raise ValueError(
            "bundle SHA-256 mismatch: "
            f"expected {expected}, got {bundle.archive_sha256}"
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


def _run_catalog(args) -> int:
    from .adapters.record import (
        build_mod_catalog,
        load_mod_catalog,
        verify_mod_catalog,
    )

    if args.catalog_command == "build":
        catalog = build_mod_catalog(args.bundles, args.output)
        print(f"Built catalog: {terminal_text(str(catalog.path))}")
        print(
            f"Catalog entries: {len(catalog.entries)} "
            f"profile={terminal_text(catalog.profile)}"
        )
        return 0
    catalog = load_mod_catalog(args.catalog)
    entries = verify_mod_catalog(catalog, args.bundle_dir)
    print(
        f"Verified catalog {terminal_text(str(catalog.path))}: "
        f"{len(entries)} bundle(s)"
    )
    for entry in entries:
        print(
            f"  {terminal_text(entry.mod_id)}: "
            f"{terminal_text(entry.url)} sha256={entry.bundle_sha256}"
        )
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "validate":
        return validate_main([str(args.manifest)])
    if args.command == "inspect":
        return importer_main([str(args.manifest)])
    if args.command == "preview":
        return preview_main([str(args.manifest)])
    try:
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
    except (ValueError, OSError, RecursionError) as exc:
        return _fail(exc)
    raise AssertionError(f"unhandled command: {args.command}")
