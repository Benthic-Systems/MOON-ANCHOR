# Security policy

## Reporting a vulnerability

Please report security issues privately via GitHub's "Report a vulnerability"
feature rather than opening a public issue. Include reproduction steps and
affected versions.

## Scope

- The core validator/importer/preview must never execute mod content.
- Reverse-engineering tooling under `tools/re/` is read-only with respect to
  game files.
- Encryption keys, extracted game assets, and decompiled scripts must never be
  committed. See `FRAMEWORK.md`.
- Exception: the AP planner bundles derived card icon PNGs under
  `tools/ap-planner/images/` (mapped by `card-icons.js`) for local display.
  These are the only committed game-derived assets.

## Out of scope

- Vulnerabilities in third-party game binaries or the Fate/EXTRA Record demo
  itself. Report those to the publisher.