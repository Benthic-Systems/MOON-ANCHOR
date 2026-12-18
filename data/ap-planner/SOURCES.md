# MOON ANCHOR AP planner sample data

Paste these lines into the [Card Ledger](../../tools/ap-planner/card-ledger-v2.html) card slots field. Each line is one card name and its AP cost. Each name is listed once. Duplicate slots can be entered separately when planning a hand.

```text
Slash | 1
Flower Storm | 1
Hard Strike | 2
Rosa Shield | 1
```

These four showcase costs match the values extracted from the local demo battle tables.

## Evidence

The [Siliconera showcase report](https://www.siliconera.com/fate-extra-record-stream-highlights-new-card-combat-system/) identifies these four Saber cards at level 1 and reports their costs. Its example hand contains two Slash cards.

The [official battle system page](https://fate-extra-record.typemoon.com/en/system-battle/) explains that Commands use the AP shown on each card.

## Demo battle-table data

The card library in the planner is derived from a local, read-only inspection of selected demo battle tables and their English localization. A minimal public extract is bundled in [`tools/ap-planner/card-data.js`](../../tools/ap-planner/card-data.js): card names, AP costs by level, category/keyword labels, starter decks, and rule constants. Raw tables, source assets, and extraction tooling are not included in this repository.

- **Card counts (all levels / available at level 1):** Saber 46 / 42, Archer 44 / 41, Caster 43 / 41. Each servant library includes the six common cards (Tactical Guard, Instant Guard, Attack Boost, Conserve Mana, Quick Draw, Guard Supply). Guard & Blast appears in all three starter decks: it is part of Saber's own card list and was added to Archer and Caster from the shared starter deck. Some card names (for example Back Attack and Extra Attack) also appear in multiple servants' own lists.
- **Starter decks:** 13 cards each (Saber 12 AP, Archer 14 AP, Caster 13 AP). Every starter-slot card appears in its servant's library.
- **Rules constants:** `HandMax 12`, `DrawNumber 5`, `DeckMax 10`, `SameCommandMax 4`, `DeckEditCommandMaxPerCategory 8`.
- **Level-dependent costs (Caster):** `Flame Wheel` and `Flame's Protection` cost 1 AP at level 1 and 0 AP at level 6; `Curse: Frigid Heaven` costs 1 AP at level 1 and 0 AP from level 2.
- **Limitations:** this is a subset-sum planner over entered card slots. Stage-specific AP rules (such as per-turn budgets), combo effects, and cost-changing status effects are not modeled.
