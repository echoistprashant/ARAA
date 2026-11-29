import asyncio
from unittest.mock import AsyncMock, patch
import httpx

from app.agents.exporter import ReportExporter
from app.agents.state import EvidenceItem
from app.agents.synthesizer import ReportClaim, StructuredReport
from app.agents.verifier import Verifier
from app.tools.base import ToolContext
from app.tools.fetch_url import FetchUrlInput, FetchUrlTool
from app.tools.source_loader import check_web_content_availability, load_source_file


def _build_minimal_pdf(text: str | None = None) -> bytes:
    """Builds a minimal valid PDF 1.4 file with optional text on page 1."""
    if text:
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream_data = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1")
    else:
        stream_data = b""

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_data)} >>\nstream\n".encode("latin-1")
            + stream_data
            + b"\nendstream\nendobj\n"
        ),
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf.extend(obj)

    xref_offset = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    pdf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("latin-1")
    )
    return bytes(pdf)


def test_empty_pdf_then_restored_two_runs(tmp_path):
    """Run 1: empty 0-byte PDF -> source_unavailable. Run 2: restored PDF -> verified with passage."""
    pdf_path = tmp_path / "supreme_court_brief.pdf"
    claim_text = "The Supreme Court overruled Chevron deference in Loper Bright in 2024."

    # Run 1: 0-byte empty PDF
    pdf_path.write_bytes(b"")
    loaded_1 = load_source_file(pdf_path)
    assert loaded_1.status == "unavailable"
    assert loaded_1.reason == "file is empty"

    ev_1 = EvidenceItem(
        id="ev_pdf",
        tool_name="source_loader",
        source_url=str(pdf_path),
        excerpt=loaded_1.text,
        source_status=loaded_1.status,
        unavailable_reason=loaded_1.reason,
        pages=loaded_1.pages,
        trust_level="trusted",
    )
    report = StructuredReport(
        title="Chevron Deference Audit",
        executive_summary="Audit of Loper Bright ruling.",
        claims=[ReportClaim(text=claim_text, evidence_ids=["ev_pdf"])],
        conclusion="Done.",
    )

    verifier = Verifier()
    res_1 = verifier.verify(report, [ev_1])
    md_1 = ReportExporter.to_markdown(report, res_1, [ev_1])

    assert res_1.passed is False
    assert res_1.grounding_score is None
    assert res_1.claim_details[0].status == "source_unavailable"
    assert res_1.claim_details[0].unavailable_reason == "file is empty"
    assert "Grounding Score:** N/A (1 claim source unavailable)" in md_1
    assert "source unavailable" in md_1.lower()
    assert "source unavailable: file is empty" in md_1
    assert "| [1] | supreme_court_brief.pdf | `unavailable` | source unavailable: file is empty |" in md_1
    assert str(pdf_path.parent) not in md_1

    # Run 2: same file restored with readable text
    full_sentence = "In 2024, the Supreme Court overruled Chevron deference in Loper Bright v. Raimondo."
    pdf_path.write_bytes(_build_minimal_pdf(full_sentence))
    loaded_2 = load_source_file(pdf_path)
    assert loaded_2.status == "ok"
    assert len(loaded_2.pages) == 1

    ev_2 = EvidenceItem(
        id="ev_pdf",
        tool_name="source_loader",
        source_url=str(pdf_path),
        excerpt=loaded_2.text,
        source_status=loaded_2.status,
        unavailable_reason=loaded_2.reason,
        pages=loaded_2.pages,
        trust_level="trusted",
    )
    res_2 = verifier.verify(report, [ev_2])
    md_2 = ReportExporter.to_markdown(report, res_2, [ev_2])

    assert res_2.passed is True
    assert res_2.grounding_score == 1.0
    assert res_2.claim_details[0].status == "verified"
    assert res_2.claim_details[0].supporting_passage == full_sentence
    assert res_2.claim_details[0].page_number == 1
    assert "Page 1" in md_2
    assert full_sentence in md_2
    assert "| [1] | supreme_court_brief.pdf | `trusted` |" in md_2
    assert str(pdf_path.parent) not in md_2


def test_scanned_pdf_no_text_layer_is_source_unavailable(tmp_path):
    """A valid PDF with no extractable text layer must return source_unavailable."""
    pdf_path = tmp_path / "scanned.pdf"
    pdf_path.write_bytes(_build_minimal_pdf(text=None))

    loaded = load_source_file(pdf_path)
    assert loaded.status == "unavailable"
    assert "no text layer" in (loaded.reason or "")

    ev = EvidenceItem(
        id="ev_scan",
        tool_name="source_loader",
        excerpt=loaded.text,
        source_status=loaded.status,
        unavailable_reason=loaded.reason,
        trust_level="trusted",
    )
    report = StructuredReport(
        title="Scanned PDF Test",
        executive_summary="Summary.",
        claims=[ReportClaim(text="Revenue grew 20% in 2025.", evidence_ids=["ev_scan"])],
        conclusion="Done.",
    )
    res = Verifier().verify(report, [ev])
    assert res.passed is False
    assert res.claim_details[0].status == "source_unavailable"
    assert res.claim_details[0].status != "unsupported"


def test_corrupted_file_is_source_unavailable(tmp_path):
    """A corrupted PDF or unreadable binary file must return source_unavailable."""
    bad_pdf = tmp_path / "corrupt.pdf"
    bad_pdf.write_bytes(b"%PDF-1.4\n%%%CORRUPTED_GARBAGE_BYTES\x00\xff\xfe")

    loaded = load_source_file(bad_pdf)
    assert loaded.status == "unavailable"
    assert "corrupted" in (loaded.reason or "").lower()

    ev = EvidenceItem(
        id="ev_corrupt",
        tool_name="source_loader",
        excerpt=loaded.text,
        source_status=loaded.status,
        unavailable_reason=loaded.reason,
        trust_level="trusted",
    )
    report = StructuredReport(
        title="Corrupt File Test",
        executive_summary="Summary.",
        claims=[ReportClaim(text="Some claim.", evidence_ids=["ev_corrupt"])],
        conclusion="Done.",
    )
    res = Verifier().verify(report, [ev])
    assert res.passed is False
    assert res.claim_details[0].status == "source_unavailable"


def test_error_or_paywall_page_is_source_unavailable():
    """HTTP error pages and paywall/login walls must yield source_unavailable."""
    paywall_html = "<html><body><h1>Subscribe to continue reading</h1><p>Sign in to read this article.</p></body></html>"
    mock_resp = httpx.Response(
        status_code=200,
        text=paywall_html,
        request=httpx.Request("GET", "https://example.com/article"),
    )

    with (
        patch.object(FetchUrlTool, "_validate_ssrf", return_value="https://example.com/article"),
        patch.object(httpx.AsyncClient, "get", new_callable=AsyncMock, return_value=mock_resp),
    ):
        tool = FetchUrlTool()
        result = asyncio.run(tool.execute(FetchUrlInput(url="https://example.com/article"), ToolContext(run_id="r1")))
        assert result.status == "failed"
        assert "Source unavailable" in result.content
        assert result.citations[0]["source_status"] == "unavailable"

    err_check = check_web_content_availability(503, "Service Unavailable")
    assert err_check.status == "unavailable"

    ev = EvidenceItem(
        id="ev_paywall",
        tool_name="fetch_url",
        source_url="https://example.com/article",
        excerpt="",
        source_status="unavailable",
        unavailable_reason=err_check.reason,
        trust_level="untrusted",
    )
    report = StructuredReport(
        title="Paywall Test",
        executive_summary="Summary.",
        claims=[ReportClaim(text="Article states inflation fell.", evidence_ids=["ev_paywall"])],
        conclusion="Done.",
    )
    res = Verifier().verify(report, [ev])
    assert res.passed is False
    assert res.claim_details[0].status == "source_unavailable"


def test_version_check_chevron_1984_vs_loper_bright_2024():
    """With Chevron (1984) and Loper Bright (2024), 'what applies now' cites Loper Bright and 'what applied in 1990' cites Chevron."""
    chevron_ev = EvidenceItem(
        id="ev_chevron_1984",
        tool_name="web_search",
        title="Chevron U.S.A., Inc. v. NRDC (1984)",
        excerpt="In 1984, Chevron deference required federal courts to defer to reasonable agency interpretations of ambiguous statutes.",
        source_url="https://supreme.justia.com/cases/federal/us/467/837/",
        trust_level="trusted",
    )
    loper_ev = EvidenceItem(
        id="ev_loper_2024",
        tool_name="web_search",
        title="Loper Bright Enterprises v. Raimondo (June 28, 2024)",
        excerpt="On June 28, 2024, the Supreme Court in Loper Bright v. Raimondo overruled Chevron U.S.A., Inc. v. NRDC; courts now exercise independent judgment.",
        source_url="https://www.supremecourt.gov/opinions/23pdf/22-451_7m58.pdf",
        trust_level="trusted",
    )

    report = StructuredReport(
        title="Administrative Law Deference Standards",
        executive_summary="Comparison of 1990 vs current federal agency deference rules.",
        claims=[
            ReportClaim(
                text="What applies now in 2024: courts exercise independent judgment after Loper Bright v. Raimondo overruled Chevron.",
                evidence_ids=["ev_loper_2024"],
            ),
            ReportClaim(
                text="What applied in 1990: under Chevron (1984), courts deferred to reasonable agency interpretations.",
                evidence_ids=["ev_chevron_1984"],
            ),
        ],
        conclusion="Loper Bright governs today; Chevron governed in 1990.",
    )

    res = Verifier().verify(report, [chevron_ev, loper_ev])
    assert res.passed is True
    assert res.claim_details[0].status == "verified"
    assert res.claim_details[0].evidence_ids == ["ev_loper_2024"]
    assert "2024" in (res.claim_details[0].supporting_passage or "")
    assert res.claim_details[1].status == "verified"
    assert res.claim_details[1].evidence_ids == ["ev_chevron_1984"]
    assert "1984" in (res.claim_details[1].supporting_passage or "")


def test_legal_abbreviations_preserved_in_supporting_passage():
    """Sentences containing v., U.S., No., Inc. must not be truncated prematurely."""
    ev = EvidenceItem(
        id="ev_legal",
        tool_name="web_search",
        excerpt=(
            "In Loper Bright Enterprises v. Raimondo, 603 U.S. 369, No. 22-451, "
            "the Court held that Acme Inc. may challenge agency rules."
        ),
        trust_level="trusted",
    )
    report = StructuredReport(
        title="Legal Abbreviation Test",
        executive_summary="Summary.",
        claims=[
            ReportClaim(
                text="Loper Bright Enterprises v. Raimondo held that Acme Inc. may challenge agency rules.",
                evidence_ids=["ev_legal"],
            )
        ],
        conclusion="Done.",
    )
    res = Verifier().verify(report, [ev])
    assert res.passed is True
    assert res.claim_details[0].supporting_passage == ev.excerpt
