# bomi — Agent Guide

Use `bomi` for JLCPCB/LCSC part research and project BOM updates. Prefer it over manual website searches when you want repeatable, local-cache-backed results.

> This guide is also available at [somebox.github.io/bomi/guide.html](https://somebox.github.io/bomi/guide.html).

In practice, `bomi` is used inside a hardware project folder: `.bomi/project.yaml` stores the project BOM selections, `bomi list`/`status` generate BOM views from that file, and `bomi datasheet` can write PDFs plus markdown summaries into a docs folder such as `docs/datasheets/`. Part and category data are cached locally, so agents can `fetch`, `search`, `query`, `info`, and `compare` parts without repeated browser work. Datasheet analysis and markdown summaries require `openrouter_api_key` in the global config file (`~/Library/Application Support/bomi/config.yaml` on macOS, `$XDG_DATA_HOME/bomi/config.yaml` on Linux, by default `~/.local/share/bomi/config.yaml`). `bomi --version` prints the installed version.

## Quick Rules

- `sync` fetches the JLCPCB category tree and caches it locally (skips if <24h old).
- `search` is live and also updates the local cache. Use `--category` to filter by category (requires `sync` first); the CLI resolves that to an exact API subcategory name. `query --category` uses a substring match on cached `parts.category` instead.
- `query` is local-cache only — fast and offline.
- `--package`, `--min-stock`, `--max-price`, and `--attr` share the same rules between `search` (applied after results are normalized) and `query` (SQL). `--basic-only` / `--preferred-only` are enforced on the API for `search` and in SQL for `query`, but are not re-checked locally after a `search`.
- `info`, `compare`, `analyze`, `datasheet` and `select` fetch a part from JLCPCB first if it is not in the local cache yet.
- `info` takes an LCSC code or a designator from the project, including one inside a range (`info U604` finds `U603-U606`).
- `select`, `list`/`bom`, `status`, `deselect`, and `relabel` need project context (a `.bomi/project.yaml` in the tree). `deselect` and `relabel` act on whole entries: use `R9-R20`, not `R12`.
- `fetch --all` and `datasheet --all` use selected parts from the active project BOM.
- `import kicad` needs a project; if none is found from the current directory, it looks in the source file's folder and its parents. It reads LCSC numbers from KiCad symbol fields, groups refs into ranges, stores the KiCad value with each entry, and merges into the BOM. Preview with `--dry-run`; `--format json` gives a machine-readable change report.
- Stock and prices come from the local cache. `list --check` refreshes them and flags parts JLCPCB no longer returns; `info`, `status` and JSON output show when each part was fetched.
- `status --format json` gives the project summary as JSON. `list --format json` (and `bom --format json`) puts its rows under `data` instead of `results`.
- Parts are typed Basic, Preferred or Extended, as JLC classes them for assembly.

## Quick Reference

| Command | Purpose |
|---------|---------|
| `bomi sync` | Fetch and cache JLCPCB category tree |
| `bomi categories` | List cached categories |
| `bomi categories "filter"` | Filter categories by name |
| `bomi search "keyword"` | Search the live JLCPCB catalog |
| `bomi search "keyword" --category "name"` | Search within a specific category |
| `bomi fetch CXXXXX` | Cache a specific part by LCSC code |
| `bomi fetch --all` | Cache all selected LCSC parts from the active project BOM |
| `bomi query "keyword"` | Search the local cache only |
| `bomi query --category "name"` | Filter local cache by category |
| `bomi info R1` | Show full details for the part selected at a designator (also inside a range) |
| `bomi info CXXXXX` | Show full details for one part by LCSC code |
| `bomi compare CXXXXX CYYYYY` | Compare parts side-by-side |
| `bomi analyze CXXXXX` | Analyze a part's datasheet with OpenRouter |
| `bomi datasheet CXXXXX --pdf --summary -o dir/` | Download PDF and write a markdown summary |
| `bomi datasheet --all --pdf --summary` | Process datasheets for all selected LCSC parts in the active project |
| `bomi init` | Create `.bomi/project.yaml` in the current directory (name defaults to the folder's) |
| `bomi select CXXXXX --ref U1` | Add a BOM entry (fetches if not cached) |
| `bomi deselect U1` | Remove a BOM entry by reference |
| `bomi relabel R1 R3` | Rename a BOM reference |
| `bomi list` | Show the full BOM with pricing and stock (`bom` is an alias) |
| `bomi list --check` | Refresh BOM stock and pricing from live catalog, flag parts JLCPCB no longer returns |
| `bomi list --format json` | Export BOM as JSON |
| `bomi status` | Show project summary: part types, cost estimate, data age and warnings |
| `bomi status --format json` | The same summary as JSON |
| `bomi import kicad board.kicad_pro` | Import LCSC selections from a KiCad project (or `.kicad_sch` / BOM `.csv`) |
| `bomi import kicad board.kicad_pro --dry-run --format json` | Preview the import as a JSON change report |
| `bomi db stats` | Show local cache statistics |

## Common Flows

### Sync categories and search

```bash
bomi sync
bomi categories mosfet
bomi search "N-Channel" --category "MOSFETs"
```

### Search and inspect

```bash
bomi search "buck converter 3.3V"
bomi fetch C9865
bomi info C9865
bomi info U3
bomi compare C9865 C28023
```

### Filter by attributes

```bash
bomi search "0402 resistor" --attr "Resistance >= 10k"
bomi search "MOSFET SOT-23" --attr "Drain Source Voltage (Vdss) >= 30"
bomi query --category "Chip Resistor" --basic-only --attr "Resistance >= 10k"
bomi query --basic-only --attr "Capacitance <= 100n"
```

Attribute operators: `>=` `<=` `>` `<` `=` `!=` (non-numeric / string attributes).
Values support SI prefixes: `10k`, `100n`, `4.7u`.
Non-numeric values use exact string matching with `=`: `"Circuit = SP3T"`.
Multiple `--attr` flags are ANDed together.

### Work in a project

```bash
cd my-project
bomi init --name "My Board" --description "Description here"

bomi select C9865 --ref U3 --qty 1 --notes "3.3V buck, chosen for low quiescent current"
bomi select C8678 --ref D3 --qty 1 --notes "catch diode"

bomi list
bomi list --check
bomi status
```

### Import a KiCad BOM

When the schematic already has LCSC numbers in a symbol field, import them and let `bomi` check stock and cost:

```bash
bomi init --name "My Board"
bomi import kicad hardware/board.kicad_pro --dry-run   # added / updated / conflicts / missing LCSC
bomi import kicad hardware/board.kicad_pro
bomi status
```

Re-run after schematic changes; it only updates what changed. The part, quantity and KiCad value follow the schematic; notes you wrote stay. Use `--replace` when KiCad should fully define the BOM, `--include-missing` to track parts without an LCSC number as TBD, and `--field` if the LCSC field has an unusual name.

BOMs imported before bomi 1.1 kept the KiCad value in the notes. The first import with 1.1 moves it to `value`; where the notes differ from the current KiCad value (for example after a part change), it keeps them and lists them under "Check notes", since they may hold an old value.

### Work with datasheets

```bash
bomi fetch C9865
bomi analyze C9865
bomi analyze C9865 --prompt "What is the enable pin threshold voltage?"
bomi fetch --all --force
bomi datasheet --all --pdf --summary --force -o docs/datasheets/
bomi datasheet C9865 --pdf --summary -o docs/datasheets/
```

The `analyze` command sends the datasheet PDF to OpenRouter and returns structured markdown covering key specs, pin descriptions, application circuit values, and design notes. Pass `--prompt` only when you need something specific beyond that. Requires an OpenRouter API key in config.

The `datasheet` command writes files to disk: a PDF and (with `--summary`) a `.md` alongside it. The markdown summary is useful as context for subsequent agent queries. It writes to `-o`, else the project's `datasheet_dir` (set with `bomi init --datasheet-dir`), else the `datasheet_output_dir` config, else `docs/datasheets` in the project, else the current directory. It exits with status 1 if any part could not be downloaded or summarized.

For LCSC parts, bomi tries these addresses in order until one returns a PDF, with plain HTTP and no browser:

1. The datasheet URL cached from JLC (`dataManualUrl`, a `www.lcsc.com/datasheet/...C<code>.pdf` page).
2. `https://wmsc.lcsc.com/wmsc/upload/file/pdf/v2/<code>.pdf`. For many parts this now returns a short script that redirects to the next address.
3. `https://datasheet.lcsc.com/datasheet/pdf/<hash>.pdf?productCode=<code>`, sent with a browser User-Agent and a `www.lcsc.com` Referer. The hash is read from the pages above, or else from the viewer page `https://www.lcsc.com/datasheet/<code>.pdf`.

If none of them gives a PDF, the command prints the datasheet URL to download by hand.

## Output Notes

Most research commands and `list` support `--format table|json|csv|markdown`; `status` and `import kicad` support `table|json`. JSON uses this envelope:

```json
{
  "status": "ok",
  "command": "search",
  "count": 1,
  "results": []
}
```

`list --format json` (and `bom --format json`) is different — it uses `data` instead of `results`. Each row has the selection (`ref`, `lcsc`, `quantity`, `value`, `notes`, `warnings`) and, when the part is cached, `mfr_part`, `manufacturer`, `description`, `package`, `type`, `stock`, `price` (qty 1), `prices` and `fetched_at`:

```json
{
  "status": "ok",
  "command": "list",
  "count": 1,
  "data": [
    {
      "ref": "R1-R3",
      "lcsc": "C25744",
      "quantity": 3,
      "value": "10k",
      "notes": "",
      "warnings": [],
      "type": "Basic",
      "stock": 35925697,
      "price": 0.0015,
      "fetched_at": "2026-12-08T10:12:44+00:00"
    }
  ]
}
```

(Rows are shortened here.) `bom --format json` gives `"command": "bom"`.

## Project Context

Project context is resolved in this order:

1. `--project <path>`
2. `BOMI_PROJECT` environment variable
3. Walk up from the current directory until `.bomi/project.yaml` is found

`bomi init` also appends datasheet PDF ignore rules to the `.gitignore` at the root of the git repository (or of the project when it is not in a repository).

If running from outside the project tree (e.g. via `uv run --directory`), set `BOMI_PROJECT` to avoid needing `--project` on every command.

### In pcb-kit repositories

[pcb-kit](https://github.com/somebox/pcb-kit) keeps one bomi project per board, in `boards/<board>/.bomi/`, and the datasheets for the whole repository in `docs/datasheets/` at its root. Run bomi from the board's folder (or pass `--project boards/<board>`). `bomi import kicad boards/<board>/<board>.kicad_sch` also works from the repository root. A board created with `bomi init --datasheet-dir ../../docs/datasheets` sends `bomi datasheet` there without `-o`.

## Configuration (project.yaml + global options)

### Project file: `.bomi/project.yaml`

`project.yaml` is project-local and should usually be committed to git. It stores project metadata and selected parts:

```yaml
name: my-board
description: Motor driver board
created: "2026-03-19"
datasheet_dir: ../../docs/datasheets
selections:
  - ref: R1-R8
    lcsc: C25744
    quantity: 8
    value: 10k
  - ref: U3
    lcsc: C9865
    quantity: 1
    notes: 3.3V buck regulator, chosen for low quiescent current
  - ref: J1
    lcsc: null
    quantity: 1
    value: USB_C_Receptacle
```

Core fields:
- `name`, `description`, `created`, and optional `datasheet_dir` (relative to the project folder)
- `selections[]` entries with `ref` (a designator or a range such as `R1-R8`), `lcsc` (`null` while the part is TBD), `quantity`, and optional `value` (written by `import kicad`), `notes` and `alternatives`

### Global config: `config.yaml`

Global config lives at:
- macOS: `~/Library/Application Support/bomi/config.yaml`
- Linux: `$XDG_DATA_HOME/bomi/config.yaml` (by default `~/.local/share/bomi/config.yaml`)

Relevant keys:

```yaml
openrouter_api_key: sk-or-v1-...
default_model: anthropic/claude-sonnet-4.6
datasheet_output_dir: docs/datasheets
low_stock_threshold: 5000
```

How they are used:
- `openrouter_api_key`: required for `analyze` and `datasheet --summary/--summarize`
- `default_model`: default model for summaries/analyze when `--model` is not provided
- `datasheet_output_dir`: output directory for `bomi datasheet` when neither `-o/--output` nor the project's `datasheet_dir` is set
- `low_stock_threshold`: `list` and `status` warn about parts with less stock than this (default 1000), and always about parts with less stock than the board needs

Env vars override config values:
- `BOMI_OPENROUTER_API_KEY`
- `BOMI_DEFAULT_MODEL`
- `BOMI_DATASHEET_OUTPUT_DIR`
- `BOMI_LOW_STOCK_THRESHOLD`
- `BOMI_KICAD_CLI` (path to `kicad-cli` for `import kicad`)

## Good Defaults

- Run `sync` once before using `--category` on search.
- Use `query` when you want fast, offline, reproducible filtering from the local cache.
- Use `list --check` before ordering to refresh stock and pricing from the live catalog. Cached stock can be days old; check the fetch dates `status` shows.
- One entry per part and contiguous range: `R1-R8` for eight identical resistors, separate entries where the part differs.
- Add `--notes` to selections to record why a part was chosen — this context persists in the project file.
- Commit `.bomi/project.yaml` with every BOM change so decisions are tracked in git.
