"""The web service: upload or paste a lease, get the report back as HTML or JSON."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("multipart")

from fastapi.testclient import TestClient  # noqa: E402

from lease_abstract import web  # noqa: E402

from .conftest import LEASES, make_lease  # noqa: E402

FORFEIT = (LEASES / "04_deposit_forfeit.txt").read_bytes()
COMPLIANT = (LEASES / "01_compliant.txt").read_bytes()


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(web.create_app())


def test_health_and_form(client):
    assert client.get("/healthz").json()["status"] == "ok"
    page = client.get("/")
    assert page.status_code == 200
    assert 'enctype="multipart/form-data"' in page.text
    assert web.PRIVACY in page.text


def test_security_headers_forbid_scripts_and_caching(client):
    h = client.get("/").headers
    assert "default-src 'none'" in h["content-security-policy"]
    assert "script-src" not in h["content-security-policy"]
    assert h["cache-control"] == "no-store"
    assert h["x-content-type-options"] == "nosniff"


def test_upload_reports_violations(client):
    r = client.post("/analyse", files={"file": ("lease.txt", FORFEIT, "text/plain")})
    assert r.status_code == 200
    assert "2 problems found, 1 serious" in r.text
    assert "UNFAIR-DEPOSIT-FORFEIT" in r.text
    assert "Fix:" in r.text
    assert "Summary for the tenant" in r.text


def test_report_page_hides_identifiers_but_api_keeps_them(client):
    page = client.post("/analyse", files={"file": ("lease.txt", FORFEIT, "text/plain")})
    assert "8802145126984" not in page.text  # the tenant's ID number in the demo lease
    assert "072 118 3390" not in page.text
    assert "Johan Botha" in page.text  # names are needed to read the report
    api = client.post("/api/analyse", files={"file": ("lease.txt", FORFEIT, "text/plain")})
    assert "8802145126984" in api.text


def test_compliant_lease_says_no_problems(client):
    r = client.post("/analyse", files={"file": ("ok.txt", COMPLIANT, "text/plain")})
    assert r.status_code == 200
    assert "No problems found" in r.text
    assert "not a guarantee" in r.text


def test_pasted_text_and_landlord_audience(client):
    r = client.post("/analyse", data={"text": make_lease(), "audience": "landlord"})
    assert r.status_code == 200
    assert "Summary for the landlord" in r.text
    assert "pasted lease" in r.text


def test_file_wins_over_pasted_text(client):
    r = client.post(
        "/analyse",
        files={"file": ("lease.txt", FORFEIT, "text/plain")},
        data={"text": make_lease()},
    )
    assert "UNFAIR-DEPOSIT-FORFEIT" in r.text


def test_empty_submission_returns_form_with_error(client):
    r = client.post("/analyse", data={"text": "too short"})
    assert r.status_code == 422
    assert 'role="alert"' in r.text
    assert "too short" in r.text  # what the user typed is kept in the form


def test_oversized_upload_rejected(client, monkeypatch):
    monkeypatch.setattr(web, "MAX_UPLOAD_BYTES", 1000)
    r = client.post("/analyse", files={"file": ("big.txt", b"x" * 5000, "text/plain")})
    assert r.status_code == 413
    assert "larger than" in r.text


def test_binary_upload_rejected(client):
    r = client.post("/analyse", files={"file": ("lease.docx", b"PK\x03\x04\x00\x00" * 200)})
    assert r.status_code == 415
    assert "not supported" in r.text


def test_broken_pdf_gives_readable_error(client):
    r = client.post("/analyse", files={"file": ("lease.pdf", b"%PDF-1.4 not really a pdf" * 20)})
    assert r.status_code in (400, 415)  # 415 when the [pdf] extra is not installed
    assert 'role="alert"' in r.text


def test_lease_content_is_escaped(client):
    hostile = make_lease(landlord="<script>alert(1)</script> Thabo Nkosi, of 1 Hill Street, Durban, 4001.")
    r = client.post("/analyse", data={"text": hostile})
    assert r.status_code == 200
    assert "<script>" not in r.text


def test_hostile_filename_is_escaped_and_stripped_of_path(client):
    r = client.post("/analyse", files={"file": ('../../<b>x</b>.txt', FORFEIT, "text/plain")})
    assert r.status_code == 200
    assert "<b>x</b>" not in r.text
    assert "../" not in r.text


def test_api_returns_abstract_report_and_summaries(client):
    r = client.post("/api/analyse", files={"file": ("lease.txt", FORFEIT, "text/plain")})
    assert r.status_code == 200
    body = r.json()
    assert body["counts"]["violations"] == 2
    assert body["abstract"]["rent"]["value"]["amount_zar"] == 7250.0
    assert "clauses" not in body["abstract"]
    assert {f["rule_id"] for f in body["report"]["findings"]} >= {"UNFAIR-DEPOSIT-FORFEIT"}
    assert body["summary"]["tenant"].startswith("Summary for the tenant")
    assert body["summary"]["landlord"].startswith("Summary for the landlord")
    assert body["disclaimer"] == web.DISCLAIMER


def test_api_error_is_json(client):
    r = client.post("/api/analyse", data={"text": ""})
    assert r.status_code == 422
    assert "detail" in r.json()


def test_pdf_upload_round_trip(client):
    pytest.importorskip("pdfplumber")
    reportlab = pytest.importorskip("reportlab.pdfgen.canvas")
    import io

    buf = io.BytesIO()
    c = reportlab.Canvas(buf)
    y = 800
    for line in FORFEIT.decode("utf-8").splitlines():
        c.drawString(40, y, line[:110])
        y -= 12
        if y < 40:
            c.showPage()
            y = 800
    c.save()
    r = client.post("/analyse", files={"file": ("lease.pdf", buf.getvalue(), "application/pdf")})
    assert r.status_code == 200
    assert "UNFAIR-DEPOSIT-FORFEIT" in r.text


def test_scanned_pdf_explains_itself(client):
    pytest.importorskip("pdfplumber")
    reportlab = pytest.importorskip("reportlab.pdfgen.canvas")
    import io

    buf = io.BytesIO()
    c = reportlab.Canvas(buf)
    c.rect(10, 10, 100, 100)  # a page with no text layer, like a scan
    c.save()
    r = client.post("/analyse", files={"file": ("scan.pdf", buf.getvalue(), "application/pdf")})
    assert r.status_code == 422
    assert "scan" in r.text


def test_serve_subcommand_is_registered():
    from lease_abstract.cli import build_parser

    args = build_parser().parse_args(["serve", "--port", "9001"])
    assert (args.command, args.host, args.port) == ("serve", "127.0.0.1", 9001)
