# Usage Examples

This file focuses on commands that are implemented in the current CLI; the same examples are on [somebox.github.io/bomi/examples.html](https://somebox.github.io/bomi/examples.html). For a structured agent reference, see [`docs/bomi-guide.md`](bomi-guide.md) ([guide.html](https://somebox.github.io/bomi/guide.html)).

## Categories and Sync

```bash
# Fetch and cache the JLCPCB category tree (skips if already fresh)
bomi sync

# Force a refresh
bomi sync --force

# List all categories
bomi categories

# Filter categories by name
bomi categories resistor
bomi categories mosfet
```

## Basic Search

```bash
# Search for 10k resistors in 0402
bomi search "10k 0402 resistor"

# Search within a specific category
bomi search "10k" --category "Chip Resistor - Surface Mount"

# Category names are substring-matched
bomi search "100nF" --category "MLCC"

# Restrict to basic parts
bomi search "100nF capacitor" --basic-only

# Preferred parts with minimum stock
bomi search "LED" --preferred-only --min-stock 1000

# Fetch more than one results page
bomi search "STM32" --pages 3 --limit 50
```

## Attribute Filtering

```bash
# Numeric filters with SI prefixes
bomi search "0402 resistor" --attr "Resistance >= 10k"
bomi search "100nF 0402" --attr "Voltage Rating >= 25"

# AND multiple attribute filters together
bomi search "MOSFET SOT-23" \
  --attr "Drain Source Voltage (Vdss) >= 30" \
  --attr "Continuous Drain Current (Id) >= 5"

# String matching
bomi query --category "Slide Switches" --attr "Circuit = SP3T"

# Combine with price cap
bomi search "LDO 3.3V" --max-price 0.50 --basic-only
```

## Output Formats

### Search as JSON

```bash
bomi search "10k resistor" --format json
```

```json
{
  "status": "ok",
  "command": "search",
  "count": 2,
  "results": [
    {
      "lcsc_code": "C8287",
      "mfr_part": "RC0402FR-0710KL",
      "manufacturer": "YAGEO",
      "package": "0402",
      "stock": 500000,
      "price_qty1": 0.0037
    }
  ]
}
```

### BOM as JSON

```bash
bomi list --format json
```

```json
{
  "status": "ok",
  "command": "list",
  "count": 1,
  "data": [
    {
      "ref": "R1-R2",
      "lcsc": "C8287",
      "quantity": 2,
      "value": "10k",
      "notes": "pull-ups",
      "warnings": [],
      "mfr_part": "RC0402FR-0710KL",
      "manufacturer": "YAGEO",
      "description": "10kΩ ±1% 1/16W 0402 Chip Resistor",
      "package": "0402",
      "type": "Basic",
      "stock": 500000,
      "price": 0.0037,
      "prices": [{"qty_from": 1, "qty_to": 9, "unit_price": 0.0037}],
      "fetched_at": "2026-12-08T10:12:44+00:00"
    }
  ]
}
```

### Project summary as JSON

```bash
bomi status --format json
```

Gives the project name, selection and component counts, unique parts by type (`basic`, `preferred`, `extended`), the qty-1 cost estimate for one board, the oldest and newest fetch dates, and the warnings.

## Local Cache Queries

```bash
# Query all cached parts
bomi query

# Query by keyword
bomi query "resistor" --package 0402

# Query by category (substring match against cached part data)
bomi query --category "Chip Resistor"
bomi query --category "MLCC" --attr "Capacitance >= 100n"

# Query by attributes
bomi query --attr "Resistance >= 1k" --attr "Resistance <= 100k" --basic-only
```

## Cached Part Inspection

```bash
# Cache a part, then inspect it
bomi fetch C8287
bomi info C8287
bomi info R1

# Compare cached parts
bomi compare C8287 C25900

# Force a refresh even if the part is recent
bomi fetch C8287 --force

# Bulk refresh all selected LCSC parts from active project
bomi fetch --all --force
```

## Datasheets

```bash
# Analyze a part's datasheet with OpenRouter (the part is fetched first if not cached)
# Default prompt covers: key specs, pin descriptions, application circuit values, design notes
bomi analyze C347356

# Pass --prompt only when you need something specific
bomi analyze C347356 --prompt "What is the sense resistor formula for 350mA output?"

# Use a specific model
bomi analyze C347356 --model "anthropic/claude-sonnet-4.6"

# Download PDF only
bomi datasheet C347356 --pdf -o docs/datasheets/

# Download PDF and generate a markdown summary (useful as agent context)
bomi datasheet C347356 --pdf --summary -o docs/datasheets/

# Bulk datasheet refresh for all selected project parts
bomi datasheet --all --pdf --summary --force -o docs/datasheets/
```

## Project Workflow

### Start a new PCB project

```bash
mkdir my-board && cd my-board
git init
bomi init --name "my-board" --description "Motor driver board"
```

### Research and select components

```bash
# Research phase
bomi search "100nF 0402 X7R"
bomi fetch C1525
bomi info C1525

# Add BOM entries (select fetches automatically if not already cached)
bomi select C1525 --ref C1-C2 --qty 2 --notes "Bypass caps"
bomi select C347356 --ref U2 --qty 1 --notes "LED driver, constant current"

# Look up a designator, also one inside a range
bomi info C2
```

### BOM review

```bash
bomi list
bomi list --check
bomi list --format csv
bomi list --format markdown
bomi status
bomi status --format json
```

### Work from outside the project directory

```bash
# Via CLI flag
bomi --project ~/Projects/my-board list

# Via environment variable
export BOMI_PROJECT=~/Projects/my-board
bomi status
```

## Database Commands

```bash
bomi db stats
bomi db clear
```

## KiCad Import

```bash
# Preview what a KiCad project would add to the BOM (needs kicad-cli, KiCad 7+)
bomi import kicad hardware/board.kicad_pro --dry-run

# Import from the root schematic, or from a BOM CSV exported by KiCad
bomi import kicad hardware/board.kicad_sch
bomi import kicad hardware/bom.csv

# The LCSC number lives in a differently named field
bomi import kicad hardware/board.kicad_pro --field "JLC_PN"

# Make the BOM exactly match KiCad, and track parts that have no LCSC number yet
bomi import kicad hardware/board.kicad_pro --replace --include-missing

# From a repository root, for a board whose project is in boards/main/
bomi import kicad boards/main/main.kicad_sch --replace

# Machine-readable change report
bomi import kicad hardware/board.kicad_pro --dry-run --format json
```

Example summary:

```text
Read 440 component(s) from char-module.kicad_pro (LCSC field: LCSC)
  Added:      29
    + D1-D384      C965791    x384  XL-1005UOC
    + J101-J102    C378994    x2  BUS_IN / BUS_OUT
    + R211-R218    C25744     x8  10k
    ...
  Updated:    0
  Unchanged:  0
  No LCSC:    P101-P102  (use --include-missing to track as TBD)
Wrote .bomi/project.yaml
```

Each entry stores the KiCad value as `value`; re-importing refreshes it and keeps your notes. When a BOM written by bomi 1.0 (value in the notes) is first re-imported, notes that differ from the current KiCad value are listed for checking:

```text
  Check notes: 1  (written before bomi stored the KiCad value separately; they differ from it, so they may hold an old value)
    ? R9-R20       value '100', notes '33'
```

