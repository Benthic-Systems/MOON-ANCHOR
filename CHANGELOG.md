# Changelog

All notable changes to MOON ANCHOR are documented here.

## [0.2.0] - 2026-12-18

### Added
- `moonanchor` framework core package: manifest validation, importer, preview,
  versioned adapter contracts, `AdapterRegistry`, memory asset source, and
  codec round-trip conformance checks.
- Unified CLI: `python -m moonanchor validate|inspect|preview`.
- AP planner: rule-limit enforcement, data-driven filters, CSP, cache-busted
  static build.
- GitHub Pages deployment workflow.

### Changed
- Compatibility shims (`validate.py`, `importer.py`, `preview.py`) now delegate
  to the `moonanchor` package.

## [0.1.0] - 2026-12-18

### Added
- Initial content manifest scaffold, standalone validator/importer/preview.
- Original lantern example.