# bomi

[![CI](https://github.com/somebox/bomi/actions/workflows/ci.yml/badge.svg)](https://github.com/somebox/bomi/actions/workflows/ci.yml)

<img src="site/assets/logo.png" alt="bomi logo" width="120" align="right">

**Bill of Materials Integration** — applying DevOps-style tooling to electronics projects.

`bomi` is a Python CLI for researching JLCPCB/LCSC parts and keeping a per-project BOM in version control. It caches part data in a shared local SQLite database and stores project selections in `.bomi/project.yaml`.

AI agents (Claude Code, Cursor, GitHub Copilot, etc.) can drive it directly — searching the catalog, comparing parts, updating the BOM, and pulling datasheet analysis without touching a browser. After a lot of iteration and many PCBs made, bomi proved to be a significant time saver: easier to track decisions, catch stock issues early, and keep BOM costs under control across revisions.

bomi is the BOM step of [pcb-kit](https://github.com/somebox/pcb-kit), a KiCad workflow kit with agent skills and scripts from schematic to fab order (see [Using bomi with pcb-kit](#using-bomi-with-pcb-kit)). It also works on its own, with KiCad or any other EDA tool.

**[somebox.github.io/bomi](https://somebox.github.io/bomi)** — demos, examples, and getting-started guide

## Requirements

- Python `3.11+`
- [`uv`](https://docs.astral.sh/uv/) for install and development
- Network access for live catalog search
- An OpenRouter API key only if you want datasheet analysis or summaries

## Install

Install a released version as the `bomi` command:

```bash
uv tool install git+https://github.com/somebox/bomi.git@v1.1.0
bomi --version
```

Or from a clone, to follow `master` or work on the code:

```bash
git clone https://github.com/somebox/bomi.git
cd bomi

# Install the CLI globally as `bomi` (editable: picks up changes to the clone)
uv tool install -e .

# Or, to work on the repo
uv sync
```

What changed in each version is in [CHANGELOG.md](CHANGELOG.md).

> **Note for asdf users:** `uv tool install` installs into uv's own tool environment, which may not be on `PATH` under all asdf-managed Python shims. If you get "No preset version installed for command bomi", run directly with:
>
> ```bash
> uv run --directory /path/to/bomi bomi <command>
> ```
>
> Set `BOMI_PROJECT` (see [Project Resolution](#project-resolution)) to avoid needing `--project` on every command.

## Configuration

Global config lives here:

- macOS: `~/Library/Application Support/bomi/config.yaml`
- Linux: `$XDG_DATA_HOME/bomi/config.yaml` (by default `~/.local/share/bomi/config.yaml`)

Minimal config (see `config.yaml.example` in the repo for every key):

```yaml
openrouter_api_key: sk-or-v1-...
# low_stock_threshold: 5000   # warn about parts with less stock than this (default 1000)
```

Environment variables override config values (`BOMI_<KEY>`):

```bash
export BOMI_OPENROUTER_API_KEY=sk-or-v1-...
export BOMI_LOW_STOCK_THRESHOLD=5000
```

The shared cache database is stored alongside the config as `parts.db`.

## First Use

```bash
# 0. Sync the category tree (one-time, cached for 24h)
bomi sync

# 1. Search the live catalog
bomi search "10k 0402 resistor"

# 2. Cache one or more exact parts
bomi fetch C8287 C25900

# 3. Query the local cache offline
bomi query --package 0402 --basic-only --attr "Resistance >= 10k"

# 4. Inspect or compare parts
bomi info C8287
bomi compare C8287 C25900

# 5. Analyze a part's datasheet with OpenRouter (default prompt covers key specs)
bomi analyze C347356
```

`info`, `compare`, `analyze`, and `datasheet` work from the local cache, and fetch a part from JLCPCB first if it is not cached yet.

## Project Workflow

Projects store their BOM in `.bomi/project.yaml`, which is meant to be committed with the rest of the design files.

```bash
cd my-pcb-project
bomi init --name "my-board" --description "Motor driver board"

# Add parts to the BOM (fetches from catalog if not already cached)
bomi select C8287 --ref R1-R2 --qty 2 --notes "10k pull-ups"
bomi select C1525 --ref C1 --qty 1 --notes "100nF bypass"
bomi select C1525 --ref C2 --qty 1 --notes "100nF bypass"

# Review the BOM
bomi list
bomi list --format json
bomi list --format csv
bomi list --check          # refresh stock and prices, flag parts JLCPCB no longer returns
bomi info R2               # the part at a designator, also inside a range

# Project summary: part types (Basic/Preferred/Extended), cost, data age, warnings
bomi status
bomi status --format json

# Edit selections (whole entries: R1-R2, not R2)
bomi relabel C2 C3
bomi deselect C3
```

`bomi init`:

- creates `.bomi/project.yaml` (the name defaults to the folder's name; `--datasheet-dir` sets where `bomi datasheet` writes for this project)
- appends datasheet PDF ignore rules to the `.gitignore` at the root of the git repository (or of the project, when it is not in one)

### Importing from KiCad

If your KiCad symbols already carry LCSC numbers (a field named `LCSC`, `LCSC Part #`, `JLCPCB Part #`, ...), import them instead of selecting parts one by one:

```bash
cd my-pcb-project
bomi init --name "my-board"
bomi import kicad hardware/my-board.kicad_pro --dry-run   # preview
bomi import kicad hardware/my-board.kicad_pro             # write .bomi/project.yaml, fetch parts
bomi status                                               # cost estimate + stock warnings
```

- Schematics and projects are exported with `kicad-cli` (KiCad 7+). bomi finds it on `PATH`, at the standard install location, or via `--kicad-cli` / `BOMI_KICAD_CLI`. A BOM CSV exported from KiCad works without KiCad installed.
- Components sharing an LCSC number become one entry per contiguous reference range (`R211-R218`, `D1-D384`), with the KiCad value stored as the entry's `value`.
- Re-running is safe: unchanged entries stay as they are, changed parts and values are updated in place (your notes and alternatives kept), and overlapping hand-made entries are reported as conflicts. `--replace` makes the BOM exactly match KiCad.
- Components without an LCSC number, DNP parts, and designators bomi cannot store are listed in the summary. `--include-missing` tracks the missing ones as TBD entries; `--field NAME` picks a specific symbol field.
- The project is found as usual, or else from the source file's folder upwards, so `bomi import kicad boards/main/main.kicad_sch` works from a repository root.
- bomi 1.0 kept the KiCad value in `notes`. The first import with 1.1 moves it to `value`, and lists notes that differ from the current value under "Check notes", since they may hold an old value.

### Project Resolution

Project context is resolved in this order:

1. `--project <path>`
2. `BOMI_PROJECT` env var
3. walking up from the current directory to find `.bomi/project.yaml`

If you're running `bomi` from outside the project directory (e.g. via `uv run --directory`), set `BOMI_PROJECT` so project commands work without `--project` on every call:

```bash
export BOMI_PROJECT=/path/to/my-pcb-project
```

## Using bomi with pcb-kit

[pcb-kit](https://github.com/somebox/pcb-kit) is a shared engine for KiCad hardware projects: checks, release files, JLC fab output and agent skills. It leaves part research and the BOM to bomi:

- `pcbkit new` runs `bomi init` in each board's folder, so a pcb-kit repository has one bomi project per board in `boards/<board>/.bomi/`.
- Its `bom-cost` skill keeps the BOM in step with the schematic (`bomi import kicad <board>.kicad_sch --replace`), refreshes it before an order (`bomi list --check`), and uses `info`, `compare`, `status` and `datasheet --summary` to choose parts and write the board's `BOM.md`.
- Datasheets go to `docs/datasheets/` at the repository root. A board initialized with `bomi init --datasheet-dir ../../docs/datasheets` sends them there without `-o`.

Run bomi from the board's folder, or pass `--project boards/<board>`. pcb-kit's install notes name the bomi release it was tested with.

## Commands

### Research commands

| Command | Notes |
|---------|-------|
| `sync` | Fetch and cache JLCPCB category tree (skips if <24h old, `--force` to refresh) |
| `categories [query]` | List cached categories, optionally filtered by name |
| `search <keyword>` | Live JLCPCB search, results are cached locally. `--category` filters server-side |
| `fetch <codes>...` | Cache exact LCSC codes |
| `query [keyword]` | Search the local cache only. `--category` filters by category |
| `info <designator-or-code>` | Show one part by project designator (for example `R1`, or `R5` inside `R3-R6`) or LCSC code |
| `compare <codes>...` | Compare parts side by side |
| `analyze <code>` | Analyze one part's datasheet with OpenRouter |
| `datasheet <codes>...` | Download PDFs and optionally generate markdown summaries; exits 1 if any part fails |
| `db stats` | Show cache statistics |
| `db clear` | Clear the local cache (`--yes` skips the prompt) |
| `about` | Show the version, credits and source link (`bomi --version` prints just the version) |

### Project commands

| Command | Notes |
|---------|-------|
| `init` | Create `.bomi/project.yaml` in the current directory |
| `select <code> --ref REF` | Add a BOM entry, fetching the part if needed |
| `deselect <ref>` | Remove a BOM entry by reference |
| `relabel <old> <new>` | Rename a BOM entry reference |
| `list` | Show the BOM with cached part data (`bom` is an alias); `--check` refreshes it first |
| `status` | Show project summary: part types, cost estimate, data age and warnings |
| `import kicad <source>` | Import LCSC selections from a KiCad `.kicad_sch`/`.kicad_pro` or BOM `.csv` |

## Output Formats

Most research commands support `--format table|json|csv|markdown`.

Commands that currently support `--format`:

- `search`, `fetch`, `query`, `info`, `compare`, `analyze`, `db stats`
- `list` (and its alias `bom`)
- `status` and `import kicad` (`table` or `json` only)

Most JSON output uses this envelope:

```json
{
  "status": "ok",
  "command": "search",
  "count": 5,
  "results": []
}
```

`list --format json` and `bom --format json` both return `{ "status": "ok", "command": "list", "count": N, "data": [...] }` (`"command": "bom"` for the alias). Each row holds the selection (`ref`, `lcsc`, `quantity`, `value`, `notes`, `warnings`) and the cached part data (`mfr_part`, `manufacturer`, `description`, `package`, `type`, `stock`, `price`, `prices`, `fetched_at`).

`type` is JLC's assembly class: `Basic`, `Preferred` (a Preferred Extended part) or `Extended`. Tables abbreviate it to `Basic`/`Pref`/`Ext`. Stock and prices are as cached; `fetched_at` says when.

## Attribute Filters

Filter syntax:

```bash
--attr "AttributeName operator value"
```

Supported operators: `>=`, `<=`, `>`, `<`, `=`, and `!=` (mainly for non-numeric attribute values).

Values support SI prefixes such as `10k`, `100n`, and `4.7u`. Non-numeric values use string matching with `=` or `!=`.

Examples:

```bash
bomi search "0402 resistor" --attr "Resistance >= 10k"
bomi query --category "Chip Resistor" --attr "Resistance = 36k"
bomi query --attr "Capacitance <= 100n"
bomi search "RGB LED" --attr "Forward Current >= 100mA"
bomi query --category "Slide Switches" --attr "Circuit = SP3T"
```

### `search` vs `query` filters

For **package**, **minimum stock**, **maximum price** (qty-1 tier), and **`--attr`** filters, the same rules are applied after a live `search` (in-memory, on normalized parts) and inside the local `query` path (SQL). The **`--basic-only`** and **`--preferred-only`** flags apply on the JLCPCB API for `search` only; they are enforced in SQL for `query` but are not re-applied locally after a `search`. **`--category`** for `search` resolves to an exact synced subcategory name for the API; for `query` it is a substring match on cached `parts.category`.

## Data Locations

| What | Location |
|------|----------|
| Global config | `~/Library/Application Support/bomi/config.yaml` on macOS, `$XDG_DATA_HOME/bomi/config.yaml` (default `~/.local/share/bomi/`) on Linux |
| Shared cache database | `parts.db` in the same global data directory |
| Project BOM | `.bomi/project.yaml` inside a PCB project |
| Optional project docs | `docs/` inside your project |

## Project Structure

```text
src/bomi/
  api.py         HTTP client for JLCPCB search and detail endpoints
  analysis.py    datasheet download and OpenRouter analysis
  categories.py  category validation (query) and API name resolution (search)
  cli.py         Click command definitions and output orchestration
  config.py      config and path handling
  db.py          SQLite schema and persistence (Database supports `with ... as db`)
  filters.py     shared package/stock/price/--attr rules for search vs query
  kicad.py       KiCad BOM import (kicad-cli export, CSV parsing, ref grouping)
  models.py      Part, PriceTier, Attribute and Analysis dataclasses (Part.jlc_type)
  normalize.py   API response normalization
  output.py      table/json/csv/markdown formatters and BOM views for list/bom
  project.py     project file and BOM handling, designator lookup, import planning
  refs.py        reference designators and ranges (parse, overlap, expand, compress)
  scrape.py      category tree scraper for JLCPCB
  search.py      local cache query helpers
  units.py       SI value parsing and --attr expressions
```

## Website and demo assets

The static site under `site/` includes terminal demos in `site/presentation/`. To regenerate casts and copy the Reveal deck after editing `demo/generator/scenes.yaml` or `demo/presentation/index.html`:

```bash
python build_site.py
```

Then commit the updated `site/presentation/` files. GitHub Pages only publishes what is in the repo; it does not run this script. Details: `demo/README.md`.

`site/guide.html` and `site/examples.html` are hand-written HTML versions of `docs/bomi-guide.md` and `docs/examples.md`: change them together. Pushing to `master` deploys the site, with the version from `pyproject.toml` in the footer.

## Documentation

- `docs/bomi-guide.md`: short agent-oriented usage guide (also at [somebox.github.io/bomi/guide.html](https://somebox.github.io/bomi/guide.html))
- `docs/features.md`: backlog / future-feature ideas (not a roadmap)
- `docs/examples.md`: command examples
- `docs/bomi-api-internals.md`: current API notes and implementation boundaries
- `docs/sqlite-database-guide.md`: local cache schema and query examples

## Development

```bash
uv sync
uv run pytest -v
```

## Releases

Versions follow [semver](https://semver.org/). A change that users or agents would notice gets a line under `## [Unreleased]` in [CHANGELOG.md](CHANGELOG.md), in the same PR. To release:

1. On a branch, set `version` in `pyproject.toml`, run `uv lock`, rename `[Unreleased]` to `[X.Y.Z] - YYYY-MM-DD` (with a fresh empty `[Unreleased]` above it), update the version in the Install section above, and open a PR titled `release: X.Y.Z`.
2. After it merges: `git switch master && git pull`, then `git tag -a vX.Y.Z -m "bomi X.Y.Z"` and `git push origin vX.Y.Z`.
3. `.github/workflows/release.yml` checks the tag against `pyproject.toml` and publishes the GitHub release with that version's CHANGELOG section.

## Contributing

PRs are welcome. A good starting point is:

1. run `uv sync`
2. read `README.md` and the docs linked above
3. run `uv run pytest -v`
4. keep behavior changes reflected in the docs, the site pages and `CHANGELOG.md` (see [CONTRIBUTING.md](CONTRIBUTING.md))
