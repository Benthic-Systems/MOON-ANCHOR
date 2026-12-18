# AP planner roadmap

Ideas for the browser AP planner in this directory. Nothing here is committed
scope; entries are grouped by theme and roughly ordered by value.

## Done

- **Load starter deck into slots** - copy the selected servant's starter deck
  into the card slots, truncated to the bundled hand limit.

## Next

- **Turn-based planning** - support multiple turns with AP regen instead of one
  flat budget.
- **Use the bundled rule limits** - `SameCommandMax` and
  `DeckEditCommandMaxPerCategory` are shown in the rules facts but are not
  enforced by the subset search.
- **Shareable state** - encode parameters in the URL hash, and save/load presets
  in `localStorage`.
- **Starter deck awareness in results** - flag which combinations are legal
  draws from a starter deck.

## UX polish

- **Generate filter options from `card-data.js`** - servant, category, keyword
  and level options are currently hardcoded in the HTML and can drift from the
  data.
- **Slot editing** - remove a slot from a result card, edit costs per slot, drag
  cards from the library.
- **Inline validation** - show per-field errors instead of only the shared
  status line.
- **Ranking** - highlight efficient sets (cards per AP) beyond the current sort
  orders.

## Robustness

- **Content-Security-Policy** meta tag (the page is fully offline).
- **Cache-busting** - hash `card-data.js` in the static build.
- **Visual regression test** - screenshot coverage to complement the DOM tests.
- **Hero mark** - optional anchor glyph if the header should have a mark again.
