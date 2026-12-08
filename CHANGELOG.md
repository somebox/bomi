# Changelog

What changed in each version of bomi. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and versions follow [Semantic Versioning](https://semver.org/). How to cut a release is in the README.

## [Unreleased]

## [1.1.0] - 2026-12-08

### Added
- **`bomi import kicad`** reads LCSC numbers from a KiCad schematic, project or BOM CSV, groups designators
  into ranges (`R211-R218`) and merges them into `.bomi/project.yaml`. It has `--dry-run`, `--replace`,
  `--include-missing`, `--include-dnp`, `--field`, `--no-fetch`, `--kicad-cli` and `--format json`.
  If no project is found from the current directory, it looks in the source file's folder and its parents, so
  `bomi import kicad boards/main/main.kicad_sch` works from a repository root.
- **Each entry stores the KiCad value** in a new `value` field, and re-importing refreshes it. Your notes stay.
  The first import of a BOM written by 1.0 moves the value out of `notes`; notes that differ from the current
  KiCad value are kept and listed under "Check notes", since they may hold an old value.
- **`bomi --version`**; `bomi about` shows the version too.
- **`bomi status --format json`**. The status also counts unique parts by JLC type and shows when the part data
  was fetched.
- **JLC part type** (`Basic`, `Preferred` or `Extended`) in `list`, `info`, `compare`, `search`, `query` and
  their JSON, CSV and markdown output. The `list` JSON also gains `count`, `value`, `mfr_part`, `manufacturer`,
  `type`, the price tiers and `fetched_at`; its CSV gains `Value` and `Fetched` columns.
- **`low_stock_threshold`** config key (or `BOMI_LOW_STOCK_THRESHOLD`) sets when `list` and `status` warn
  about low stock. They now also warn when stock is below what the board needs of a part, across all its
  entries.
- **`bomi init --datasheet-dir DIR`** stores a datasheet directory in `project.yaml`, which `bomi datasheet`
  uses when no `-o` is given. `bomi init` without `--name` uses the folder's name (it asks only in a terminal).
- **A third LCSC datasheet address.** `bomi datasheet` now finds PDFs that the JLC and wmsc addresses no
  longer serve, through the hashed `datasheet.lcsc.com` address.

### Changed
- `info`, `compare`, `analyze` and `datasheet` fetch a part from JLCPCB when it is not cached yet, as
  `select` did, instead of asking you to run `bomi fetch` first.
- `bomi datasheet` exits with status 1 when any part could not be downloaded or summarized.
- `bomi list --check` fetches each LCSC code once, however many entries use it.
- `bomi init` adds the datasheet ignore rule to the `.gitignore` at the root of the git repository, with the
  path relative to it, rather than creating a `.gitignore` in the project folder.
- The markdown BOM (`list --format markdown`) has Value and Type columns and counts parts by type.
- `analyze` cost comes from what OpenRouter billed, then its published model prices, then
  `cost_overrides` in the config, and is otherwise reported as unknown.

### Fixed
- `bomi info U604` finds the entry `U603-U606` instead of looking up an LCSC part "CU604". `deselect` and
  `relabel` given a designator inside a range name the entry to use.
- Preferred Extended parts were labelled "Extended" in the markdown BOM.
- `bomi list --check` kept a part's old stock and price without a word when JLCPCB no longer returned it. It now
  warns, with the date of the cached data.
- `bomi datasheet --help` said the PDF was kept only with `--pdf`; it is always kept next to the summary.

### Removed
- The unused `extracted_json` column in the parts cache.

## [1.0.1] - 2026-03-20

### Added
- `docs/features.md`: backlog and ideas for future features (not a roadmap).

### Removed
- Old planning documents from the repository.

## [1.0.0] - 2026-03-19

First release as `bomi`: live JLCPCB search with a local SQLite cache, local queries with attribute filters,
category sync, datasheet download and OpenRouter analysis, and per-project BOMs in `.bomi/project.yaml`.

[Unreleased]: https://github.com/somebox/bomi/compare/v1.1.0...HEAD
[1.1.0]: https://github.com/somebox/bomi/compare/v1.0.1...v1.1.0
[1.0.1]: https://github.com/somebox/bomi/releases/tag/v1.0.1
[1.0.0]: https://github.com/somebox/bomi/commit/673793a
