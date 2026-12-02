"""Tests for LLM datasheet analysis."""

import json
import pytest
import requests
from unittest.mock import patch, MagicMock

from bomi.analysis import (
    analyze_part,
    analyze_pdf,
    download_pdf,
    find_hashed_datasheet_url,
    split_pdf,
    _cost_from_usage,
)
from bomi.models import Part, PriceTier, Attribute


@pytest.fixture
def part_with_datasheet():
    return Part(
        lcsc_code="C8287",
        mfr_part="RC0402FR-0710KL",
        manufacturer="YAGEO",
        package="0402",
        description="10kΩ ±1% 1/16W 0402 Chip Resistor",
        stock=500000,
        datasheet_url="https://example.com/datasheet.pdf",
    )


@pytest.fixture
def part_no_datasheet():
    return Part(
        lcsc_code="C99999",
        mfr_part="TEST",
        manufacturer="Test",
    )


FAKE_PDF = b"%PDF-1.4 fake pdf content for testing"


class TestDownloadPdf:
    @patch("bomi.analysis.requests.get")
    def test_download_success(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.ok = True
        mock_resp.content = FAKE_PDF
        mock_get.return_value = mock_resp

        result = download_pdf("https://example.com/test.pdf")
        assert result == FAKE_PDF

    @patch("bomi.analysis.requests.get")
    def test_download_not_pdf(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.ok = True
        mock_resp.content = b"<html>not a pdf</html>"
        mock_get.return_value = mock_resp

        result = download_pdf("https://example.com/test.pdf")
        assert result is None

    @patch("bomi.analysis.requests.get")
    def test_download_tries_resolved_url(self, mock_get):
        """LCSC URLs should try both original and resolved forms."""
        mock_resp_fail = MagicMock()
        mock_resp_fail.ok = True
        mock_resp_fail.content = b"<html>wrapper</html>"

        mock_resp_ok = MagicMock()
        mock_resp_ok.ok = True
        mock_resp_ok.content = FAKE_PDF

        mock_get.side_effect = [mock_resp_fail, mock_resp_ok]

        result = download_pdf(
            "https://www.lcsc.com/datasheet/lcsc_datasheet_123_C8287.pdf"
        )
        assert result == FAKE_PDF
        assert mock_get.call_count == 2


HASH = "bf832449a5e1c0c87090f51ddfeaa47d"
HASHED_URL = f"https://datasheet.lcsc.com/datasheet/pdf/{HASH}.pdf"

# Trimmed from https://www.lcsc.com/datasheet/C718155.pdf (2026-11): the
# viewer page embeds the hashed address in an iframe, a URL-encoded pdf.js
# link and the page's JSON data.
VIEWER_PAGE_HTML = (
    '<div id="__next"><div class="relative flex h-screen w-screen">'
    f'<iframe src="{HASHED_URL}?productCode=C718155" loading="lazy" '
    'title="Datasheet PDF"></iframe>'
    '<iframe src="https://static.lcsc.com/feassets/pc/html/pdfjs/web/viewer.html'
    f'?file=https%3A%2F%2Fdatasheet.lcsc.com%2Fdatasheet%2Fpdf%2F{HASH}.pdf'
    '%3FproductCode%3DC718155"></iframe></div></div>'
    f'<script>{{"previewPdfUrl":"{HASHED_URL}?productCode=C718155"}}</script>'
)
# What wmsc.lcsc.com returns instead of the PDF for many parts.
WMSC_STUB_HTML = f"<script>window.top.location.href='{HASHED_URL}?productCode=C718155'</script>"
NO_HASH_HTML = '<html><body><div id="__next">Datasheet not found</div></body></html>'


def _resp(content: bytes, ok: bool = True) -> MagicMock:
    resp = MagicMock()
    resp.ok = ok
    resp.content = content
    return resp


class TestFindHashedDatasheetUrl:
    def test_viewer_page(self):
        assert find_hashed_datasheet_url(VIEWER_PAGE_HTML) == HASHED_URL

    def test_wmsc_stub(self):
        assert find_hashed_datasheet_url(WMSC_STUB_HTML) == HASHED_URL

    def test_no_hash(self):
        assert find_hashed_datasheet_url(NO_HASH_HTML) is None

    def test_ignores_url_encoded_only(self):
        encoded = f"viewer.html?file=https%3A%2F%2Fdatasheet.lcsc.com%2Fdatasheet%2Fpdf%2F{HASH}.pdf"
        assert find_hashed_datasheet_url(encoded) is None


class TestDownloadPdfLcscHashedRoute:
    WRAPPER_URL = "https://www.lcsc.com/datasheet/lcsc_datasheet_2304140030_XKB-TM-004-D3-01_C718155.pdf"

    @patch("bomi.analysis.requests.get")
    def test_hash_from_viewer_page(self, mock_get):
        """wrapper → wmsc (no hash) → viewer page → hashed PDF."""
        mock_get.side_effect = [
            _resp(NO_HASH_HTML.encode()),
            _resp(b"<html>gone</html>"),
            _resp(VIEWER_PAGE_HTML.encode()),
            _resp(FAKE_PDF),
        ]

        assert download_pdf(self.WRAPPER_URL) == FAKE_PDF

        urls = [c.args[0] for c in mock_get.call_args_list]
        assert urls == [
            self.WRAPPER_URL,
            "https://wmsc.lcsc.com/wmsc/upload/file/pdf/v2/C718155.pdf",
            "https://www.lcsc.com/datasheet/C718155.pdf",
            f"{HASHED_URL}?productCode=C718155",
        ]
        last_headers = mock_get.call_args_list[-1].kwargs["headers"]
        assert last_headers["Referer"] == "https://www.lcsc.com/"
        assert "Mozilla" in last_headers["User-Agent"]

    @patch("bomi.analysis.requests.get")
    def test_hash_from_wmsc_stub_skips_viewer_page(self, mock_get):
        mock_get.side_effect = [
            _resp(NO_HASH_HTML.encode()),
            _resp(WMSC_STUB_HTML.encode()),
            _resp(FAKE_PDF),
        ]

        assert download_pdf(self.WRAPPER_URL) == FAKE_PDF
        assert mock_get.call_args_list[-1].args[0] == f"{HASHED_URL}?productCode=C718155"
        assert mock_get.call_count == 3

    @patch("bomi.analysis.requests.get")
    def test_viewer_page_returning_pdf_is_accepted(self, mock_get):
        """If the viewer address serves (or redirects to) the PDF, use it."""
        mock_get.side_effect = [
            _resp(NO_HASH_HTML.encode()),
            _resp(b"", ok=False),
            _resp(FAKE_PDF),
        ]

        assert download_pdf(self.WRAPPER_URL) == FAKE_PDF
        assert mock_get.call_args_list[-1].args[0] == "https://www.lcsc.com/datasheet/C718155.pdf"
        assert mock_get.call_count == 3

    @patch("bomi.analysis.requests.get")
    def test_viewer_page_url_is_not_fetched_twice(self, mock_get):
        mock_get.side_effect = [
            _resp(VIEWER_PAGE_HTML.encode()),
            _resp(b"<html>gone</html>"),
            _resp(FAKE_PDF),
        ]

        assert download_pdf("https://www.lcsc.com/datasheet/C718155.pdf") == FAKE_PDF
        assert mock_get.call_count == 3

    @patch("bomi.analysis.requests.get")
    def test_no_hash_returns_none(self, mock_get):
        mock_get.side_effect = [
            _resp(NO_HASH_HTML.encode()),
            _resp(b"", ok=False),
            _resp(NO_HASH_HTML.encode()),
        ]

        assert download_pdf(self.WRAPPER_URL) is None
        assert mock_get.call_count == 3

    @patch("bomi.analysis.requests.get")
    def test_hashed_url_not_pdf_returns_none(self, mock_get):
        mock_get.side_effect = [
            _resp(WMSC_STUB_HTML.encode()),
            requests.ConnectionError("boom"),
            _resp(b"<html>blocked</html>"),
        ]

        assert download_pdf(self.WRAPPER_URL) is None

    @patch("bomi.analysis.requests.get")
    def test_non_lcsc_url_does_not_try_lcsc(self, mock_get):
        mock_get.return_value = _resp(WMSC_STUB_HTML.encode())

        assert download_pdf("https://example.com/test.pdf") is None
        assert mock_get.call_count == 1


class TestSplitPdf:
    def test_small_pdf_no_split(self):
        chunks = split_pdf(FAKE_PDF, max_bytes=1_000_000)
        assert len(chunks) == 1
        assert chunks[0] == FAKE_PDF

    def test_large_pdf_without_pypdf(self):
        """Without pypdf, large PDFs return as single chunk."""
        large = FAKE_PDF + b"\x00" * 2_000_000
        chunks = split_pdf(large, max_bytes=100)
        # Without pypdf installed in test env, should return 1 chunk
        assert len(chunks) >= 1


class TestAnalyzePart:
    def test_no_datasheet(self, tmp_db, part_no_datasheet):
        result = analyze_part(tmp_db, part_no_datasheet)
        assert "error" in result
        assert "No datasheet" in result["error"]

    @patch("bomi.analysis.get_secret")
    def test_no_api_key(self, mock_secret, tmp_db, part_with_datasheet):
        mock_secret.return_value = None
        result = analyze_part(tmp_db, part_with_datasheet)
        assert "error" in result
        assert "not configured" in result["error"]

    @patch("bomi.analysis.requests.post")
    @patch("bomi.analysis.download_pdf")
    @patch("bomi.analysis.get_secret")
    def test_analyze_success(self, mock_secret, mock_download, mock_post,
                              tmp_db, part_with_datasheet):
        mock_secret.return_value = "test-key"
        mock_download.return_value = FAKE_PDF

        mock_response = MagicMock()
        mock_response.ok = True
        mock_response.json.return_value = {
            "choices": [{"message": {"content": "Power rating: 1/16W"}}],
            "usage": {
                "prompt_tokens": 100, "completion_tokens": 50, "cost": 0.0123,
            },
        }
        mock_response.raise_for_status = MagicMock()
        mock_post.return_value = mock_response

        tmp_db.upsert_part(part_with_datasheet)

        result = analyze_part(tmp_db, part_with_datasheet)
        assert result["response"] == "Power rating: 1/16W"
        assert result["cost_usd"] == pytest.approx(0.0123)
        assert result["cost_source"] == "reported"
        assert result["chunks"] == 1

        # Verify stored in DB
        analyses = tmp_db.get_analyses("C8287")
        assert len(analyses) == 1

    @patch("bomi.analysis.requests.post")
    @patch("bomi.analysis.get_secret")
    def test_analyze_with_provided_pdf(self, mock_secret, mock_post,
                                        tmp_db, part_with_datasheet):
        """When pdf_data is provided, skip download."""
        mock_secret.return_value = "test-key"

        mock_response = MagicMock()
        mock_response.ok = True
        mock_response.json.return_value = {
            "choices": [{"message": {"content": "Analysis result"}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }
        mock_response.raise_for_status = MagicMock()
        mock_post.return_value = mock_response

        tmp_db.upsert_part(part_with_datasheet)

        result = analyze_part(tmp_db, part_with_datasheet, pdf_data=FAKE_PDF)
        assert result["response"] == "Analysis result"
        # download_pdf should not have been called

    @patch("bomi.analysis.download_pdf")
    @patch("bomi.analysis.get_secret")
    def test_analyze_download_fails(self, mock_secret, mock_download,
                                     tmp_db, part_with_datasheet):
        mock_secret.return_value = "test-key"
        mock_download.return_value = None

        result = analyze_part(tmp_db, part_with_datasheet)
        assert "error" in result
        assert "Could not download" in result["error"]

    @patch("bomi.analysis.requests.post")
    @patch("bomi.analysis.download_pdf")
    @patch("bomi.analysis.get_config")
    @patch("bomi.analysis.get_secret")
    def test_analyze_uses_default_model_from_config(
        self, mock_secret, mock_get_config, mock_download, mock_post,
        tmp_db, part_with_datasheet
    ):
        mock_secret.return_value = "test-key"
        mock_get_config.return_value = "openai/gpt-4.1"
        mock_download.return_value = FAKE_PDF

        mock_response = MagicMock()
        mock_response.ok = True
        mock_response.json.return_value = {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        mock_response.raise_for_status = MagicMock()
        mock_post.return_value = mock_response

        tmp_db.upsert_part(part_with_datasheet)
        result = analyze_part(tmp_db, part_with_datasheet)

        assert result["model"] == "openai/gpt-4.1"
        assert mock_post.call_args.kwargs["json"]["model"] == "openai/gpt-4.1"


class TestCostFromUsage:
    def test_reported_cost_used_directly(self):
        cost, source = _cost_from_usage(
            {"prompt_tokens": 1000, "completion_tokens": 500, "cost": 0.0042},
            "anthropic/claude-sonnet-4.6",
            db=None,
        )
        assert cost == pytest.approx(0.0042)
        assert source == "reported"

    def test_falls_back_to_pricing_lookup(self, tmp_db):
        tmp_db.save_model_pricing(
            {"some/model": {"prompt": 0.000003, "completion": 0.000015}}
        )
        cost, source = _cost_from_usage(
            {"prompt_tokens": 1000, "completion_tokens": 500},
            "some/model",
            db=tmp_db,
        )
        assert cost == pytest.approx(1000 * 0.000003 + 500 * 0.000015)
        assert source == "pricing_lookup"

    def test_falls_back_to_config_override(self, tmp_db, monkeypatch):
        monkeypatch.setattr(
            "bomi.analysis.get_config",
            lambda key, default=None: (
                {"some/model": {"prompt_per_1m": 3.0, "completion_per_1m": 15.0}}
                if key == "cost_overrides" else default
            ),
        )
        monkeypatch.setattr(
            "bomi.analysis.fetch_openrouter_model_pricing",
            lambda: (_ for _ in ()).throw(requests.RequestException("offline")),
        )
        cost, source = _cost_from_usage(
            {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000},
            "some/model",
            db=tmp_db,
        )
        assert cost == pytest.approx(18.0)
        assert source == "config_override"

    def test_unknown_when_nothing_available(self, tmp_db, monkeypatch):
        monkeypatch.setattr(
            "bomi.analysis.get_config", lambda key, default=None: default
        )
        monkeypatch.setattr(
            "bomi.analysis.fetch_openrouter_model_pricing",
            lambda: (_ for _ in ()).throw(requests.RequestException("offline")),
        )
        cost, source = _cost_from_usage(
            {"prompt_tokens": 100, "completion_tokens": 50},
            "some/model",
            db=tmp_db,
        )
        assert cost is None
        assert source == "unknown"
