# Future features & ideas

This note captures **possible directions** for `bomi`. Nothing here is a roadmap or commitment; it exists so design discussions and “we talked about this once” items have a single place to live.

For what the tool does today, see the [README](../README.md) and [Agent guide](bomi-guide.md).

## Design anchors (from project intent)

- **Components first** — catalog search, BOM state in git, datasheets/analysis; not a full EDA or layout workflow.
- **EDA-agnostic** — works alongside KiCad, Altium, or other flows; project truth stays in `.bomi/project.yaml` under the same folder as the rest of the design.
- **Agent-friendly** — JSON/CSV/markdown, small CLI surface, suitable for automation (terminals, CI, coding agents).

## Under consideration

### Additional manufacturers & distributors

Today the live catalog path is **JLCPCB / LCSC**. Extending to other sources would imply:

- Separate APIs or scrapers, with clear attribution and rate limits.
- A stable notion of **part identity** across vendors (MPN, distributor SKUs, or explicit “same part” links).
- Cache/schema implications: whether `parts.db` stays one table per “provider” or a unified part model with multiple offers.

Open questions: which distributors matter most for your users (prototype vs production), and whether multi-source belongs in core `bomi` vs separate tooling.

### BOM import

**Import** could mean:

- **From EDA** — KiCad is supported via `bomi import kicad` (schematic, project or BOM CSV, LCSC field). Still open: Altium pick-and-place / BOM export, generic CSV with ref, MPN, LCSC, quantity, etc.
- **From spreadsheets** — reconciling designator ↔ LCSC (or MPN) columns into `select`-equivalent rows.

Challenges: mapping columns reliably, handling duplicate refs, merge vs replace semantics for `project.yaml`, and validation (missing LCSC, stale stock) after import.

### Skills (agent packaging)

[GitHub — kicad-happy](https://github.com/aklofas/kicad-happy) packages **Claude Code skills** around KiCad-centric workflows. For `bomi` this now exists in [pcb-kit](https://github.com/somebox/pcb-kit): its `bom-cost` skill drives `bomi` for the BOM step of a KiCad project, and keeps the **CLI the contract**, so the skill stays a thin wrapper rather than a second source of truth.

### What pcb-kit projects still do by hand

A review of the pcb-kit projects (December 2026) found these gaps, roughly in order of payoff:

- **Cost at a build quantity.** `list` and `status` total qty-1 prices for one board. Projects work out 10/50/100-board costs by hand; a `--boards N` option could multiply quantities, pick the right price tier and compare with stock, and could include JLC's attrition (the `lossNumber` the API returns, which bomi drops).
- **Assembly fees.** `status` counts Extended parts, but doesn't estimate JLC's per-part loading fee for Standard or Economic PCBA.
- **Second sources.** Projects keep alternates in a KiCad `LCSC_Alt` field. `import kicad` could read it into the `alternatives` list, which nothing fills today.
- **Hand-fitted parts.** Parts marked "Exclude from BOM" in KiCad (or placed by hand) drop out of bomi; their stock and cost are tracked by hand.
- **One order, several boards.** A repository with several boards merges their BOMs by hand for an order.
- **Designators with letter suffixes** (`J1B`) are rejected by bomi's reference parser.
- **Stock figures.** The search API's `stockCount` can differ from what JLC's part page shows; the API also returns `canPresaleNumber` and other fields bomi drops. Worth checking against the part pages before relying on it for orders.
- **A BOM report** in the sections pcb-kit's `bom-cost` skill writes into `BOM.md` (scope, cost drivers, Extended parts, stock risks), instead of each project writing its own.

## Smaller or maintenance-adjacent ideas

- **Site build** — optional step to assemble shared `<nav>` / footer from one template when the static pages drift.
- **Presentation deck** — extra scenes or slides when new commands deserve a recorded walkthrough (see `demo/` and `build_site.py`).
- **Testing / fixtures** — more golden tests for table/markdown/JSON output as formatters evolve.

## Adding to this list

When you close a discussion with a concrete idea, add a short bullet here with enough context that a future reader knows *what problem* it solves, not just a feature name. Remove or move items to the real README/changelog when they ship.
