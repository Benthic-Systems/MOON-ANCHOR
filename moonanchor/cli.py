"""Unified command-line entry point for MOON ANCHOR."""
import argparse
import os
from pathlib import Path
import sys

from . import __version__
from .build import build_mod, load_staged_build, preflight_mod, stage_build
from .importer import main as importer_main
from .install import Installer
from .preview import main as preview_main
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
        "install", help="dry-run or apply a staged build to a game root"
    )
    install.add_argument("build", type=Path)
    install.add_argument("--game-root", type=Path, required=True)
    install.add_argument("--state-dir", type=Path, required=True)
    install.add_argument("--apply", action="store_true")

    uninstall = commands.add_parser(
        "uninstall", help="dry-run or restore an installed mod"
    )
    uninstall.add_argument("mod_id")
    uninstall.add_argument("--game-root", type=Path, required=True)
    uninstall.add_argument("--state-dir", type=Path, required=True)
    uninstall.add_argument("--apply", action="store_true")

    install_pak = commands.add_parser(
        "install-pak",
        help="dry-run or apply a verified Record patch pak to a game root",
    )
    install_pak.add_argument("pak", type=Path)
    install_pak.add_argument("--mod-id", default=None)
    install_pak.add_argument("--game-root", type=Path, required=True)
    install_pak.add_argument("--state-dir", type=Path, required=True)
    install_pak.add_argument("--repak", type=Path, default=None)
    install_pak.add_argument("--apply", action="store_true")

    verify = commands.add_parser(
        "verify-install", help="verify installed files and backup metadata"
    )
    verify.add_argument("mod_id")
    verify.add_argument("--game-root", type=Path, required=True)
    verify.add_argument("--state-dir", type=Path, required=True)

    package = commands.add_parser(
        "package", help="package a staged build into a verified Record patch pak"
    )
    package.add_argument("build", type=Path)
    package.add_argument("--output", type=Path, required=True)
    package.add_argument("--repak", type=Path, default=None)
    return parser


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


def _run_install(args) -> int:
    staged = load_staged_build(args.build)
    installer = Installer(args.game_root, args.state_dir)
    plan = installer.plan_install(staged)
    if not args.apply:
        print(_render_install_plan(plan))
        print("Dry run: no files were written. Re-run with --apply to install.")
        return 0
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

    repak_path = args.repak or os.environ.get("MOONANCHOR_REPAK")
    if not repak_path:
        raise ValueError(
            "repak executable is required via --repak or MOONANCHOR_REPAK"
        )
    mod_id = args.mod_id if args.mod_id is not None else _default_pak_mod_id(args.pak)
    patch_pak = verify_patch_pak(args.pak, RepakCli(repak_path), mod_id=mod_id)
    payload = patch_pak_install_payload(patch_pak)
    installer = Installer(args.game_root, args.state_dir)
    plan = installer.plan_install(payload)
    if not args.apply:
        print(_render_install_plan(plan))
        print("Dry run: no files were written. Re-run with --apply to install.")
        return 0
    record = installer.apply_install(payload)
    print(f"Installed {terminal_text(record.mod_id)}: {len(record.files)} file(s)")
    return 0


def _run_uninstall(args) -> int:
    installer = Installer(args.game_root, args.state_dir)
    plan = installer.plan_uninstall(args.mod_id)
    if not args.apply:
        print(_render_uninstall_plan(plan))
        print("Dry run: no files were written. Re-run with --apply to uninstall.")
        return 0
    record = installer.apply_uninstall(args.mod_id)
    print(f"Uninstalled {terminal_text(record.mod_id)}: {len(record.files)} file(s)")
    return 0


def _run_verify_install(args) -> int:
    installer = Installer(args.game_root, args.state_dir)
    record = installer.verify_install(args.mod_id)
    print(f"Verified install {terminal_text(record.mod_id)}: {len(record.files)} file(s)")
    return 0


def _run_package(args) -> int:
    from .adapters.record import RepakCli, build_patch_pak

    staged = load_staged_build(args.build)
    repak_path = args.repak or os.environ.get("MOONANCHOR_REPAK")
    if not repak_path:
        raise ValueError(
            "repak executable is required via --repak or MOONANCHOR_REPAK"
        )
    result = build_patch_pak(staged, args.output, RepakCli(repak_path))
    print(
        f"Packaged {terminal_text(result.mod_id)}: "
        f"{terminal_text(str(result.path))} sha256={result.sha256} "
        f"size={result.size} files={len(result.files)}"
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
        if args.command == "package":
            return _run_package(args)
    except (ValueError, OSError, RecursionError) as exc:
        return _fail(exc)
    raise AssertionError(f"unhandled command: {args.command}")
