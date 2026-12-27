"""Repository hygiene checks for docs links, workflow pins, and version refs."""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from urllib.parse import unquote

import moonanchor

ROOT = Path(__file__).resolve().parent.parent
LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*(<[^>]+>|[^)\s]+)(?:\s+[\"'][^)]*[\"'])?\s*\)")
FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
USES_RE = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)")


def markdown_documents() -> list[Path]:
    documents = set(ROOT.glob("*.md"))
    documents.update((ROOT / "docs").glob("*.md"))
    documents.update((ROOT / "data" / "ap-planner").glob("*.md"))
    documents.update((ROOT / "tools" / "ap-planner").glob("*.md"))
    documents.update((ROOT / "tools" / "website").glob("*.md"))
    documents.update((ROOT / ".github").rglob("*.md"))
    documents.update((ROOT / "examples").glob("*/README.md"))
    return sorted(documents)


class MarkdownLinkTests(unittest.TestCase):
    def test_relative_markdown_links_resolve(self):
        checked = 0
        missing: list[str] = []
        attributes = ROOT / ".gitattributes"
        scoped_archive = (
            not (ROOT / ".git").exists()
            and not (ROOT / "tools" / "ap-planner").exists()
            and not (ROOT / "data" / "ap-planner").exists()
            and attributes.is_file()
            and "/tools/ap-planner export-ignore" in attributes.read_text(encoding="utf-8")
            and "/data/ap-planner export-ignore" in attributes.read_text(encoding="utf-8")
        )
        excluded_roots = (ROOT / "tools" / "ap-planner", ROOT / "data" / "ap-planner")
        for document in markdown_documents():
            text = document.read_text(encoding="utf-8")
            text = FENCE_RE.sub("", text)
            text = INLINE_CODE_RE.sub("", text)
            for match in LINK_RE.finditer(text):
                href = match.group(1).strip("<>")
                if href.startswith(("#", "http://", "https://", "mailto:")):
                    continue
                target = unquote(href.split("#", 1)[0])
                if not target:
                    continue
                checked += 1
                resolved = (document.parent / target).resolve()
                if not resolved.exists():
                    # These links refer to intentionally omitted planner inputs
                    # in Git source archives. Full checkouts still verify them.
                    if scoped_archive and any(resolved.is_relative_to(p) for p in excluded_roots):
                        continue
                    missing.append(f"{document.relative_to(ROOT)}: {href}")
        self.assertGreater(checked, 20, "expected to check a meaningful number of links")
        self.assertEqual(missing, [], "broken relative Markdown links:\n" + "\n".join(missing))


class WorkflowHygieneTests(unittest.TestCase):
    def test_all_workflow_actions_are_pinned_to_full_commit_shas(self):
        workflows = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
        self.assertTrue(workflows, "expected GitHub Actions workflows")
        for workflow in workflows:
            for lineno, line in enumerate(workflow.read_text(encoding="utf-8").splitlines(), start=1):
                match = USES_RE.search(line)
                if not match:
                    continue
                ref = match.group(1).strip("'\"")
                if ref.startswith("./"):
                    continue
                with self.subTest(workflow=workflow.name, line=lineno, ref=ref):
                    self.assertRegex(
                        ref,
                        r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[^@\s]+)?@[0-9a-f]{40}$",
                        "action must be pinned to a full 40-character commit SHA",
                    )
                    self.assertRegex(line, r"#\s*v\d", "pinned action should keep a version comment")

    def test_dependabot_monitors_pinned_actions(self):
        config = (ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
        self.assertIn("version: 2", config)
        self.assertIn('package-ecosystem: "github-actions"', config)
        self.assertIn('directory: "/"', config)
        self.assertIn('interval: "monthly"', config)
        self.assertIn("groups:", config)


class VersionReferenceHygieneTests(unittest.TestCase):
    def test_homepage_uses_published_version_and_docs_describe_candidate(self):
        version = moonanchor.__version__
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        stable = re.search(r"(?:Latest stable|Stable) \(`v([0-9]+\.[0-9]+\.[0-9]+)`\)", readme)
        self.assertIsNotNone(stable, "README must identify the published stable version")
        published = stable.group(1)
        if f"Release candidate (`v{version}`)" in readme:
            self.assertNotEqual(published, version, "candidate must not be marked stable")
        expectations = (
            ("tools/website/landing.html", f"Framework + desktop manager / v{published} stable"),
            ("tools/website/landing.html", f"<strong>v{published}</strong>"),
            ("docs/compatibility.md", f"`{version}`"),
            ("FRAMEWORK.md", f"`v{version}`"),
        )
        for relative, needle in expectations:
            with self.subTest(document=relative, needle=needle):
                text = (ROOT / relative).read_text(encoding="utf-8")
                self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
