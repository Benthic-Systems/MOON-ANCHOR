# MOON ANCHOR AP data extraction status

A local, read-only inspection of selected Fate/EXTRA Record demo battle tables and their English localization was performed to build the planner's card reference. The game was not launched, and no game files were modified.

Minimal derived planner data (card names, AP costs by level, category/keyword labels, starter decks, and rule constants) is bundled in [`tools/ap-planner/card-data.js`](../../tools/ap-planner/card-data.js). See [SOURCES.md](SOURCES.md) for the public showcase evidence and data summary.

Raw tables, source assets, and extraction tooling are not included in this repository.

## Planned / non-goals

- The planner remains a local subset-sum ledger over entered card slots; stage-specific AP rules, combo effects, and cost-changing status effects are not modeled.
- Additional card data or mechanics will only be added with an authorized, public-safe source.
