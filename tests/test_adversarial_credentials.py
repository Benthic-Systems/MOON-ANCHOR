"""Reproducible adversarial credential confidentiality verification.

Run directly for an independent check:
    python -B tests/repro_adversarial_credentials.py

The same assertions are also executed as part of unittest discovery via
AdversarialCredentialTests. Synthetic credentials below are deliberately
obvious and contain no real secrets.
"""
from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import moonanchor.doctor as doctor_module


SYNTHETIC_SECRETS = (
    "P@ssw0rd",
    "P%40ssw0rd",
    "synthetic-secret",
    "nested-tok-9981",
    "mongo-pwd-7742",
    "postgres-user-42",
    "root-secret-5566",
    "exc-secret-3124",
    "buried-token-8899",
    "BURIED-SECRET-70000",
    "BURIED-SECRET-200000",
)
LONG_SECRETS = ("L" * 70000, "S" * 120000)


def build_hostile_environment(*, long_secret_length: int = 0) -> dict[str, str]:
    """Construct hostile environment values covering every required vector."""
    env = {
        # URL-encoded username and password.
        "APP_URL": "https://postgres-user-42:P%40ssw0rd@db.internal:5432/app",
        # Nested URL-encoded token behind a benign outer parameter name.
        "REDIRECT": "https://portal.example/next?target=https%3A%2F%2Fapi.example%2Fcallback%3Ftoken%3Dnested-tok-9981",
        # PostgreSQL connection string with query parameter credential.
        "DATABASE_URL": "postgresql://app:P@ssw0rd@db.internal:5432/game?password=synthetic-secret&sslmode=require",
        # MongoDB connection string.
        "MONGODB_URI": "mongodb://app:mongo-pwd-7742@mongo.internal:27017/game?authSource=admin",
        # Arbitrary credential-bearing env variable.
        "CUSTOM_SERVICE_CREDENTIAL": "bearer exc-secret-3124",
        # Long padding pushes a credential beyond _MAX_CREDENTIAL_SCAN.
        "BURIED_CONFIG": ("A" * 70000) + "&password=BURIED-SECRET-70000",
        "BURIED_CONFIG_2": ("B" * 200000) + "?token=BURIED-SECRET-200000&x=1",
        "MOONANCHOR_RECORD_PAK_KEY": "not-a-real-key-P%40ssw0rd",
        "MOONANCHOR_REPAK": "C:\\users\\root-secret-5566\\bin\\repak.exe",
    }
    if long_secret_length:
        env["LONG_CREDENTIAL"] = (
            ("Q" * long_secret_length) + ":buried-token-8899"
        )
    return env


def build_report_text(env: dict[str, str]) -> tuple[str, str, str]:
    """Return (rendered, json, asdict_repr) of a sealed fake DoctorReport."""
    policy = doctor_module._RedactionPolicy(env)
    assert policy.safe, "hostile environment must not fail open"
    ctx = doctor_module._DoctorContext(
        env=env,
        platform="linux",
        game_root=None,
        cache_root=Path("."),
        state_dir=None,
        state_error=None,
        repak=None,
        repak_error=None,
        processes=None,
        policy=policy,
    )
    root = doctor_module._seal_root(
        os.path.join("C:\\users", "root-secret-5566", "game"), ctx
    )
    detail = "; ".join(env.values()) + " root=C:\\users\\root-secret-5566\\game"
    checks = [
        doctor_module._seal_check(
            doctor_module.DiagnosticCheck(
                doctor_module.CATEGORY_INSTALLATION,
                "Exception detail",
                doctor_module.STATUS_FAILED,
                f"failed: {detail}",
                doctor_module.IMPACT_REQUIRED,
            ),
            ctx,
        )
    ]
    report = doctor_module.DoctorReport(root=root, checks=tuple(checks))
    rendered = report.render()
    serialized = json.dumps(asdict(report), default=str)
    return rendered, serialized, str(asdict(report))


def run_reproduction() -> dict[str, float]:
    """Execute every vector; raise AssertionError on any leak; return timings."""
    timings: dict[str, float] = {}
    for length in (0, 70000, 120000):
        env = build_hostile_environment(long_secret_length=length)
        t0 = time.perf_counter()
        rendered, serialized, asdict_repr = build_report_text(env)
        timings[f"secret_{length}"] = time.perf_counter() - t0
        outputs = (rendered, serialized, asdict_repr)
        secrets = list(SYNTHETIC_SECRETS)
        if length:
            secrets.append("Q" * length)
            secrets.append("buried-token-8899")
        for secret in secrets:
            for index, output in enumerate(outputs):
                if secret in output:
                    raise AssertionError(
                        f"leak: {secret[:40]!r} in output {index} (length={length})"
                    )
        # Whitespace and newlines inserted anywhere in a long secret.
        long_secret = "Z" * 70000
        spaced = "\n ".join(long_secret[i:i + 7] for i in range(0, len(long_secret), 7))
        hostile = dict(env, LONG_SPACED=spaced)
        policy = doctor_module._RedactionPolicy(hostile)
        redacted = policy.redact("detail: " + spaced + " trailing")
        assert long_secret not in redacted
        assert "trailing" in redacted
    # Hostile non-string environment mapping must fail closed.
    class HostileMapping:
        def items(self):
            yield ("KEY", 12345)
    policy = doctor_module._RedactionPolicy(HostileMapping())
    assert not policy.safe
    assert policy.redact("anything") == doctor_module._REDACTED_DETAIL
    return timings


class AdversarialCredentialTests(unittest.TestCase):
    def test_all_vectors_are_redacted_in_rendered_json_and_asdict(self):
        timings = run_reproduction()
        for label, elapsed in timings.items():
            self.assertLess(elapsed, 2.0, f"{label} took {elapsed:.3f}s")

    def test_extraction_beyond_max_credential_scan(self):
        env = build_hostile_environment()
        policy = doctor_module._RedactionPolicy(env)
        for secret in ("BURIED-SECRET-70000", "BURIED-SECRET-200000"):
            self.assertNotIn(secret, policy.redact(f"failed with {secret}"))

    def test_long_secrets_and_whitespace(self):
        for length in (65537, 70000, 120000):
            with self.subTest(length=length):
                secret = "K" * length
                spaced = " \n".join(
                    secret[i:i + 13] for i in range(0, len(secret), 13)
                )
                policy = doctor_module._RedactionPolicy({"LONG": spaced})
                out = policy.redact("error: " + spaced + " end")
                self.assertNotIn(secret, out)
                self.assertIn("end", out)

    def test_hostile_mapping_fails_closed(self):
        class BadEnv:
            def items(self):
                yield (object(), "value")
        policy = doctor_module._RedactionPolicy(BadEnv())
        self.assertFalse(policy.safe)
        self.assertEqual(policy.redact("secret"), doctor_module._REDACTED_DETAIL)

    def test_structural_fields_remain_valid(self):
        env = build_hostile_environment()
        rendered, serialized, _ = build_report_text(env)
        data = json.loads(serialized)
        self.assertEqual(data["checks"][0]["category"], doctor_module.CATEGORY_INSTALLATION)
        self.assertEqual(data["checks"][0]["status"], doctor_module.STATUS_FAILED)
        self.assertEqual(data["checks"][0]["impact"], doctor_module.IMPACT_REQUIRED)
        self.assertIn("[FAIL]", rendered)
