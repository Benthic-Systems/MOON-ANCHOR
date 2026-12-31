import hashlib
import importlib
import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import moonanchor
from moonanchor import cli


def load_tool_module(name: str, filename: str):
    path = ROOT / "tools" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    tools_dir = str(path.parent)
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    spec.loader.exec_module(module)
    return module


def load_release_notes_module():
    return load_tool_module(
        "moonanchor_release_notes", "release_notes.py"
    )


def job_block(workflow: str, name: str) -> str:
    match = re.search(
        rf"^  {re.escape(name)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:\s*$|\Z)",
        workflow,
        re.MULTILINE | re.DOTALL,
    )
    if match is None:
        raise AssertionError(f"job {name!r} not found in workflow")
    return match.group(1)


class ReleaseMetadataTests(unittest.TestCase):
    def setUp(self):
        self.pyproject = tomllib.loads(
            (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        self.project = self.pyproject["project"]

    def test_package_metadata_and_console_entry_point(self):
        self.assertEqual(self.project["name"], "moonanchor")
        self.assertEqual(self.project["requires-python"], ">=3.12")
        self.assertEqual(self.project["license"], "MIT")
        self.assertEqual(self.project["license-files"], ["LICENSE"])
        self.assertNotIn(
            "License :: OSI Approved :: MIT License",
            self.project["classifiers"],
        )
        for version in ("3.12", "3.13", "3.14"):
            self.assertIn(
                f"Programming Language :: Python :: {version}",
                self.project["classifiers"],
            )
        self.assertEqual(
            self.pyproject["build-system"]["requires"],
            ["setuptools>=77"],
        )
        self.assertNotIn("dependencies", self.project)
        self.assertNotIn("version", self.project)
        self.assertEqual(self.project["dynamic"], ["version"])
        scripts = self.project["scripts"]
        self.assertEqual(scripts, {"moonanchor": "moonanchor.cli:main"})
        module_name, function_name = scripts["moonanchor"].split(":", 1)
        target = getattr(importlib.import_module(module_name), function_name)
        self.assertTrue(callable(target))
        self.assertIs(target, cli.main)
        dynamic = self.pyproject["tool"]["setuptools"]["dynamic"]
        self.assertEqual(
            dynamic["version"], {"attr": "moonanchor.__version__"}
        )

    def test_cli_entry_point_function_runs_version(self):
        code = (
            "from moonanchor.cli import main; "
            "raise SystemExit(main(['--version']))"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", code],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(), f"moonanchor {moonanchor.__version__}"
        )

    def test_version_is_consistent_across_docs_and_changelog(self):
        version = moonanchor.__version__
        self.assertRegex(version, r"^[0-9]+\.[0-9]+\.[0-9]+$")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        sections = re.findall(
            rf"^## \[{re.escape(version)}\](?:[ \t]|$)",
            changelog,
            re.MULTILINE,
        )
        self.assertEqual(len(sections), 1)
        api = (ROOT / "API.md").read_text(encoding="utf-8")
        self.assertIn(f"currently `{version}`", api)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertRegex(
            readme, rf"(?:Alpha|Beta|Stable|Release candidate) \(`v{re.escape(version)}`\)"
        )
        scope = (ROOT / "SCOPE.md").read_text(encoding="utf-8")
        self.assertIn(f"`v{version}`", scope)


class ReleaseNotesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_release_notes_module()

    def test_extract_section_accepts_bare_version_and_tag(self):
        changelog = (
            "# Changelog\n\n"
            "## [0.13.0] - 2026-12-20\n\n### Added\n- newer thing\n\n"
            "## [0.12.0] - 2026-12-19\n\n### Added\n- thing\n\n"
            "## [0.11.0] - 2026-12-18\n\n### Fixed\n- old thing\n"
        )
        expected = (
            "## [0.12.0] - 2026-12-19\n\n### Added\n- thing\n"
        )
        for value in ("0.12.0", "v0.12.0"):
            with self.subTest(value=value):
                self.assertEqual(
                    self.module.extract_release_notes(changelog, value),
                    expected,
                )

    def test_extract_release_notes_handles_last_section(self):
        changelog = (
            "# Changelog\n\n"
            "## [0.12.0] - 2026-12-19\n\n- first\n\n"
            "## [0.11.0] - 2026-12-18\n\n- last\n"
        )
        self.assertEqual(
            self.module.extract_release_notes(changelog, "0.11.0"),
            "## [0.11.0] - 2026-12-18\n\n- last\n",
        )

    def test_extract_release_notes_rejects_invalid_or_missing_sections(self):
        changelog = (
            "# Changelog\n\n"
            "## [0.12.0] - 2026-12-19\n\n\n"
            "## [0.11.0] - 2026-12-18\n\n- last\n\n"
            "## [0.11.0] - 2026-12-17\n\n- duplicate\n"
        )
        for version in (
            "",
            "0.12",
            "0.12.0\n## [0.1.0]",
            "v0.12.0-extra!",
        ):
            with self.subTest(version=version):
                with self.assertRaises(ValueError):
                    self.module.extract_release_notes(changelog, version)
        for version in ("0.10.0", "0.12.0", "0.11.0"):
            with self.subTest(version=version):
                with self.assertRaises(ValueError):
                    self.module.extract_release_notes(changelog, version)

    def test_release_notes_cli(self):
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                str(ROOT / "tools" / "release_notes.py"),
                f"v{moonanchor.__version__}",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(
            result.stdout.startswith(
                f"## [{moonanchor.__version__}] - "
            )
        )

        missing = subprocess.run(
            [
                sys.executable,
                "-B",
                str(ROOT / "tools" / "release_notes.py"),
                "v99.99.99",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
        self.assertEqual(missing.returncode, 1)
        self.assertEqual(missing.stdout, "")
        self.assertIn("no section for version 99.99.99", missing.stderr)

        with tempfile.TemporaryDirectory() as temp:
            changelog = Path(temp) / "CHANGELOG.md"
            changelog.write_text(
                "## [1.2.3] - 2026-01-01\n\n- note\n",
                encoding="utf-8",
            )
            custom = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(ROOT / "tools" / "release_notes.py"),
                    "v1.2.3",
                    "--changelog",
                    str(changelog),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
            )
            self.assertEqual(custom.returncode, 0, custom.stderr)
            self.assertEqual(
                custom.stdout,
                "## [1.2.3] - 2026-01-01\n\n- note\n",
            )


class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = (
            ROOT / ".github" / "workflows" / "release.yml"
        ).read_text(encoding="utf-8")
        self.guide = (ROOT / "docs" / "releasing.md").read_text(
            encoding="utf-8"
        )

    def test_workflow_is_tag_driven_and_runs_required_checks(self):
        required = (
            "name: Release",
            "tags:",
            '- "v*"',
            "contents: write",
            "GITHUB_REF_NAME",
            "moonanchor.__version__",
            "python -B -m unittest discover -s tests",
            "node tools/website/test-site-build.cjs",
            "node tools/ap-planner/test-card-ledger-v2.cjs",
            "workflow_dispatch:",
            "python -m build",
            "tools/verify_wheel.py dist",
            "tools/verify_sdist.py dist",
            "tools/verify_checksums.py dist --require",
            "tools/release_notes.py",
            "SHA256SUMS",
            "SHA256SUMS-windows-exe",
            "tools/setup_windows_python.ps1",
            "tools/windows-build-requirements.txt",
            "tools/fetch_repak.py",
            "tools/build_windows_exe.py",
            "--repak-dir build\\repak",
            "--verify-reproducible",
            "tools/verify_windows_exe.py",
            "--require-repak",
            "moonanchor-win64.zip",
            "sha256sum -c SHA256SUMS-windows-exe",
            "needs: [build, windows-exe, macos-compatibility]",
            "uses: ./.github/workflows/macos-compatibility.yml",
            "gh release create",
            "environment: release",
            "github.event_name == 'push'",
            "vars.RELEASE_AUTHORIZED == 'true'",
            "steps.version.outputs.tag",
        )
        for needle in required:
            with self.subTest(needle=needle):
                self.assertIn(needle, self.workflow)

        tests_workflow = (
            ROOT / ".github" / "workflows" / "tests.yml"
        ).read_text(encoding="utf-8")
        for needle in (
            "os: [ubuntu-latest, windows-latest]",
            'python-version: ["3.12", "3.14"]',
            "python -m build",
            "python -B tools/verify_sdist.py dist",
            "python -B tools/verify_wheel.py dist",
            "windows-exe:",
            'tools/setup_windows_python.ps1',
            'tools/windows-build-requirements.txt',
            "tools/fetch_repak.py",
            "tools/build_windows_exe.py",
            "--repak-dir build\\repak",
            "--verify-reproducible",
            "tools/verify_windows_exe.py",
            "--require-repak",
            'node-version: "24"',
            "tools/website/test-site-build.cjs",
            "tools/ap-planner/test-card-ledger-v2.cjs",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, tests_workflow)
        macos_workflow = (
            ROOT / ".github" / "workflows" / "macos-compatibility.yml"
        ).read_text(encoding="utf-8")
        for needle in (
            "name: macOS Compatibility",
            'cron: "17 6 * * 1"',
            "workflow_dispatch:",
            "workflow_call:",
            "runs-on: macos-latest",
            'python-version: ["3.12", "3.14"]',
            "python -B -m unittest discover -s tests",
            "python -B tools/reproducible_sdist.py dist --check",
            "python -B tools/verify_sdist.py dist",
            "python -B tools/verify_wheel.py dist",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, macos_workflow)
        requirements = (ROOT / "tools" / "windows-build-requirements.txt").read_text(
            encoding="utf-8"
        )
        self.assertIn("pyinstaller==6.22.3", requirements.splitlines())
        bootstrap = (ROOT / "tools" / "setup_windows_python.ps1").read_text(
            encoding="utf-8"
        )
        self.assertIn("952f83b16f7e8023bac5e1c48dba9e4c1b9a14d63341eb5433c05869093acb97", bootstrap)
        self.assertNotIn('node-version: "20"', tests_workflow)

    def test_workflow_actions_are_pinned_to_commit_shas(self):
        pattern = re.compile(
            r"^\s*(?:- )?uses: [A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@"
            r"[0-9a-f]{40} # v[0-9]+\.[0-9]+\.[0-9]+$"
        )
        for relative in (
            ".github/workflows/release.yml",
            ".github/workflows/tests.yml",
            ".github/workflows/macos-compatibility.yml",
        ):
            text = (ROOT / relative).read_text(encoding="utf-8")
            uses = [
                line for line in text.splitlines()
                if re.match(r"^\s*(?:- )?uses:", line)
            ]
            self.assertTrue(uses, relative)
            for line in uses:
                with self.subTest(workflow=relative, line=line.strip()):
                    if "uses: ./" in line:
                        self.assertRegex(
                            line,
                            r"^\s*(?:- )?uses: \./\.github/workflows/[a-z-]+\.yml$",
                        )
                    else:
                        self.assertRegex(line, pattern)

    def test_verify_wheel_rejects_missing_or_ambiguous_wheels(self):
        script = ROOT / "tools" / "verify_wheel.py"
        with tempfile.TemporaryDirectory() as temp:
            dist = Path(temp)
            missing = subprocess.run(
                [sys.executable, "-B", str(script), str(dist)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
            )
            self.assertEqual(missing.returncode, 1)
            self.assertEqual(missing.stdout, "")
            self.assertIn(
                "expected one moonanchor wheel", missing.stderr
            )
            for version in ("0.12.0", "0.12.1"):
                (dist / f"moonanchor-{version}-py3-none-any.whl").write_bytes(
                    b"")
            ambiguous = subprocess.run(
                [sys.executable, "-B", str(script), str(dist)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
            )
            self.assertEqual(ambiguous.returncode, 1)
            self.assertIn("found 2", ambiguous.stderr)

    def test_verify_wheel_script_checks_installed_package_and_cli(self):
        script = (ROOT / "tools" / "verify_wheel.py").read_text(
            encoding="utf-8"
        )
        for needle in (
            "moonanchor.__version__",
            "moonanchor.__file__",
            '"-m"',
            '"pip"',
            '"install"',
            '"--no-deps"',
            '"--version"',
            '"validate"',
            "is_relative_to(env_dir.resolve())",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, script)

    def test_branch_dispatch_is_non_publishing_rehearsal(self):
        self.assertIn("workflow_dispatch:", self.workflow)
        self.assertIn(
            'if os.environ["GITHUB_EVENT_NAME"] == "push":',
            self.workflow,
        )
        self.assertIn(
            "if: ${{ github.event_name == 'push' && "
            "vars.RELEASE_AUTHORIZED == 'true' }}",
            self.workflow,
        )
        self.assertIn("workflow_dispatch", self.guide)
        self.assertIn("non-publishing rehearsal", self.guide)

    def test_pypi_publish_job_is_gated_and_disabled_by_default(self):
        job = job_block(self.workflow, "pypi-publish")
        self.assertIn(
            "if: ${{ github.event_name == 'push' && "
            "vars.PYPI_AUTHORIZED == 'true' }}",
            job,
        )
        self.assertIn("needs: [build, publish]", job)
        self.assertIn("environment: pypi", job)
        self.assertIn("id-token: write", job)
        self.assertIn("contents: read", job)
        self.assertNotIn("contents: write", job)
        self.assertNotIn("password:", job)
        self.assertNotIn("secrets.", job)
        self.assertNotIn("workflow_dispatch", job)

    def test_pypi_publish_uses_only_verified_wheel_and_sdist(self):
        job = job_block(self.workflow, "pypi-publish")
        self.assertIn("name: release-assets", job)
        self.assertIn(
            "python -B tools/verify_checksums.py release-assets "
            '--require "*.whl" --require "*.tar.gz"',
            job,
        )
        self.assertIn(
            "python -B tools/select_pypi_artifacts.py release-assets",
            job,
        )
        self.assertIn(
            '--version "${{ needs.build.outputs.version }}"', job
        )
        self.assertIn("--output pypi-dist", job)
        self.assertIn("pypa/gh-action-pypi-publish@", job)
        self.assertIn("packages-dir: pypi-dist", job)
        self.assertLess(
            job.index("tools/verify_checksums.py release-assets"),
            job.index("tools/select_pypi_artifacts.py release-assets"),
        )

    def test_github_release_job_remains_authorized_and_protected(self):
        job = job_block(self.workflow, "publish")
        self.assertIn(
            "if: ${{ github.event_name == 'push' && "
            "vars.RELEASE_AUTHORIZED == 'true' }}",
            job,
        )
        self.assertIn("environment: release", job)
        self.assertIn("gh release create", job)

    def test_verify_sdist_rejects_missing_or_ambiguous_sdists(self):
        script = ROOT / "tools" / "verify_sdist.py"
        with tempfile.TemporaryDirectory() as temp:
            dist = Path(temp)
            missing = subprocess.run(
                [sys.executable, "-B", str(script), str(dist)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
            )
            self.assertEqual(missing.returncode, 1)
            self.assertIn("expected one moonanchor sdist", missing.stderr)
            for version in ("0.12.0", "0.12.1"):
                (dist / f"moonanchor-{version}.tar.gz").write_bytes(b"")
            ambiguous = subprocess.run(
                [sys.executable, "-B", str(script), str(dist)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
            )
            self.assertEqual(ambiguous.returncode, 1)
            self.assertIn("found 2", ambiguous.stderr)

    def test_verify_checksums_accepts_valid_and_rejects_tampering(self):
        tool = load_tool_module(
            "moonanchor_verify_checksums", "verify_checksums.py"
        )
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            wheel = directory / "moonanchor-0.15.0-py3-none-any.whl"
            sdist = directory / "moonanchor-0.15.0.tar.gz"
            wheel.write_bytes(b"wheel-data")
            sdist.write_bytes(b"sdist-data")
            lines = []
            for item in (wheel, sdist):
                digest = hashlib.sha256(item.read_bytes()).hexdigest()
                lines.append(f"{digest}  {item.name}")
            (directory / "SHA256SUMS").write_text(
                "\n".join(lines) + "\n", encoding="utf-8"
            )
            verified = tool.verify_checksums(
                directory, requirements=["*.whl", "*.tar.gz"]
            )
            self.assertEqual(verified, (wheel.name, sdist.name))
            with self.assertRaises(ValueError):
                tool.verify_checksums(
                    directory, requirements=["*.zip"]
                )
            sdist.write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                tool.verify_checksums(directory)
            (directory / "SHA256SUMS").write_text(
                "not a checksum\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "malformed"):
                tool.verify_checksums(directory)
            digest = hashlib.sha256(b"x").hexdigest()
            (directory / "SHA256SUMS").write_text(
                f"{digest}  ../escape\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "unsafe"):
                tool.verify_checksums(directory)

    def test_live_acceptance_runbook_covers_gated_steps(self):
        runbook = (
            ROOT / "docs" / "acceptance-record.md"
        ).read_text(encoding="utf-8")
        for needle in (
            "game is closed",
            "install-pak",
            "--apply",
            "In-game result visible",
            "Uninstall apply result",
            "Restoration verified",
            "SHA256",
            "list",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, runbook)

    def test_release_guide_covers_gates_and_verification(self):
        for needle in (
            "Distribution authorization",
            "RELEASE_AUTHORIZED",
            "PYPI_AUTHORIZED",
            "environment `release`",
            "environment `pypi`",
            "Trusted Publishing",
            "git tag -a v<version>",
            "SHA256SUMS",
            "PyPI publishing is optional",
            "non-publishing rehearsal",
            "Get-FileHash",
            "moonanchor-release-check",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.guide)


class PyPIArtifactSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_tool_module(
            "moonanchor_select_pypi_artifacts",
            "select_pypi_artifacts.py",
        )

    def _source(self, directory: Path, version: str = "1.2.3") -> Path:
        source = directory / "release-assets"
        source.mkdir()
        wheel = source / f"moonanchor-{version}-py3-none-any.whl"
        sdist = source / f"moonanchor-{version}.tar.gz"
        wheel.write_bytes(b"wheel")
        sdist.write_bytes(b"sdist")
        lines = [
            f"{hashlib.sha256(item.read_bytes()).hexdigest()}  {item.name}"
            for item in (wheel, sdist)
        ]
        (source / "SHA256SUMS").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )
        (source / "release-notes.md").write_text(
            "notes\n", encoding="utf-8"
        )
        return source

    def test_selects_exactly_the_matching_wheel_and_sdist(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = self._source(root)
            destination = root / "pypi-dist"
            wheel, sdist = self.module.select_artifacts(
                source, destination, "1.2.3"
            )
            self.assertEqual(
                wheel, "moonanchor-1.2.3-py3-none-any.whl"
            )
            self.assertEqual(sdist, "moonanchor-1.2.3.tar.gz")
            self.assertEqual(
                sorted(item.name for item in destination.iterdir()),
                [
                    "moonanchor-1.2.3-py3-none-any.whl",
                    "moonanchor-1.2.3.tar.gz",
                ],
            )

    def test_rejects_missing_or_ambiguous_distributions(self):
        cases = (
            ("moonanchor-1.2.3-py3-none-any.whl", "wheel"),
            ("moonanchor-1.2.3.tar.gz", "sdist"),
        )
        for name, kind in cases:
            with self.subTest(kind=kind, state="missing"):
                with tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    source = self._source(root)
                    (source / name).unlink()
                    with self.assertRaisesRegex(
                        ValueError, f"expected one moonanchor {kind}"
                    ):
                        self.module.select_artifacts(
                            source, root / "out", "1.2.3"
                        )
            with self.subTest(kind=kind, state="ambiguous"):
                with tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    source = self._source(root)
                    extra = name.replace("1.2.3", "1.2.4")
                    (source / extra).write_bytes(b"extra")
                    with self.assertRaisesRegex(ValueError, "found 2"):
                        self.module.select_artifacts(
                            source, root / "out", "1.2.3"
                        )

    def test_rejects_version_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = self._source(root)
            with self.assertRaisesRegex(
                ValueError, "does not match release version"
            ):
                self.module.select_artifacts(
                    source, root / "out", "9.9.9"
                )

    def test_rejects_non_empty_destination(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = self._source(root)
            destination = root / "out"
            destination.mkdir()
            (destination / "stale.whl").write_bytes(b"stale")
            with self.assertRaisesRegex(
                ValueError, "not an empty directory"
            ):
                self.module.select_artifacts(
                    source, destination, "1.2.3"
                )

    def test_requires_both_selected_files_in_checksum_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = self._source(root)
            checksums = source / "SHA256SUMS"
            first_line = checksums.read_text(
                encoding="utf-8"
            ).splitlines()[0]
            checksums.write_text(
                first_line + "\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(
                ValueError, "is not covered by SHA256SUMS"
            ):
                self.module.select_artifacts(
                    source, root / "out", "1.2.3"
                )

    def test_rejects_missing_or_malformed_checksum_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = self._source(root)
            (source / "SHA256SUMS").unlink()
            with self.assertRaisesRegex(ValueError, "cannot read"):
                self.module.select_artifacts(
                    source, root / "out", "1.2.3"
                )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = self._source(root)
            (source / "SHA256SUMS").write_text(
                "not a checksum\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "malformed"):
                self.module.select_artifacts(
                    source, root / "out", "1.2.3"
                )

    def test_rejects_checksum_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = self._source(root)
            wheel = next(source.glob("*.whl"))
            wheel.write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                self.module.select_artifacts(
                    source, root / "out", "1.2.3"
                )

    def test_cli_selects_artifacts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = self._source(root)
            destination = root / "pypi-dist"
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(ROOT / "tools" / "select_pypi_artifacts.py"),
                    str(source),
                    "--version",
                    "1.2.3",
                    "--output",
                    str(destination),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(
                "Selected PyPI distributions:", result.stdout
            )


if __name__ == "__main__":
    unittest.main()
