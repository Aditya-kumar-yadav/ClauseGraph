"""Tests for cross-platform OCR, layout-aware PDF extraction, and section-aware clause chunking."""

from __future__ import annotations

import io
import json

import pymupdf
from PIL import Image, ImageDraw

from clausegraph import llm_client
from clausegraph.ingest import _extract_pdf_pages, parse_freeform_document, parse_uploaded_bytes


def _render_text_png(lines: list[str], width: int = 1100, line_h: int = 38) -> bytes:
    height = max(240, 80 + len(lines) * line_h)
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    y = 32
    for ln in lines:
        draw.text((40, y), ln, fill=(15, 15, 15))
        y += line_h
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_nda_section_chunking_skips_headers_and_infers_modal_actor_action() -> None:
    nda_text = (
        "NON-DISCLOSURE\n\n"
        "CONFIDENTIAL INFORMATION\n\n"
        "Receiving Party shall not disclose any Confidential Information\n"
        "to any unauthorized third party without prior written consent.\n\n"
        "RETURN OF MATERIAL\n\n"
        "Receiving Party must return all Confidential Material within 10 days.\n"
    )
    doc = parse_freeform_document(nda_text, file_name="nda_scan.png", page_num=1)

    # Bare headers like NON-DISCLOSURE must NOT emit standalone L1-L1 clauses
    assert len(doc.clauses) == 2
    first, second = doc.clauses[0], doc.clauses[1]

    assert first.title == "CONFIDENTIAL INFORMATION"
    assert first.section == "CONFIDENTIAL INFORMATION"
    assert first.start_line == 5 and first.end_line == 6
    assert first.effect == "DENY"
    assert "WrittenCISOApproval" in first.requires
    assert "ReceivingParty" in first.actors
    assert "Customer" not in first.actors
    assert "ManageCyberRisk" not in first.actions

    assert second.title == "RETURN OF MATERIAL"
    assert second.start_line == 10 and second.end_line == 10
    assert "ReceivingParty" in second.actors


def test_rapidocr_offline_pipeline_parses_nda_image(monkeypatch) -> None:
    monkeypatch.setenv("COVEXCODE_API_KEY", "")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    llm_client._OCR_CACHE.clear()
    llm_client._OCR_STRUCTURED_CACHE.clear()

    png_bytes = _render_text_png(
        [
            "NON-DISCLOSURE",
            "",
            "CONFIDENTIAL INFORMATION",
            "Receiving Party shall not disclose Confidential Information without written consent.",
        ]
    )
    res = llm_client.call_vision_structured(png_bytes, "nda_photo.png")
    assert res["ocr_engine"] in ("rapidocr", "windows_ocr")
    assert "Receiving Party" in res["text"] or "Confidential" in res["text"]

    doc = parse_uploaded_bytes(png_bytes, "nda_photo.png")
    assert len(doc.clauses) >= 1
    assert all(c.title.upper() != "NON-DISCLOSURE" for c in doc.clauses)
    assert any(c.effect == "DENY" for c in doc.clauses)


def test_vision_structured_json_schema_priority(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key")
    monkeypatch.setenv("COVEXCODE_API_KEY", "")
    monkeypatch.setenv("CLAUSEGRAPH_LLM_PROVIDER", "openai")
    llm_client._OCR_CACHE.clear()
    llm_client._OCR_STRUCTURED_CACHE.clear()

    payload = {
        "verbatim_text": "PARTIES\n\nReceiving Party shall not disclose Proprietary Data without WrittenCISOApproval.",
        "clauses": [
            {
                "id": "NDA-1",
                "title": "Non-Disclosure Obligation",
                "effect": "DENY",
                "actors": ["ReceivingParty"],
                "actions": ["DiscloseProprietaryData"],
                "requires": ["WrittenCISOApproval"],
                "unless": [],
                "overrides": ["BASE-1"],
                "verbatim_quote": "Receiving Party shall not disclose Proprietary Data without WrittenCISOApproval.",
                "section": "PARTIES",
                "line_start": 3,
                "line_end": 4,
            }
        ],
    }

    monkeypatch.setattr(
        llm_client,
        "_post_json",
        lambda *args, **kwargs: {"choices": [{"message": {"content": json.dumps(payload)}}]},
    )

    doc = parse_uploaded_bytes(b"fake-image-bytes", "structured_nda.png")
    assert len(doc.clauses) == 1
    cl = doc.clauses[0]
    assert cl.id == "NDA-1"
    assert cl.effect == "DENY"
    assert cl.actors == ["ReceivingParty"]
    assert cl.actions == ["DiscloseProprietaryData"]
    assert cl.line_ref == "L3-L4"
    assert cl.overrides[0].target_id == "BASE-1"


def test_pymupdf_layout_extraction_and_scanned_pdf_fallback(monkeypatch) -> None:
    # 1. Digital PDF preserves headings & clause blocks in reading order
    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page()
    page.insert_text((72, 72), "SECURITY POLICY", fontsize=14)
    page.insert_text((72, 110), "Vendors must encrypt all customer backups before transit.", fontsize=11)
    digital_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    pages = _extract_pdf_pages(digital_bytes, file_name="digital.pdf")
    assert len(pages) == 1
    assert "SECURITY POLICY" in pages[0][1]
    assert "Vendors must encrypt" in pages[0][1]

    # 2. Image-only scanned PDF page triggers offline OCR automatically
    scanned_png = _render_text_png(["Scanned Contract", "Contractors must not export customer PII."])
    scan_pdf = pymupdf.open()
    sp = scan_pdf.new_page(width=1100, height=300)
    sp.insert_image(sp.rect, stream=scanned_png)
    scanned_bytes = scan_pdf.tobytes()
    scan_pdf.close()

    monkeypatch.setenv("COVEXCODE_API_KEY", "")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    llm_client._OCR_CACHE.clear()
    llm_client._OCR_STRUCTURED_CACHE.clear()

    scanned_pages = _extract_pdf_pages(scanned_bytes, file_name="scanned.pdf")
    assert len(scanned_pages) == 1
    assert "export" in scanned_pages[0][1].lower() or "contractor" in scanned_pages[0][1].lower()
