"""LLM datasheet analysis via OpenRouter.

Pipeline:
  1. download_pdf()  — fetch PDF bytes from LCSC or manufacturer URL
  2. split_pdf()     — split large PDFs into chunks (if needed)
  3. analyze_pdf()   — send PDF chunk(s) to OpenRouter via file content type
  4. analyze_part()  — orchestrates the above for a Part object

All analysis goes through OpenRouter using the `file` content type with
the file-parser plugin. This works with any model on OpenRouter.
"""

import base64
import json
import math
import re
import sys

import requests

from .api import fetch_openrouter_model_pricing
from .config import get_config, get_secret
from .db import Database
from .models import Analysis, Part

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

DEFAULT_MODEL = "anthropic/claude-sonnet-4.6"

# How long the local cache of OpenRouter's /models pricing table is trusted
# before we try to refresh it. Pricing changes infrequently but models come
# and go, so this is intentionally the same order of magnitude as the parts
# cache TTL rather than something long-lived.
PRICING_CACHE_TTL_HOURS = 24

# Max PDF size (bytes) before splitting. ~1.5MB is safe for most models.
MAX_PDF_CHUNK_BYTES = 1_500_000

# LCSC datasheet addresses. JLC's API gives a wrapper URL on www.lcsc.com
# (dataManualUrl, e.g. .../datasheet/lcsc_datasheet_..._C970725.pdf) that
# serves HTML. The PDF itself lives at a hashed datasheet.lcsc.com address,
# which the viewer page and the wmsc redirect stub both embed.
_LCSC_DATASHEET_RE = re.compile(r"lcsc\.com/datasheet/.*?(C\d+)\.pdf")
_DIRECT_PDF_TEMPLATE = "https://wmsc.lcsc.com/wmsc/upload/file/pdf/v2/{code}.pdf"
_VIEWER_PAGE_TEMPLATE = "https://www.lcsc.com/datasheet/{code}.pdf"
_HASHED_PDF_RE = re.compile(r"https://datasheet\.lcsc\.com/datasheet/pdf/[0-9a-f]{32}\.pdf")
_LCSC_REFERER = "https://www.lcsc.com/"

_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


# ---------------------------------------------------------------------------
# PDF download
# ---------------------------------------------------------------------------

def resolve_datasheet_url(url: str) -> str:
    """Resolve an LCSC datasheet wrapper URL to a direct PDF link.

    LCSC API returns wrapper URLs that serve HTML, not PDFs. The older
    direct address is at wmsc.lcsc.com; for many parts it now returns a
    small JS redirect stub instead of the PDF (see download_pdf).
    """
    m = _LCSC_DATASHEET_RE.search(url)
    if m:
        return _DIRECT_PDF_TEMPLATE.format(code=m.group(1))
    return url


def find_hashed_datasheet_url(html: str) -> str | None:
    """Return the datasheet.lcsc.com/datasheet/pdf/<hash>.pdf address in an
    LCSC page, without its query string, or None if the page has none."""
    m = _HASHED_PDF_RE.search(html)
    return m.group(0) if m else None


def _get(url: str, referer: str | None = None) -> bytes | None:
    """GET a URL with a browser User-Agent; return the body, or None on
    an HTTP error or a failed request."""
    headers = {"User-Agent": _USER_AGENT}
    if referer:
        headers["Referer"] = referer
    try:
        resp = requests.get(url, timeout=60, allow_redirects=True, headers=headers)
    except requests.RequestException:
        return None
    return resp.content if resp.ok else None


def _is_pdf(content: bytes | None) -> bool:
    return content is not None and content[:5] == b"%PDF-"


def download_pdf(url: str) -> bytes | None:
    """Download a PDF from a datasheet URL.

    Tries, in order:
      1. the original URL (manufacturer-hosted PDFs, some LCSC URLs);
      2. for LCSC URLs, https://wmsc.lcsc.com/wmsc/upload/file/pdf/v2/<code>.pdf;
      3. for LCSC URLs, the hashed https://datasheet.lcsc.com/datasheet/pdf/<hash>.pdf
         address, sent with ?productCode=<code> and a www.lcsc.com Referer.
         The hash is read from the pages already fetched (the wmsc stub
         usually redirects to it), else from the viewer page
         https://www.lcsc.com/datasheet/<code>.pdf.

    Returns PDF bytes, or None if download fails.
    """
    m = _LCSC_DATASHEET_RE.search(url)
    code = m.group(1) if m else None

    urls_to_try = [url]
    resolved = resolve_datasheet_url(url)
    if resolved != url:
        urls_to_try.append(resolved)

    pages: list[bytes] = []
    for u in urls_to_try:
        content = _get(u)
        if _is_pdf(content):
            return content
        if content:
            pages.append(content)

    if code is None:
        return None

    hashed = None
    for page in pages:
        hashed = find_hashed_datasheet_url(page.decode("utf-8", "replace"))
        if hashed:
            break
    if hashed is None:
        viewer = _VIEWER_PAGE_TEMPLATE.format(code=code)
        if viewer not in urls_to_try:
            page = _get(viewer)
            if _is_pdf(page):
                return page
            if page:
                hashed = find_hashed_datasheet_url(page.decode("utf-8", "replace"))
    if hashed is None:
        return None

    content = _get(f"{hashed}?productCode={code}", referer=_LCSC_REFERER)
    return content if _is_pdf(content) else None


# ---------------------------------------------------------------------------
# PDF splitting
# ---------------------------------------------------------------------------

def split_pdf(pdf_data: bytes, max_bytes: int = MAX_PDF_CHUNK_BYTES) -> list[bytes]:
    """Split a PDF into smaller chunks by page ranges.

    Uses PyPDF if available, otherwise returns the whole PDF as a single
    chunk (the caller handles the error if it's too large).
    """
    if len(pdf_data) <= max_bytes:
        return [pdf_data]

    try:
        from io import BytesIO
        from pypdf import PdfReader, PdfWriter
    except ImportError:
        # No pypdf available — return as single chunk, let the API handle it
        return [pdf_data]

    reader = PdfReader(BytesIO(pdf_data))
    total_pages = len(reader.pages)

    if total_pages <= 1:
        return [pdf_data]

    # Estimate pages per chunk based on average page size
    avg_page_bytes = len(pdf_data) / total_pages
    pages_per_chunk = max(1, int(max_bytes / avg_page_bytes))

    chunks = []
    for start in range(0, total_pages, pages_per_chunk):
        end = min(start + pages_per_chunk, total_pages)
        writer = PdfWriter()
        for i in range(start, end):
            writer.add_page(reader.pages[i])
        buf = BytesIO()
        writer.write(buf)
        chunks.append(buf.getvalue())

    return chunks


# ---------------------------------------------------------------------------
# OpenRouter analysis
# ---------------------------------------------------------------------------

def _send_to_openrouter(
    api_key: str,
    model: str,
    text: str,
    pdf_data: bytes,
    filename: str,
    pdf_engine: str = "mistral-ocr",
) -> dict:
    """Send a single PDF to OpenRouter for analysis.

    Uses the `file` content type per OpenRouter's multimodal PDF docs.
    Works with any model — OpenRouter parses the PDF server-side when
    the model doesn't support files natively.
    """
    b64 = base64.b64encode(pdf_data).decode("ascii")

    payload = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {
                    "type": "file",
                    "file": {
                        "filename": filename,
                        "file_data": f"data:application/pdf;base64,{b64}",
                    },
                },
            ],
        }],
        "plugins": [{"id": "file-parser", "pdf": {"engine": pdf_engine}}],
        # Ask OpenRouter to report the actual billed cost in the response's
        # `usage` block, so we don't have to estimate it ourselves.
        "usage": {"include": True},
    }

    resp = requests.post(
        OPENROUTER_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=300,
    )
    resp.raise_for_status()
    return resp.json()


def analyze_pdf(
    api_key: str,
    model: str,
    prompt: str,
    pdf_data: bytes,
    filename: str,
    pdf_engine: str = "mistral-ocr",
    db: Database | None = None,
) -> dict:
    """Analyze a PDF, splitting into chunks if needed.

    For single-chunk PDFs, returns the response directly.
    For multi-chunk PDFs, analyzes each chunk separately then sends a
    final synthesis request to combine the results.

    ``db``, if provided, is used to cache/read OpenRouter's live model
    pricing table as a fallback cost source (see ``_cost_from_usage``).

    Returns dict with 'response', 'cost_usd', 'model', 'chunks', and
    'cost_source' ('reported', 'pricing_lookup', 'config_override', or
    'unknown').
    """
    chunks = split_pdf(pdf_data)
    total_cost = 0.0
    cost_known = True
    cost_source = "reported"

    def _accumulate(usage: dict) -> None:
        nonlocal total_cost, cost_known, cost_source
        cost, source = _cost_from_usage(usage, model, db)
        cost_source = source if cost_source == "reported" else cost_source
        if cost is None:
            cost_known = False
        else:
            total_cost += cost

    if len(chunks) == 1:
        data = _send_to_openrouter(api_key, model, prompt, chunks[0], filename, pdf_engine)
        usage = data.get("usage", {})
        cost, source = _cost_from_usage(usage, model, db)
        return {
            "response": data["choices"][0]["message"]["content"],
            "cost_usd": cost,
            "cost_source": source,
            "model": model,
            "chunks": 1,
        }

    # Multi-chunk: analyze each chunk, then synthesize
    chunk_summaries = []
    for i, chunk in enumerate(chunks):
        chunk_prompt = (
            f"This is part {i + 1} of {len(chunks)} of a datasheet.\n\n"
            f"{prompt}\n\n"
            f"Focus on extracting all relevant information from this section. "
            f"If this section doesn't contain relevant info, say so briefly."
        )
        data = _send_to_openrouter(
            api_key, model, chunk_prompt, chunk,
            f"{filename}_part{i + 1}.pdf", pdf_engine,
        )
        usage = data.get("usage", {})
        _accumulate(usage)
        chunk_summaries.append(data["choices"][0]["message"]["content"])

    # Synthesis pass — combine chunk results (text-only, no PDF)
    synthesis_prompt = (
        f"The following are summaries extracted from different sections of a "
        f"single datasheet, analyzed in {len(chunks)} parts.\n\n"
        f"Combine them into a single coherent technical summary. "
        f"Remove duplicates, resolve conflicts (later sections are more "
        f"specific), and produce the final markdown document.\n\n"
        f"Original request: {prompt}\n\n"
        + "\n\n---\n\n".join(
            f"### Part {i + 1} of {len(chunks)}:\n{s}"
            for i, s in enumerate(chunk_summaries)
        )
    )

    synth_resp = requests.post(
        OPENROUTER_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": [{"role": "user", "content": synthesis_prompt}],
            "usage": {"include": True},
        },
        timeout=300,
    )
    synth_resp.raise_for_status()
    synth_data = synth_resp.json()
    synth_usage = synth_data.get("usage", {})
    _accumulate(synth_usage)

    return {
        "response": synth_data["choices"][0]["message"]["content"],
        "cost_usd": total_cost if cost_known else None,
        "cost_source": cost_source if cost_known else "unknown",
        "model": model,
        "chunks": len(chunks),
    }


# ---------------------------------------------------------------------------
# High-level: analyze a Part
# ---------------------------------------------------------------------------

def analyze_part(
    db: Database,
    part: Part,
    prompt: str = "Summarize the key specifications from this datasheet.",
    model: str | None = None,
    pdf_data: bytes | None = None,
    pdf_engine: str = "mistral-ocr",
) -> dict:
    """Analyze a part's datasheet. Downloads PDF if not provided.

    Args:
        db: Database instance for caching results.
        part: Part object with datasheet_url.
        prompt: Analysis prompt.
        model: Override model name.
        pdf_data: Pre-downloaded PDF bytes. If None, downloads automatically.
        pdf_engine: OpenRouter PDF parser engine ('mistral-ocr', 'pdf-text', 'native').

    Returns dict with 'response', 'cost_usd', 'model', etc.
    """
    if not part.datasheet_url and not pdf_data:
        return {"error": "No datasheet URL available for this part.", "lcsc_code": part.lcsc_code}

    api_key = get_secret("openrouter_api_key")
    if not api_key:
        from bomi.config import _global_config_path
        config_path = _global_config_path()
        return {"error": f"openrouter_api_key not configured (set in {config_path} or BOMI_OPENROUTER_API_KEY env var)"}

    model = model or get_config("default_model", DEFAULT_MODEL)

    # Step 1: Get PDF bytes
    if pdf_data is None:
        pdf_data = download_pdf(part.datasheet_url)
        if pdf_data is None:
            return {
                "error": f"Could not download datasheet from {part.datasheet_url}",
                "lcsc_code": part.lcsc_code,
            }

    # Step 2: Build prompt with part context
    full_prompt = (
        f"Part: {part.lcsc_code} ({part.mfr_part} by {part.manufacturer})\n"
        f"Description: {part.description}\n\n"
        f"{prompt}"
    )
    filename = f"{part.mfr_part}_datasheet.pdf".replace("/", "_").replace(" ", "_")

    # Step 3: Analyze (with chunking if needed)
    result = analyze_pdf(api_key, model, full_prompt, pdf_data, filename, pdf_engine, db=db)

    # Step 4: Cache in database
    analysis = Analysis(
        lcsc_code=part.lcsc_code,
        method="openrouter",
        model=model,
        prompt=prompt,
        response=result["response"],
        cost_usd=result.get("cost_usd"),
    )
    analysis.id = db.save_analysis(analysis)

    result["lcsc_code"] = part.lcsc_code
    result["prompt"] = prompt
    return result


def _cost_from_usage(
    usage: dict, model: str, db: Database | None
) -> tuple[float | None, str]:
    """Determine the USD cost of a single OpenRouter call.

    Tries, in order:
      1. The actual billed cost reported by OpenRouter itself (requires
         ``usage: {include: true}`` on the request, which we always send).
      2. A live per-model rate from OpenRouter's ``/models`` endpoint,
         cached in the local database and refreshed when stale.
      3. A manual override rate from ``cost_overrides`` in config.yaml,
         for models missing from ``/models`` or when offline.

    Returns ``(cost_usd, source)`` where ``source`` is one of ``"reported"``,
    ``"pricing_lookup"``, ``"config_override"``, or ``"unknown"`` (cost_usd
    is None in the last case — an honest "we don't know" beats a guess).
    """
    # 1. Actual billed cost from the API response.
    reported = usage.get("cost")
    if reported is not None:
        try:
            return float(reported), "reported"
        except (TypeError, ValueError):
            pass

    prompt_tokens = usage.get("prompt_tokens", 0)
    completion_tokens = usage.get("completion_tokens", 0)

    # 2. Live model pricing, cached in the database.
    rates = _get_model_rates(model, db)
    if rates is not None:
        prompt_rate, completion_rate = rates
        cost = prompt_tokens * prompt_rate + completion_tokens * completion_rate
        return cost, "pricing_lookup"

    # 3. Manual override from config.yaml, e.g.:
    #   cost_overrides:
    #     anthropic/claude-sonnet-4.6: {prompt_per_1m: 3.0, completion_per_1m: 15.0}
    overrides = get_config("cost_overrides", {}) or {}
    override = overrides.get(model)
    if override:
        try:
            prompt_rate = float(override.get("prompt_per_1m", 0)) / 1_000_000
            completion_rate = float(override.get("completion_per_1m", 0)) / 1_000_000
        except (TypeError, ValueError):
            pass
        else:
            cost = prompt_tokens * prompt_rate + completion_tokens * completion_rate
            return cost, "config_override"

    print(
        f"Warning: could not determine cost for model '{model}' "
        "(no reported cost, no cached pricing, no config override). "
        "Cost will show as unknown.",
        file=sys.stderr,
    )
    return None, "unknown"


def _get_model_rates(model: str, db: Database | None) -> tuple[float, float] | None:
    """Return ``(prompt_price, completion_price)`` per-token for ``model``,
    refreshing the local OpenRouter pricing cache if it's stale or missing
    the model. Returns None if no db is available or the lookup fails.
    """
    if db is None:
        return None

    rates = db.get_model_price(model)
    age = db.get_model_pricing_age_hours()
    stale = age is None or age >= PRICING_CACHE_TTL_HOURS

    if rates is not None and not stale:
        return rates

    # Cache is missing, doesn't have this model, or is stale — try a refresh.
    try:
        pricing = fetch_openrouter_model_pricing()
    except requests.RequestException as e:
        if stale and rates is None:
            print(
                f"Warning: could not refresh OpenRouter model pricing ({e}); "
                "proceeding without a pricing cache.",
                file=sys.stderr,
            )
        elif stale:
            print(
                f"Warning: OpenRouter model pricing cache is stale "
                f"({age:.0f}h old) and refresh failed ({e}); using stale rates.",
                file=sys.stderr,
            )
        return rates  # possibly stale, possibly None

    db.save_model_pricing(pricing)
    model_prices = pricing.get(model)
    if model_prices is None:
        return None
    return model_prices["prompt"], model_prices["completion"]
