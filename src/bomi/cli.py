"""Click CLI commands."""

import os
import sys
from importlib.metadata import PackageNotFoundError, version as _pkg_version
from pathlib import Path

import click
import requests

from .api import JLCPCBClient
from .categories import resolve_category_for_search, validate_category_for_query
from .filters import apply_post_fetch_filters
from .config import find_project_dir, get_config, get_db_path
from .db import Database
from .models import Part
from .normalize import get_search_metadata, normalize_search_response
from .output import (
    format_bom_csv,
    format_bom_json,
    format_bom_markdown,
    format_bom_table,
    format_compare,
    format_envelope,
    format_part_detail,
    format_parts,
)
from .search import parse_attr_filters, search_local


# Age threshold before a cached part or category sync is considered stale.
CACHE_TTL_HOURS = 24


def get_db() -> Database:
    return Database(get_db_path())


def bomi_version() -> str:
    try:
        return _pkg_version("bomi")
    except PackageNotFoundError:
        return "unknown"


def _lcsc(code: str) -> str:
    """Canonical LCSC code: upper case with the C prefix ("8287" -> "C8287")."""
    code = code.strip().upper()
    return code if code.startswith("C") else f"C{code}"


def _lookup_part(client: JLCPCBClient, code: str) -> Part | None:
    """Search JLCPCB for one exact LCSC code; None if the search doesn't return it.

    Raises requests.RequestException on network errors and KeyError/TypeError/
    ValueError on a malformed response.
    """
    parts = normalize_search_response(client.search(code, page_size=5))
    return next((p for p in parts if p.lcsc_code == code), None)


def _cached_or_fetch(db: Database, codes: list[str]) -> tuple[dict[str, Part], list[str]]:
    """Parts for ``codes`` from the cache, fetching (and caching) any not cached yet.

    Returns the parts found by code, and the codes JLCPCB didn't return or that
    could not be fetched (each reported on stderr).
    """
    found: dict[str, Part] = {}
    missing: list[str] = []
    client = None
    for code in codes:
        part = db.get_part(code)
        if part is None:
            client = client or JLCPCBClient()
            click.echo(f"Fetching {code}...", err=True)
            try:
                part = _lookup_part(client, code)
            except (requests.RequestException, KeyError, TypeError, ValueError) as e:
                click.echo(f"  {code}: fetch failed ({e})", err=True)
                missing.append(code)
                continue
            if part is None:
                click.echo(f"  {code}: not found on JLCPCB", err=True)
                missing.append(code)
                continue
            db.upsert_part(part)
        found[code] = part
    return found, missing


# Common options
_format_option = click.option(
    "--format", "fmt", type=click.Choice(["table", "json", "csv", "markdown"]),
    default="table", help="Output format",
)
_attr_option = click.option(
    "--attr", "attrs", multiple=True,
    help='Attribute filter, e.g. "Resistance >= 10k"',
)


@click.group()
@click.version_option(version=bomi_version(), prog_name="bomi")
@click.option("--project", "project_path", default=None,
              help="Path to project directory (overrides auto-detection)")
@click.pass_context
def cli(ctx, project_path):
    """JLCPCB/LCSC component research tool."""
    ctx.ensure_object(dict)
    ctx.obj["project_path"] = project_path


def _require_project(ctx, near: Path | None = None) -> "Project":
    """Load project from context, or error if not found.

    ``near``: when --project, BOMI_PROJECT and the current directory find no
    project, look upwards from this path too (e.g. the file being imported).
    """
    from .project import load_project

    project_path = ctx.obj.get("project_path")
    project_dir = find_project_dir(override=project_path)
    if not project_dir and near is not None and not project_path and not os.environ.get("BOMI_PROJECT"):
        start = near.resolve()
        start = start if start.is_dir() else start.parent
        project_dir = next(
            (d for d in [start, *start.parents] if (d / ".bomi" / "project.yaml").exists()),
            None,
        )
    if not project_dir:
        click.echo("No project found. Run 'bomi init' or use --project.", err=True)
        sys.exit(1)
    return load_project(project_dir)


# ── Existing commands (unchanged, work without project) ──────────────


@cli.command()
@click.argument("keyword")
@click.option("--category", help="Filter by category (substring match)")
@click.option("--package", help="Filter by package")
@click.option("--min-stock", type=int, help="Minimum stock")
@click.option("--basic-only", is_flag=True, help="Basic parts only")
@click.option("--preferred-only", is_flag=True, help="Preferred parts only")
@click.option("--max-price", type=float, help="Max unit price (qty 1)")
@_attr_option
@click.option("--limit", type=int, default=25, help="Results per page")
@click.option("--pages", type=int, default=1, help="Number of pages to fetch")
@_format_option
def search(keyword, category, package, min_stock, basic_only, preferred_only,
           max_price, attrs, limit, pages, fmt):
    """Search JLCPCB API for components."""
    try:
        attr_filters = parse_attr_filters(list(attrs))
    except ValueError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)

    # Resolve --category to an exact category name via the local cache.
    # The JLCPCB API only filters on subcategory-level names (those with a
    # parent).  If the user picks a top-level parent we show its children
    # so they can refine.
    client = JLCPCBClient()
    with get_db() as db:
        component_type = None
        if category:
            component_type = resolve_category_for_search(db, category)

        all_parts = []
        try:
            for page in range(1, pages + 1):
                response = client.search(
                    keyword, page=page, page_size=limit,
                    basic_only=basic_only, preferred_only=preferred_only,
                    component_type=component_type,
                )
                parts = normalize_search_response(response)
                meta = get_search_metadata(response)

                for part in parts:
                    db.upsert_part(part)
                all_parts.extend(parts)

                if not meta["has_next_page"]:
                    break
        except requests.RequestException as e:
            click.echo(f"Error: JLCPCB search failed: {e}", err=True)
            sys.exit(1)
        except (KeyError, TypeError, ValueError) as e:
            click.echo(f"Error: Invalid response from JLCPCB API: {e}", err=True)
            sys.exit(1)

        # Apply local filters
        filtered = apply_post_fetch_filters(
            all_parts, package=package, min_stock=min_stock,
            max_price=max_price, attr_filters=attr_filters,
        )

        if not filtered and all_parts:
            active = []
            if min_stock is not None:
                active.append(f"--min-stock {min_stock}")
            if package:
                active.append(f"--package {package}")
            if max_price is not None:
                active.append(f"--max-price {max_price}")
            if attrs:
                active.extend(f'--attr "{a}"' for a in attrs)
            hint = f"Fetched {len(all_parts)} result(s), none passed local filters ({', '.join(active)})."
            hints = []
            if pages == 1:
                hints.append("--pages N to fetch more before filtering")
            if attrs:
                hints.append("a more specific keyword")
            if hints:
                hint += " Try " + " or ".join(hints) + "."
            click.echo(hint, err=True)

        click.echo(format_parts(filtered, fmt, command="search"))


@cli.command()
@click.argument("lcsc_codes", nargs=-1, required=False)
@click.option("--all", "fetch_all", is_flag=True, help="Fetch all selected LCSC parts from the current project")
@click.option("--force", is_flag=True, help="Re-fetch even if cached")
@_format_option
@click.pass_context
def fetch(ctx, lcsc_codes, fetch_all, force, fmt):
    """Fetch specific part(s) by LCSC code, or all parts in the active project."""
    if fetch_all and lcsc_codes:
        click.echo("Error: Use either explicit LCSC codes or --all, not both.", err=True)
        sys.exit(1)

    if fetch_all:
        project = _require_project(ctx)
        resolved = []
        for sel in project.selections:
            if sel.lcsc and sel.lcsc not in resolved:
                resolved.append(sel.lcsc)
        if not resolved:
            click.echo("No selected LCSC parts found in project BOM.", err=True)
            sys.exit(1)
        lcsc_codes = tuple(resolved)
    elif not lcsc_codes:
        click.echo("Error: Provide one or more LCSC codes, or use --all.", err=True)
        sys.exit(1)

    total = len(lcsc_codes)
    batch_mode = fetch_all or total > 1
    if batch_mode:
        click.echo(f"Fetching {total} part(s)...", err=True)

    client = JLCPCBClient()
    fetched = []

    with get_db() as db:
        for idx, code in enumerate(lcsc_codes, start=1):
            code = code.upper()
            if not code.startswith("C"):
                code = f"C{code}"

            if batch_mode:
                click.echo(f"[{idx}/{total}] {code}", err=True, nl=False)

            if not force:
                age = db.get_part_age_hours(code)
                if age is not None and age < CACHE_TTL_HOURS:
                    part = db.get_part(code)
                    if part:
                        fetched.append(part)
                        if batch_mode:
                            click.echo(" (cached)", err=True)
                        continue

            # Search by exact LCSC code
            try:
                response = client.search(code, page_size=5)
                parts = normalize_search_response(response)
            except requests.RequestException as e:
                click.echo(f"Error: Failed to fetch {code}: {e}", err=True)
                sys.exit(1)
            except (KeyError, TypeError, ValueError) as e:
                click.echo(f"Error: Invalid response while fetching {code}: {e}", err=True)
                sys.exit(1)
            match = next((p for p in parts if p.lcsc_code == code), None)

            if match:
                db.upsert_part(match)
                fetched.append(match)
                if batch_mode:
                    click.echo(" (updated)", err=True)
            else:
                if batch_mode:
                    click.echo(" (not found)", err=True)
                click.echo(f"Part {code} not found.", err=True)

        click.echo(format_parts(fetched, fmt, command="fetch"))


@cli.command()
@click.argument("keyword", required=False, default=None)
@click.option("--category", help="Filter by category (substring match)")
@click.option("--package", help="Filter by package")
@click.option("--min-stock", type=int, help="Minimum stock")
@click.option("--basic-only", is_flag=True, help="Basic parts only")
@click.option("--preferred-only", is_flag=True, help="Preferred parts only")
@click.option("--max-price", type=float, help="Max unit price (qty 1)")
@_attr_option
@click.option("--limit", type=int, default=50, help="Max results")
@_format_option
def query(keyword, category, package, min_stock, basic_only, preferred_only,
          max_price, attrs, limit, fmt):
    """Query LOCAL database (no API calls)."""
    with get_db() as db:
        if category:
            validate_category_for_query(db, category)

        try:
            results = search_local(
                db, keyword=keyword, category=category, package=package,
                min_stock=min_stock, basic_only=basic_only,
                preferred_only=preferred_only, max_price=max_price,
                attr_exprs=list(attrs), limit=limit,
            )
            click.echo(format_parts(results, fmt, command="query"))
        except ValueError as e:
            click.echo(f"Error: {e}", err=True)
            sys.exit(1)


@cli.command()
@click.argument("part_ref")
@_format_option
@click.pass_context
def info(ctx, part_ref, fmt):
    """Show full detail of a part by designator or LCSC code.

    A designator is looked up in the current project, including inside ranges
    (U604 finds the entry U603-U606); anything else is an LCSC code. A part not
    in the local cache yet is fetched from JLCPCB first.
    """
    from .project import find_selection, load_project

    with get_db() as db:
        code = None

        # Prefer a matching designator in the current project when available.
        project_path = ctx.obj.get("project_path")
        project_dir = find_project_dir(override=project_path)
        if project_dir:
            try:
                selection = find_selection(load_project(project_dir), part_ref)
            except ValueError:
                selection = None  # not a designator; treat as an LCSC code below
            if selection:
                if not selection.lcsc:
                    click.echo(f"Reference {selection.ref} has no selected LCSC part yet.", err=True)
                    sys.exit(1)
                code = selection.lcsc

        code = code or _lcsc(part_ref)
        found, _ = _cached_or_fetch(db, [code])
        if code not in found:
            click.echo(f"Part {code} not found.", err=True)
            sys.exit(1)

        click.echo(format_part_detail(found[code], fmt))


@cli.command()
@click.argument("lcsc_codes", nargs=-1, required=True)
@_format_option
def compare(lcsc_codes, fmt):
    """Compare parts side-by-side (fetching any not cached yet)."""
    codes = list(dict.fromkeys(_lcsc(c) for c in lcsc_codes))
    with get_db() as db:
        found, _ = _cached_or_fetch(db, codes)
        parts = [found[c] for c in codes if c in found]
        if not parts:
            click.echo("No parts found to compare.", err=True)
            sys.exit(1)

        click.echo(format_compare(parts, fmt))


@cli.command()
@click.argument("lcsc_code")
@click.option("--prompt", default=(
                  "Provide a concise technical summary of this component. Include:\n"
                  "- Key specifications (voltage, current, frequency, temperature range)\n"
                  "- Pin descriptions with pin numbers\n"
                  "- Typical application circuit component values\n"
                  "- Important design notes and limitations\n"
                  "Format as markdown. Be precise with values and units."
              ), help="Analysis prompt")
@click.option("--model", default=None, help="Override model name")
@click.option("--pdf-engine", default="mistral-ocr",
              type=click.Choice(["mistral-ocr", "pdf-text", "native"]),
              help="PDF parsing engine")
@_format_option
def analyze(lcsc_code, prompt, model, pdf_engine, fmt):
    """Analyze a part's datasheet using LLM.

    Downloads the PDF first, then sends it to OpenRouter for analysis.
    """
    from .analysis import analyze_part

    with get_db() as db:
        code = _lcsc(lcsc_code)
        found, _ = _cached_or_fetch(db, [code])
        if code not in found:
            click.echo(f"Part {code} not found.", err=True)
            sys.exit(1)
        part = found[code]

        try:
            result = analyze_part(db, part, prompt=prompt, model=model, pdf_engine=pdf_engine)
        except requests.RequestException as e:
            click.echo(f"Error: Datasheet analysis request failed: {e}", err=True)
            sys.exit(1)
        except (KeyError, TypeError, ValueError) as e:
            click.echo(f"Error: Invalid analysis response: {e}", err=True)
            sys.exit(1)

        if "error" in result:
            click.echo(result["error"], err=True)
            sys.exit(1)

        if fmt == "json":
            click.echo(format_envelope("ok", "analyze", [result]))
        else:
            chunks = result.get("chunks", 1)
            chunk_info = f" ({chunks} chunks)" if chunks > 1 else ""
            click.echo(f"Analysis of {code}{chunk_info}:")
            click.echo(f"Model: {result.get('model', 'N/A')}")
            cost = result.get("cost_usd")
            click.echo(f"Cost: ${cost:.4f}" if cost is not None else "Cost: unknown")
            click.echo("")
            click.echo(result.get("response", ""))


@cli.command()
@click.argument("lcsc_codes", nargs=-1, required=False)
@click.option("--all", "fetch_all", is_flag=True, help="Process datasheets for all selected LCSC parts from the current project")
@click.option("--output", "-o", default=None,
              help="Output directory (default: the project's datasheet_dir, else "
                   "docs/datasheets in the project, else the current directory)",
              type=click.Path())
@click.option("--force", is_flag=True, help="Re-download PDF even if a local copy exists")
@click.option("--pdf", "dl_pdf", is_flag=True, help="Download datasheet PDF")
@click.option("--summary", "--summarize", "dl_summary", is_flag=True, help="Generate markdown summary via LLM")
@click.option("--prompt", default=None, help="Custom analysis prompt for summary")
@click.option("--model", default=None, help="Override model name for summary")
@click.option("--pdf-engine", default="mistral-ocr",
              type=click.Choice(["mistral-ocr", "pdf-text", "native"]),
              help="PDF parsing engine (mistral-ocr for scanned/CJK, pdf-text for clean text, native for model-native)")
@click.pass_context
def datasheet(ctx, lcsc_codes, fetch_all, output, force, dl_pdf, dl_summary, prompt, model, pdf_engine):
    """Download datasheets as PDF and/or generate markdown summaries.

    Pipeline: download PDF → save it to disk → (with --summary) send it to an
    LLM via OpenRouter → save a markdown summary next to it. With neither
    --pdf nor --summary, only the PDF is downloaded. A PDF already in the
    output directory is reused unless --force is given.

    Large PDFs (>1.5MB) are automatically split into chunks and analyzed
    in parts, then synthesized into a single summary.

    No project is needed; parts not in the local cache yet are fetched first.
    The output directory is -o, else the project's datasheet_dir (set with
    bomi init --datasheet-dir), else the datasheet_output_dir config, else
    docs/datasheets in the project, else the current directory. The command
    exits with status 1 if any part could not be processed.

    For LCSC datasheet URLs the PDF is tried at these addresses, in order:

    \b
      1. the part's datasheet URL as cached from JLC
      2. https://wmsc.lcsc.com/wmsc/upload/file/pdf/v2/<code>.pdf
      3. https://datasheet.lcsc.com/datasheet/pdf/<hash>.pdf?productCode=<code>,
         with the hash read from the pages above or from the viewer page
         https://www.lcsc.com/datasheet/<code>.pdf

    Examples:

        bomi datasheet C9864 --pdf -o docs/datasheets/

        bomi datasheet C9864 --summary --model openai/gpt-5.4

        bomi datasheet C9864 --pdf --summary --pdf-engine pdf-text
    """
    from .analysis import analyze_part, download_pdf

    if fetch_all and lcsc_codes:
        click.echo("Error: Use either explicit LCSC codes or --all, not both.", err=True)
        sys.exit(1)

    if fetch_all:
        project = _require_project(ctx)
        resolved = []
        for sel in project.selections:
            if sel.lcsc and sel.lcsc not in resolved:
                resolved.append(sel.lcsc)
        if not resolved:
            click.echo("No selected LCSC parts found in project BOM.", err=True)
            sys.exit(1)
        lcsc_codes = tuple(resolved)
    elif not lcsc_codes:
        click.echo("Error: Provide one or more LCSC codes, or use --all.", err=True)
        sys.exit(1)

    total = len(lcsc_codes)
    batch_mode = fetch_all or total > 1

    if not dl_pdf and not dl_summary:
        dl_pdf = True  # default to PDF download if neither specified

    if output is None:
        from .project import load_project

        project_dir = find_project_dir(override=ctx.obj.get("project_path") if ctx.obj else None)
        project_datasheets = load_project(project_dir).datasheet_path() if project_dir else None
        configured_output = get_config("datasheet_output_dir")
        if project_datasheets:
            output = str(project_datasheets)
        elif configured_output:
            configured_path = Path(configured_output).expanduser()
            if configured_path.is_absolute():
                output = str(configured_path)
            elif project_dir:
                output = str(project_dir / configured_path)
            else:
                output = str(configured_path)
        elif project_dir:
            output = str(project_dir / "docs" / "datasheets")
        else:
            output = "."

    output_dir = Path(output)
    output_dir.mkdir(parents=True, exist_ok=True)

    failed: list[str] = []
    with get_db() as db:
        for idx, lcsc_code in enumerate(lcsc_codes, start=1):
            code = _lcsc(lcsc_code)

            if batch_mode:
                click.echo(f"[{idx}/{total}] {code}", err=True)

            found, _ = _cached_or_fetch(db, [code])
            part = found.get(code)
            if not part:
                failed.append(code)
                continue

            if not part.datasheet_url:
                click.echo(f"{code}: No datasheet URL available.", err=True)
                failed.append(code)
                continue

            safe_name = part.mfr_part.replace("/", "_").replace(" ", "_")
            pdf_path = output_dir / f"{safe_name}_{code}.pdf"
            md_path = output_dir / f"{safe_name}_{code}.md"

            if dl_summary and md_path.exists() and not force:
                click.echo(f"{code}: Summary exists ({md_path.name}), skipping (use --force to refresh)")
                continue

            # Step 1: Get PDF bytes (download or load from disk)
            pdf_data = None

            # Use existing local PDF if present (may have been manually placed),
            # unless --force requests a fresh download.
            if pdf_path.exists() and not force:
                pdf_data = pdf_path.read_bytes()
                if pdf_data[:5] != b"%PDF-":
                    pdf_data = None  # not a valid PDF

            # Download if we don't have it yet
            if pdf_data is None:
                click.echo(f"Downloading {code} ({part.mfr_part})...", nl=False)
                pdf_data = download_pdf(part.datasheet_url)
                if pdf_data:
                    click.echo(f" {len(pdf_data) // 1024}KB")
                    # Kept with --summary too: the summary is made from it, and
                    # a later run reuses it instead of downloading again.
                    pdf_path.write_bytes(pdf_data)
                else:
                    click.echo(" not directly downloadable", err=True)
                    click.echo(f"  Download manually: {part.datasheet_url}", err=True)
                    click.echo(f"  Place PDF at: {pdf_path}", err=True)
                    failed.append(code)
                    continue
            elif dl_pdf:
                click.echo(f"{code}: Using existing {pdf_path} ({len(pdf_data) // 1024}KB)")

            # Step 2: Generate summary
            if dl_summary:
                analysis_prompt = prompt or (
                    "Provide a concise technical summary of this component. Include:\n"
                    "- Key specifications (voltage, current, temperature range)\n"
                    "- Pin descriptions with pin numbers\n"
                    "- Typical application circuit component values\n"
                    "- Important design notes or limitations\n"
                    "Format as markdown. Be precise with pin numbers and specifications."
                )
                click.echo(f"Analyzing {code} ({part.mfr_part})...", nl=False)
                try:
                    result = analyze_part(
                        db, part, prompt=analysis_prompt, model=model,
                        pdf_data=pdf_data, pdf_engine=pdf_engine,
                    )
                except Exception as e:
                    click.echo(f" FAILED: {e}", err=True)
                    failed.append(code)
                    continue

                if "error" in result:
                    click.echo(f" FAILED: {result['error']}", err=True)
                    failed.append(code)
                    continue

                chunks = result.get("chunks", 1)
                chunk_info = f", {chunks} chunks" if chunks > 1 else ""
                header = (
                    f"# {part.mfr_part} ({code})\n\n"
                    f"**Manufacturer:** {part.manufacturer}  \n"
                    f"**Package:** {part.package}  \n"
                    f"**Category:** {part.category}  \n"
                    f"**Datasheet:** {part.datasheet_url}  \n"
                    f"**JLCPCB:** {part.jlcpcb_url}  \n\n"
                    f"---\n\n"
                )
                md_path.write_text(header + result.get("response", ""))
                cost = result.get("cost_usd")
                cost_str = f"${cost:.4f}" if cost is not None else "cost unknown"
                click.echo(f" {md_path} ({cost_str}{chunk_info})")

    if failed:
        click.echo(f"Failed: {len(failed)} of {total} ({', '.join(failed)})", err=True)
        sys.exit(1)


@cli.group()
def db():
    """Database management commands."""
    pass


@db.command()
@_format_option
def stats(fmt):
    """Show database statistics."""
    with get_db() as database:
        s = database.stats()
        if fmt == "json":
            click.echo(format_envelope("ok", "db stats", [s]))
        else:
            click.echo(f"Parts:      {s['parts']:,}")
            click.echo(f"Attributes: {s['attributes']:,}")
            click.echo(f"Analyses:   {s['analyses']:,}")
            click.echo(f"Categories: {s['categories']:,}")


@db.command()
@click.confirmation_option(prompt="Are you sure you want to clear all data?")
def clear():
    """Clear all data from the database."""
    with get_db() as database:
        database.clear()
        click.echo("Database cleared.")


# ── About ────────────────────────────────────────────────────────────

_LOGO_ASCII = r"""\
                                [=][___]--.
                                            \
                   ___        ___            |
                  /   \      /   \           |
                 |     \____/     |          |
           ____.-'  .       .      \         |
        /                           |        /
        \_____                      \      /
             \                      |    /
              \                    |   /
          \|/  \           ______     |  /
        --[#]-- \         /      `----' /
          /|\  _(________/             /
                   /  / `-------------'
                  /  /
"""


@cli.command()
def about():
    """Show information about bomi."""
    click.echo(_LOGO_ASCII)
    click.echo()
    click.echo(f"  bomi {bomi_version()} — CLI for agent-assisted circuit design")
    click.echo()
    click.echo("  Built by Jeremy Seitz. Hardware hacker, software generalist,")
    click.echo("  living in Switzerland. More at https://swiss.social/@somebox")
    click.echo()
    click.echo("  Logo by fern__theplant")
    click.echo()
    click.echo("  Source: https://github.com/somebox/bomi")
    click.echo("  License: MIT")


# ── Sync and categories ──────────────────────────────────────────────


@cli.command()
@click.option("--force", is_flag=True, help="Re-fetch even if recently synced")
def sync(force):
    """Fetch and cache provider category data."""
    from .scrape import fetch_jlcpcb_categories

    with get_db() as db:
        if not force:
            last = db.get_sync_time("jlcpcb")
            if last is not None:
                from datetime import datetime, timezone

                age_hours = (
                    datetime.now(timezone.utc) - last
                ).total_seconds() / 3600
                if age_hours < CACHE_TTL_HOURS:
                    click.echo(
                        f"Categories already synced {age_hours:.0f}h ago. "
                        "Use --force to refresh.",
                        err=True,
                    )
                    return

        click.echo("Fetching JLCPCB categories...", err=True)
        try:
            cats = fetch_jlcpcb_categories()
        except requests.RequestException as e:
            click.echo(f"Error: Failed to fetch categories: {e}", err=True)
            sys.exit(1)

        db.upsert_categories(cats, provider="jlcpcb")
        top = sum(1 for c in cats if c["parent"] is None)
        sub = len(cats) - top
        click.echo(f"Synced {top} categories, {sub} subcategories.")


@cli.command()
@click.argument("query", required=False, default=None)
def categories(query):
    """List cached categories. Optionally filter by name."""
    with get_db() as db:
        cats = db.get_categories()
        if not cats:
            click.echo(
                "No categories cached. Run 'bomi sync' first.", err=True
            )
            sys.exit(1)

        # Build hierarchy: parent -> children
        top_level = []
        children_by_parent: dict[str, list] = {}
        for c in cats:
            if c["parent"] is None:
                top_level.append(c)
            else:
                children_by_parent.setdefault(c["parent"], []).append(c)

        # Filter if query provided
        if query:
            query_lower = query.lower()
            filtered_parents = set()
            filtered_children: dict[str, list] = {}

            for c in cats:
                if query_lower in c["name"].lower():
                    if c["parent"] is None:
                        filtered_parents.add(c["name"])
                    else:
                        filtered_parents.add(c["parent"])
                        filtered_children.setdefault(
                            c["parent"], []
                        ).append(c)

            # Show matching parents with their matching children
            for parent in top_level:
                if parent["name"] not in filtered_parents:
                    continue
                count = f" ({parent['part_count']:,})" if parent["part_count"] else ""
                click.echo(f"{parent['name']}{count}")
                kids = filtered_children.get(
                    parent["name"],
                    # If parent matched directly, show all children
                    children_by_parent.get(parent["name"], [])
                    if query_lower in parent["name"].lower()
                    else [],
                )
                for child in kids:
                    cc = f" ({child['part_count']:,})" if child["part_count"] else ""
                    click.echo(f"  {child['name']}{cc}")
        else:
            for parent in top_level:
                count = f" ({parent['part_count']:,})" if parent["part_count"] else ""
                click.echo(f"{parent['name']}{count}")
                for child in children_by_parent.get(parent["name"], []):
                    cc = f" ({child['part_count']:,})" if child["part_count"] else ""
                    click.echo(f"  {child['name']}{cc}")


# ── New project commands ─────────────────────────────────────────────


@cli.command()
@click.option("--name", default=None,
              help="Project name (default: the directory's name; asked for in a terminal)")
@click.option("--description", "desc", default="", help="Project description")
@click.option("--datasheet-dir", default="",
              help="Where `bomi datasheet` writes for this project, relative to it "
                   "(default: docs/datasheets), e.g. ../../docs/datasheets")
@click.pass_context
def init(ctx, name, desc, datasheet_dir):
    """Initialize a new project in the current directory.

    Writes .bomi/project.yaml and adds a rule for the datasheet PDFs to the
    .gitignore at the root of the git repository (or of the project when it
    isn't in one).
    """
    from .project import init_project

    directory = Path.cwd()
    project_yaml = directory / ".bomi" / "project.yaml"
    if project_yaml.exists():
        click.echo(f"Project already exists at {project_yaml}", err=True)
        sys.exit(1)

    if name is None:
        name = directory.name
        if sys.stdin.isatty():
            name = click.prompt("Project name", default=name)

    init_project(directory, name=name, description=desc, datasheet_dir=datasheet_dir)
    click.echo(f"Created {project_yaml}")


@cli.command()
@click.argument("lcsc_code")
@click.option("--ref", required=True, help="Reference designator (e.g. R1, U2-U4)")
@click.option("--qty", type=int, default=1, help="Quantity")
@click.option("--notes", default="", help="Notes about this selection")
@click.pass_context
def select(ctx, lcsc_code, ref, qty, notes):
    """Add a component to the project BOM."""
    from .project import add_selection

    project = _require_project(ctx)
    code = _lcsc(lcsc_code)

    # Ensure part is cached
    with get_db() as db:
        found, _ = _cached_or_fetch(db, [code])
        part = found.get(code)
        if not part:
            click.echo(f"Error: Part {code} not found on JLCPCB.", err=True)
            sys.exit(1)

    try:
        sel = add_selection(project, lcsc=code, ref=ref, quantity=qty, notes=notes)
        click.echo(f"Added {ref} → {code} ({part.description})")
    except ValueError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)


@cli.command()
@click.argument("ref")
@click.pass_context
def deselect(ctx, ref):
    """Remove a component from the BOM by reference designator."""
    from .project import remove_selection

    project = _require_project(ctx)
    try:
        removed = remove_selection(project, ref)
        click.echo(f"Removed {ref} (was {removed.lcsc or 'TBD'})")
    except ValueError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)


@cli.command()
@click.argument("old_ref")
@click.argument("new_ref")
@click.pass_context
def relabel(ctx, old_ref, new_ref):
    """Rename a reference designator."""
    from .project import relabel_selection

    project = _require_project(ctx)
    try:
        sel = relabel_selection(project, old_ref, new_ref)
        click.echo(f"Relabeled {old_ref} → {new_ref}")
    except ValueError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)


def _refresh_bom_parts(project) -> dict[str, str]:
    """Re-fetch every LCSC code in the BOM once. Returns codes JLCPCB didn't return, with a warning."""
    codes = list(dict.fromkeys(s.lcsc for s in project.selections if s.lcsc))
    if not codes:
        return {}
    click.echo(f"Refreshing {len(codes)} part(s) from JLCPCB...", err=True)
    client = JLCPCBClient()
    unconfirmed: dict[str, str] = {}
    with get_db() as db:
        for code in codes:
            try:
                match = _lookup_part(client, code)
            except requests.RequestException as e:
                click.echo(f"Error: BOM refresh failed for {code}: {e}", err=True)
                sys.exit(1)
            except (KeyError, TypeError, ValueError) as e:
                click.echo(f"Error: Invalid API data while refreshing {code}: {e}", err=True)
                sys.exit(1)
            if match:
                db.upsert_part(match)
                continue
            cached = db.get_part(code)
            when = cached.fetched_at.strftime("%Y-%m-%d") if cached and cached.fetched_at else None
            unconfirmed[code] = (
                "JLCPCB search no longer returns this part (delisted or out of stock?)"
                + (f"; stock and price are from {when}" if when else "")
            )
    return unconfirmed


def _display_project_bom(ctx, check, fmt, command_name):
    """Display the project BOM for list/bom commands."""
    from .project import resolve_bom

    project = _require_project(ctx)

    unconfirmed: dict[str, str] = {}
    if check:
        unconfirmed = _refresh_bom_parts(project)

    bom_entries = resolve_bom(project, unconfirmed=unconfirmed)

    if fmt == "json":
        click.echo(format_bom_json(bom_entries, command_name))

    elif fmt in ("csv", "markdown"):
        if fmt == "csv":
            click.echo(format_bom_csv(bom_entries))
        else:
            click.echo(format_bom_markdown(project, bom_entries))
        # Neither format has a place for warnings: show them on stderr, as the table does.
        for entry in bom_entries:
            for w in entry["warnings"]:
                click.echo(f"  ⚠ {entry['ref']}: {w}", err=True)

    else:
        table_text, warn_pairs = format_bom_table(bom_entries)
        click.echo(table_text)
        for ref, w in warn_pairs:
            click.echo(f"  ⚠ {ref}: {w}", err=True)


@cli.command(name="list")
@click.option("--check", is_flag=True, help="Refresh BOM parts from API, flag issues")
@_format_option
@click.pass_context
def list_bom(ctx, check, fmt):
    """Display the project BOM (preferred command; bom is an alias)."""
    _display_project_bom(ctx, check, fmt, command_name="list")


@cli.command(name="bom")
@click.option("--check", is_flag=True, help="Refresh BOM parts from API, flag issues")
@_format_option
@click.pass_context
def bom(ctx, check, fmt):
    """Display the project BOM (alias for list)."""
    _display_project_bom(ctx, check, fmt, command_name="bom")


@cli.command()
@click.option("--format", "fmt", type=click.Choice(["table", "json"]), default="table",
              help="Output format")
@click.pass_context
def status(ctx, fmt):
    """Show project overview and warnings.

    The cost is the sum of each part's qty-1 price times its quantity on one
    board. Part types count unique LCSC parts; stock and prices are as cached
    (refresh them with bomi list --check).
    """
    from .project import low_stock_threshold, resolve_bom

    project = _require_project(ctx)
    bom_entries = resolve_bom(project)

    total_cost = 0.0
    warnings = []
    types: dict[str, set[str]] = {"Basic": set(), "Preferred": set(), "Extended": set()}
    fetched = []
    for entry in bom_entries:
        part = entry["part"]
        if part and part.prices:
            total_cost += part.prices[0].unit_price * entry["quantity"]
        if part and part.jlc_type in types:
            types[part.jlc_type].add(part.lcsc_code)
        if part and part.fetched_at:
            fetched.append(part.fetched_at)
        for w in entry["warnings"]:
            warnings.append({"ref": entry["ref"], "warning": w})

    summary = {
        "project": project.name,
        "description": project.description,
        "path": str(project.path),
        "selections": len(project.selections),
        "components": sum(e["quantity"] for e in bom_entries),
        "unique_parts": len({e["lcsc"] for e in bom_entries if e["lcsc"]}),
        "tbd": sum(1 for e in bom_entries if not e["lcsc"]),
        "types": {k.lower(): len(v) for k, v in types.items()},
        "est_cost_qty1": round(total_cost, 4),
        "low_stock_threshold": low_stock_threshold(),
        "oldest_fetch": min(fetched).isoformat() if fetched else None,
        "newest_fetch": max(fetched).isoformat() if fetched else None,
        "warnings": warnings,
    }

    if fmt == "json":
        click.echo(format_envelope("ok", "status", [summary]))
        return

    click.echo(f"Project: {project.name}")
    if project.description:
        click.echo(f"  {project.description}")
    tbd = f", {summary['tbd']} TBD" if summary["tbd"] else ""
    click.echo(f"Selections: {summary['selections']} ({summary['components']} components, "
               f"{summary['unique_parts']} unique parts{tbd})")
    t = summary["types"]
    click.echo(f"Part types: {t['basic']} Basic, {t['preferred']} Preferred, {t['extended']} Extended")
    click.echo(f"Est. cost:  ${total_cost:.4f} (qty 1 pricing, one board)")
    if fetched:
        oldest, newest = min(fetched), max(fetched)
        span = oldest.strftime("%Y-%m-%d")
        if newest.date() != oldest.date():
            span += f" to {newest.strftime('%Y-%m-%d')}"
        click.echo(f"Part data:  fetched {span} (refresh with bomi list --check)")

    if warnings:
        click.echo(f"Warnings:   {len(warnings)}")
        for w in warnings:
            click.echo(f"  ⚠ {w['ref']}: {w['warning']}")
    else:
        click.echo("Warnings:   none")


# ── Import from EDA tools ──────────────────────────────────────────


@cli.group(name="import")
def import_group():
    """Import BOM data from EDA tools into the project."""


def _fetch_uncached(codes: list[str]) -> list[str]:
    """Cache LCSC parts that are not in the local DB yet. Returns codes not found."""
    missing = []
    with get_db() as db:
        todo = [c for c in codes if not db.get_part(c)]
        if not todo:
            return []
        click.echo(f"Fetching {len(todo)} part(s)...", err=True)
        client = JLCPCBClient()
        for code in todo:
            try:
                parts = normalize_search_response(client.search(code, page_size=5))
            except (requests.RequestException, KeyError, TypeError, ValueError) as e:
                click.echo(f"  {code}: fetch failed ({e})", err=True)
                missing.append(code)
                continue
            match = next((p for p in parts if p.lcsc_code == code), None)
            if match:
                db.upsert_part(match)
            else:
                missing.append(code)
    return missing


@import_group.command(name="kicad")
@click.argument("source", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--field", "lcsc_field", default=None,
              help="Symbol field holding LCSC numbers (default: auto-detect LCSC, "
                   "LCSC Part #, JLCPCB Part #, ...)")
@click.option("--replace", is_flag=True,
              help="Make the BOM exactly match KiCad: remove entries KiCad no longer has")
@click.option("--include-missing", is_flag=True,
              help="Add components without an LCSC number as TBD entries")
@click.option("--include-dnp", is_flag=True, help="Include components marked Do-Not-Populate")
@click.option("--dry-run", is_flag=True, help="Show what would change without writing")
@click.option("--no-fetch", is_flag=True, help="Don't fetch uncached parts from JLCPCB")
@click.option("--kicad-cli", "kicad_cli", default=None,
              help="Path to kicad-cli (default: BOMI_KICAD_CLI, PATH, or the standard install)")
@click.option("--format", "fmt", type=click.Choice(["table", "json"]), default="table",
              help="Output format")
@click.pass_context
def import_kicad(ctx, source, lcsc_field, replace, include_missing, include_dnp,
                 dry_run, no_fetch, kicad_cli, fmt):
    """Import LCSC selections from a KiCad schematic, project or BOM CSV.

    SOURCE is a root .kicad_sch or .kicad_pro (exported with kicad-cli), or a
    BOM .csv exported from KiCad. Components sharing an LCSC number become one
    entry per contiguous reference range (e.g. R211-R218), with the KiCad value
    stored as the entry's value. Re-running updates the BOM in place: the part,
    quantity and value follow KiCad, hand-written notes stay. Use --dry-run to
    preview.

    The project is found as usual (--project, BOMI_PROJECT, the current
    directory and its parents); failing that, in SOURCE's folder and its
    parents.
    """
    from .kicad import KicadImportError, read_kicad_bom
    from .project import apply_import, plan_import

    project = _require_project(ctx, near=source)
    try:
        bom = read_kicad_bom(source, lcsc_field=lcsc_field, kicad_cli=kicad_cli,
                             include_missing=include_missing, include_dnp=include_dnp)
    except KicadImportError as e:
        click.echo(f"Error: {e}", err=True)
        sys.exit(1)

    plan = plan_import(project, bom.rows, replace=replace)
    not_found: list[str] = []
    if not dry_run:
        apply_import(project, plan)
        if not no_fetch:
            codes = sorted({r.lcsc for r in bom.rows if r.lcsc})
            not_found = _fetch_uncached(codes)

    sel = lambda s: {"ref": s.ref, "lcsc": s.lcsc, "quantity": s.quantity}  # noqa: E731
    report = {
        "source": str(source),
        "lcsc_field": bom.lcsc_field,
        "components": len(bom.components),
        "dry_run": dry_run,
        "replace": replace,
        "added": [sel(s) for s in plan.added],
        "updated": [{"ref": b.ref, "from": sel(b), "to": sel(a)} for b, a in plan.updated],
        "unchanged": [s.ref for s in plan.unchanged],
        "conflicts": [{"imported": sel(i), "existing": sel(e)} for i, e in plan.conflicts],
        "removed" if replace else "not_in_kicad": [sel(s) for s in plan.stale],
        "missing_lcsc": bom.missing_lcsc,
        "invalid_lcsc": bom.invalid_lcsc,
        "skipped_dnp": bom.skipped_dnp,
        "invalid_refs": bom.invalid_refs,
        "not_found_on_jlcpcb": not_found,
        "values_changed": [{"ref": r, "from": a, "to": b} for r, a, b in plan.values_changed],
        "notes_to_check": [{"ref": s.ref, "notes": n, "value": s.value} for s, n in plan.notes_to_check],
    }

    if fmt == "json":
        click.echo(format_envelope("ok", "import kicad", [report], count=len(bom.rows)))
        return

    field_note = f"LCSC field: {bom.lcsc_field}" if bom.lcsc_field else "no LCSC values found"
    click.echo(f"Read {len(bom.components)} component(s) from {source.name} ({field_note})")
    click.echo(f"  Added:      {len(plan.added)}")
    for s in plan.added:
        click.echo(f"    + {s.ref:<12} {s.lcsc or 'TBD':<10} x{s.quantity}  {s.value}")
    click.echo(f"  Updated:    {len(plan.updated)}")
    for b, a in plan.updated:
        click.echo(f"    ~ {b.ref:<12} {b.lcsc or 'TBD'} x{b.quantity} → {a.lcsc or 'TBD'} x{a.quantity}")
    click.echo(f"  Unchanged:  {len(plan.unchanged)}")
    if plan.values_changed:
        click.echo(f"  Values:     {len(plan.values_changed)} changed")
        for ref, before, after in plan.values_changed:
            click.echo(f"    ~ {ref:<12} {before} → {after}")
    if plan.notes_to_check:
        click.echo(f"  Check notes: {len(plan.notes_to_check)}  (written before bomi stored the KiCad "
                   "value separately; they differ from it, so they may hold an old value)")
        for s, notes in plan.notes_to_check:
            click.echo(f"    ? {s.ref:<12} value {s.value!r}, notes {notes!r}")
    if plan.conflicts:
        click.echo(f"  Conflicts:  {len(plan.conflicts)}  (skipped; re-run with --replace to adopt KiCad's grouping)")
        for i, e in plan.conflicts:
            click.echo(f"    ! {i.ref} ({i.lcsc}) overlaps existing {e.ref} ({e.lcsc})")
    if plan.stale:
        label = "Removed:   " if replace else "Not in KiCad:"
        click.echo(f"  {label} {len(plan.stale)}  {', '.join(s.ref for s in plan.stale)}")
    if bom.missing_lcsc and not include_missing:
        click.echo(f"  No LCSC:    {', '.join(bom.missing_lcsc)}  (use --include-missing to track as TBD)")
    if bom.invalid_lcsc:
        click.echo("  Bad LCSC:   " + ", ".join(f"{x['ref']}={x['value']!r}" for x in bom.invalid_lcsc))
    if bom.skipped_dnp:
        click.echo(f"  DNP:        {', '.join(bom.skipped_dnp)}")
    if bom.invalid_refs:
        click.echo(f"  Skipped refs bomi can't store: {', '.join(bom.invalid_refs)}")
    if not_found:
        click.echo(f"  Not found on JLCPCB: {', '.join(not_found)}")
    if dry_run:
        click.echo("Dry run: nothing written.")
    else:
        click.echo(f"Wrote {project.project_yaml_path}")
