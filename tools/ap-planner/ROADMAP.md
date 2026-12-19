# AP planner roadmap

Ideas for the browser AP planner in this directory. Nothing here is committed
scope; entries are grouped by theme and roughly ordered by value.

## Done

- **Load starter deck into slots** - copy the selected servant's starter deck
  into the card slots, truncated to the bundled hand limit.
- **Use the bundled rule limits** - the subset search enforces
  `SameCommandMax` per command and `DeckEditCommandMaxPerCategory` per category.
- **Filter options from card data** - servant, level, category and keyword
  options now come from `card-data.js` instead of hardcoded HTML.
- **Content-Security-Policy** - restrictive CSP meta tag that still allows the
  local data script when the page is opened from disk.
- **Cache-busted data file** - the static build emits `card-data.<hash>.js` and
  rewrites the page reference.
- **Turn-based planning** - AP refreshes each turn without carryover; a set is
  listed only if its cards pack into the requested turns, with one schedule
  shown per result.
- **Shareable state** - the URL hash encodes the current parameters, and named
  plans can be saved, loaded and deleted in `localStorage`.
- **Starter deck awareness in results** - combinations that are legal draws
  from the selected servant's starter deck are flagged in the ledger.
- **Slot editing** - remove a slot from a result card, edit its cost inline, or
  drag a card from the library into the card slots.
- **Ranking** - a "Best cards per AP first" sort orders sets by cards per AP,
  with zero-cost sets first.
- **Bundled card icons** - original category SVGs under `icons/` are committed
  and shown in the library by default, so no local game assets are required.
- **Inline validation** - numeric fields and card slots report errors next to
  the field instead of only in the shared status line.
- **Visual regression test** - `visual-regression.cjs` hashes viewport
  screenshots at 360/768/1440 against committed baselines and skips when no
  browser is installed.

## Robustness

- **Hero mark** - optional anchor glyph if the header should have a mark again.
