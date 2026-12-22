"""Checks for the self-owned Unreal sample and its portable validation core."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples" / "unreal-sample"
sys.path.insert(0, str(ROOT))
from moonanchor.manifest import read_validated_manifest


class UnrealSampleManifestTests(unittest.TestCase):
    def test_sample_manifest_is_valid_and_ordered(self):
        manifest = SAMPLE / "Content" / "MoonAnchor" / "manifest.json"
        data = read_validated_manifest(manifest)
        self.assertEqual(data["format_version"], "1.0.0")
        self.assertEqual(data["id"], "moon-anchor-sample")
        self.assertEqual(
            [item["source"] for item in data["content"]],
            [
                "content/anchor-relay.json",
                "content/tide-ledger.json",
                "content/quiet-orbit.json",
            ],
        )
        self.assertTrue(all(item["title"] for item in data["content"]))
        self.assertTrue(all(item["description"] for item in data["content"]))

    def test_sample_content_is_declarative_json_only(self):
        content_root = SAMPLE / "Content"
        files = [path for path in content_root.rglob("*") if path.is_file()]
        self.assertTrue(files)
        for path in files:
            with self.subTest(path=path.relative_to(SAMPLE)):
                self.assertEqual(path.suffix.lower(), ".json")

    def test_uproject_matches_module_and_config(self):
        uproject = json.loads((SAMPLE / "MoonAnchorSample.uproject").read_text(encoding="utf-8"))
        self.assertEqual(uproject["EngineAssociation"], "4.27")
        self.assertEqual([module["Name"] for module in uproject["Modules"]], ["MoonAnchorSample"])

        for relative in (
            "Source/MoonAnchorSample.Target.cs",
            "Source/MoonAnchorSampleEditor.Target.cs",
            "Source/MoonAnchorSample/MoonAnchorSample.Build.cs",
            "Source/MoonAnchorSample/MoonAnchorSample.cpp",
            "Source/MoonAnchorSample/MoonAnchorContentLoader.cpp",
            "Source/MoonAnchorSample/MoonAnchorManifestCore.cpp",
            "Content/MoonAnchor/manifest.json",
            "README.md",
        ):
            with self.subTest(path=relative):
                self.assertTrue((SAMPLE / relative).is_file())

        engine_ini = (SAMPLE / "Config" / "DefaultEngine.ini").read_text(encoding="utf-8")
        self.assertIn(
            "GlobalDefaultGameMode=/Script/MoonAnchorSample.MoonAnchorSampleGameMode",
            engine_ini,
        )
        game_ini = (SAMPLE / "Config" / "DefaultGame.ini").read_text(encoding="utf-8")
        self.assertIn('+DirectoriesToAlwaysStageAsUFS=(Path="MoonAnchor")', game_ini)

    def test_local_controller_owns_the_view(self):
        source = SAMPLE / "Source" / "MoonAnchorSample"
        controller = (source / "MoonAnchorSamplePlayerController.cpp").read_text(encoding="utf-8")
        self.assertIn("IsLocalController()", controller)
        self.assertIn("GetLocalPlayer()", controller)
        self.assertIn("ReceivedPlayer", controller)
        self.assertIn("AddViewportWidgetForPlayer", controller)
        self.assertIn("RemoveViewportWidgetForPlayer", controller)
        self.assertIn("bAutoManageActiveCameraTarget = false", controller)
        self.assertIn("ViewCamera->Destroy()", controller)

        game_mode = (source / "MoonAnchorSampleGameMode.cpp").read_text(encoding="utf-8")
        self.assertNotIn("AddViewportWidgetContent", game_mode)
        self.assertNotIn("ScrollByLines", game_mode)

        view = (source / "MoonAnchorTextView.cpp").read_text(encoding="utf-8")
        self.assertIn("RemoveIsolatedText", view)
        self.assertIn("SplitTrailingBidiSequence", view)

    def test_portable_core_tests_compile_and_pass(self):
        compiler = next(
            (shutil.which(name) for name in ("g++", "clang++") if shutil.which(name)),
            None,
        )
        if compiler is None:
            self.skipTest("no portable C++ compiler (g++ or clang++) is available")

        module = SAMPLE / "Source" / "MoonAnchorSample"
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            output = Path(temp) / ("ManifestCoreTests" + (".exe" if os.name == "nt" else ""))
            compile_result = subprocess.run(
                [
                    compiler,
                    "-std=c++17",
                    "-Wall",
                    "-Wextra",
                    "-pedantic",
                    "-I",
                    str(module),
                    str(SAMPLE / "Tests" / "ManifestCoreTests.cpp"),
                    str(module / "MoonAnchorManifestCore.cpp"),
                    "-o",
                    str(output),
                ],
                capture_output=True,
                text=True,
                timeout=180,
            )
            self.assertEqual(compile_result.returncode, 0, compile_result.stderr)
            run_result = subprocess.run(
                [str(output)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(run_result.returncode, 0, run_result.stdout + run_result.stderr)
            self.assertIn("0 failure(s)", run_result.stdout)


if __name__ == "__main__":
    unittest.main()
