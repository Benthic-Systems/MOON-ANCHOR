"""Standalone independent reproduction of adversarial credential checks."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.test_adversarial_credentials import run_reproduction

if __name__ == "__main__":
    timings = run_reproduction()
    print("PASS: no synthetic credential appeared in rendered, JSON or asdict output")
    for label, elapsed in sorted(timings.items()):
        print(f"  {label}: {elapsed:.4f}s")
