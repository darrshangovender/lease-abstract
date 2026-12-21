"""A thin web front end: upload or paste a lease, get the compliance report back.

    pip install 'lease-abstract[web]'        # add [pdf] to accept PDF uploads
    lease-abstract serve --port 8000

Design constraints, in order of importance:

* **Nothing is stored.** The upload is read into memory, analysed and discarded when the
  response is sent. There is no database, no upload directory and no cache.
* **Nothing about the lease is logged.** This module logs no request content, and the
  package logger already redacts PII (see :mod:`lease_abstract.privacy`).
* **Offline.** The service runs the rules-only pipeline; no model is called, so no lease
  text leaves the machine it runs on.
* **Identifiers stay off the page.** ID numbers, phone numbers, emails and bank details in
  quoted lease wording are shown as placeholders in the HTML report, because reports get
  printed and forwarded. (The JSON API returns the abstract unredacted, like the CLI.)
* **No scripts.** Pages are static HTML and CSS under a Content-Security-Policy that
  forbids script execution, and every value taken from the lease is HTML-escaped.

Routes: ``GET /`` (form), ``POST /analyse`` (HTML report), ``POST /api/analyse`` (JSON),
``GET /healthz``.
"""

from __future__ import annotations

from dataclasses import dataclass
from html import escape
from typing import Annotated, Literal

from . import __version__
from .compliance.engine import ComplianceEngine, ComplianceReport
from .compliance.rules import Finding
from .extract.pipeline import Pipeline
from .loader import PDFSupportMissing, load_pdf_bytes
from .privacy import Redactor
from .schema import LeaseAbstract
from .summary import Summariser, fmt_zar

try:
    from fastapi import FastAPI, File, Form, HTTPException, UploadFile
    from fastapi.responses import HTMLResponse, JSONResponse
except ImportError as exc:  # pragma: no cover - depends on optional extra
    raise ImportError(
        "The web service needs the optional extra: pip install 'lease-abstract[web]'"
    ) from exc

Audience = Literal["tenant", "landlord"]

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
# Below this many characters there is no lease to analyse; a scanned PDF typically
# yields zero text, and that deserves a clearer message than an empty report.
MIN_TEXT_CHARS = 200

DISCLAIMER = (
    "This is software, not legal advice. It reports where the wording of a lease appears to "
    "fall short of South African rental law. Have an attorney or the Rental Housing Tribunal "
    "confirm anything you intend to act on."
)
PRIVACY = (
    "Your lease is analysed in memory and discarded as soon as this page is sent. It is not "
    "stored, not logged and not sent to any AI model or third party."
)


class LeaseInputError(ValueError):
    """The upload cannot be analysed. ``str(exc)`` is safe to show to the user."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class Analysis:
    abstract: LeaseAbstract
    report: ComplianceReport

    def summary(self, audience: Audience) -> str:
        return Summariser(self.abstract, self.report).render(audience)

    def as_dict(self) -> dict:
        return {
            "abstract": self.abstract.model_dump(mode="json", exclude={"clauses"}),
            "report": self.report.model_dump(mode="json"),
            "counts": {
                "violations": len(self.report.violations()),
                "pending": len(self.report.pending()),
                "advisories": len(self.report.advisories()),
            },
            "missing_fields": self.abstract.missing(),
            "summary": {"tenant": self.summary("tenant"), "landlord": self.summary("landlord")},
            "disclaimer": DISCLAIMER,
        }


def analyse_text(text: str, source_name: str = "lease") -> Analysis:
    """Run the offline pipeline and the compliance rules over lease text."""
    abstract = Pipeline().run(text, source_name=source_name)
    return Analysis(abstract=abstract, report=ComplianceEngine().run(abstract, text))


def text_from_input(filename: str | None, data: bytes | None, pasted: str) -> tuple[str, str]:
    """Turn an upload or pasted text into ``(lease_text, source_name)``.

    An uploaded file wins over pasted text. Raises :class:`LeaseInputError` with a message
    written for the person at the keyboard.
    """
    if data:
        if len(data) > MAX_UPLOAD_BYTES:
            limit_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
            raise LeaseInputError(f"That file is larger than {limit_mb} MB.", 413)
        name = (filename or "lease").replace("\\", "/").rsplit("/", 1)[-1] or "lease"
        if data[:5] == b"%PDF-" or name.lower().endswith(".pdf"):
            try:
                text = load_pdf_bytes(data)
            except PDFSupportMissing as exc:
                raise LeaseInputError(
                    "PDF upload is not enabled on this server. Paste the lease text instead.",
                    415,
                ) from exc
            except Exception as exc:  # pdfminer raises many types on a damaged file
                raise LeaseInputError(
                    "That PDF could not be read. It may be damaged or password-protected."
                ) from exc
            if len(text.strip()) < MIN_TEXT_CHARS:
                raise LeaseInputError(
                    "No text was found in that PDF. It is probably a scan or a photo, which "
                    "this tool cannot read yet. Upload a PDF with selectable text, or paste "
                    "the lease text.",
                    422,
                )
        elif b"\x00" in data[:4096]:
            raise LeaseInputError(
                "That file type is not supported. Upload a PDF or a plain-text file, or "
                "paste the lease text (from Word: select all, copy, paste).",
                415,
            )
        else:
            text = data.decode("utf-8", errors="replace")
    else:
        name, text = "pasted lease", pasted

    if len(text.strip()) < MIN_TEXT_CHARS:
        raise LeaseInputError("Upload a lease or paste its full text to get a report.", 422)
    return text, name


# --------------------------------------------------------------------------- HTML

_CSS = """
:root{--ink:#16202a;--mute:#5b6875;--line:#dfe4ea;--bg:#f6f7f9;--card:#fff;--brand:#0b5d4b;
--high:#b3261e;--medium:#a15c00;--low:#5b6875;--ok:#0b6b3a}
*{box-sizing:border-box}
body{margin:0;font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--ink);background:var(--bg)}
main{max-width:860px;margin:0 auto;padding:24px 16px 56px}
h1{font-size:1.6rem;margin:0 0 4px}
h2{font-size:1.15rem;margin:0 0 12px}
p{margin:0 0 12px}
.lede{color:var(--mute);margin-bottom:20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:20px;margin-bottom:16px}
label{display:block;font-weight:600;margin-bottom:6px}
textarea,input[type=file]{width:100%;font:inherit;padding:10px;border:1px solid var(--line);border-radius:8px;background:#fff}
textarea{min-height:180px;resize:vertical}
.or{color:var(--mute);margin:14px 0;text-align:center}
fieldset{border:0;padding:0;margin:16px 0}
legend{font-weight:600;padding:0;margin-bottom:6px}
.radio{display:inline-block;font-weight:400;margin-right:20px}
button,.button{display:inline-block;font:inherit;font-weight:600;color:#fff;background:var(--brand);border:0;border-radius:8px;padding:12px 22px;cursor:pointer;text-decoration:none}
.small{font-size:.875rem;color:var(--mute)}
.error{border-color:var(--high);color:var(--high);font-weight:600}
.verdict{border-left:6px solid var(--ok)}
.verdict.bad{border-left-color:var(--high)}
.verdict strong{font-size:1.2rem}
.finding{border-top:1px solid var(--line);padding:14px 0}
.finding:first-of-type{border-top:0;padding-top:0}
.tag{display:inline-block;font-size:.75rem;font-weight:700;letter-spacing:.03em;text-transform:uppercase;color:#fff;border-radius:4px;padding:2px 8px;margin-right:8px;background:var(--low)}
.tag.high{background:var(--high)}.tag.medium{background:var(--medium)}.tag.pending{background:#35507a}
.law{color:var(--mute);font-size:.875rem}
.fix{background:#eef6f2;border-radius:6px;padding:8px 12px;margin:8px 0 0}
pre{white-space:pre-wrap;font:inherit;margin:0}
table{width:100%;border-collapse:collapse}
th,td{text-align:left;vertical-align:top;padding:8px 6px;border-top:1px solid var(--line)}
th{width:9.5em;font-weight:600}
td .small{display:block}
footer{margin-top:24px}
@media print{body{background:#fff}.noprint{display:none}.card{border:0;padding:8px 0}}
"""

_SEVERITY_WORD = {"high": "Serious", "medium": "Important", "low": "Minor", "info": "Note"}
_FIELD_LABEL = {
    "landlord": "Landlord",
    "tenant": "Tenant",
    "premises": "Premises",
    "term": "Term",
    "rent": "Rent",
    "escalation": "Escalation",
    "deposit": "Deposit",
    "notice": "Notice",
    "maintenance": "Maintenance",
    "penalties": "Penalties",
    "special_clauses": "Special clauses",
}


_REDACTOR = Redactor()


def _quote(text: str | None) -> str:
    """Escape lease wording for the page, with ID numbers, phone numbers, emails and bank
    details replaced by placeholders: a report gets printed and forwarded, and nobody
    reading it needs the tenant's ID number to follow a finding."""
    return escape(_REDACTOR.redact(text or "")[0])


def _page(title: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="robots" content="noindex">'
        f"<title>{escape(title)}</title><style>{_CSS}</style></head><body><main>{body}"
        f'<footer class="small"><p>{escape(DISCLAIMER)}</p>'
        f"<p>lease-abstract {escape(__version__)}</p></footer></main></body></html>"
    )


def render_form(error: str | None = None, pasted: str = "", audience: Audience = "tenant") -> str:
    err = f'<div class="card error" role="alert">{escape(error)}</div>' if error else ""
    checked = {a: " checked" if a == audience else "" for a in ("tenant", "landlord")}
    limit_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
    body = f"""
<h1>Check a South African residential lease</h1>
<p class="lede">Upload a lease and see, clause by clause, where it falls short of the Rental
Housing Act, the Consumer Protection Act and POPIA, with the wording to fix it.</p>
{err}
<form class="card" method="post" action="/analyse" enctype="multipart/form-data">
  <label for="file">Upload the lease</label>
  <input id="file" name="file" type="file" accept=".pdf,.txt,application/pdf,text/plain">
  <p class="small">PDF with selectable text, or a plain-text file. Up to {limit_mb} MB.</p>
  <p class="or">or</p>
  <label for="text">Paste the lease text</label>
  <textarea id="text" name="text" placeholder="Paste the full lease here">{escape(pasted)}</textarea>
  <fieldset>
    <legend>Write the summary for</legend>
    <label class="radio"><input type="radio" name="audience" value="tenant"{checked["tenant"]}> the tenant</label>
    <label class="radio"><input type="radio" name="audience" value="landlord"{checked["landlord"]}> the landlord or agent</label>
  </fieldset>
  <button type="submit">Check this lease</button>
</form>
<p class="small">{escape(PRIVACY)}</p>
"""
    return _page("Check a lease", body)


def _field_value(value: object) -> str:
    if isinstance(value, list):
        return "<br>".join(escape(str(v)) for v in value)
    if hasattr(value, "model_dump"):
        parts = []
        for key, val in value.model_dump(mode="json", exclude_none=True).items():
            if key == "amount_zar":
                key, val = "amount", fmt_zar(val)
            if isinstance(val, bool):
                val = "yes" if val else "no"
            elif isinstance(val, list):
                val = "; ".join(str(v) for v in val)
            parts.append(f"{escape(key.replace('_', ' '))}: {escape(str(val))}")
        return "<br>".join(parts)
    return escape(str(value))


def _finding_html(f: Finding, pending: bool = False) -> str:
    tag_class = "pending" if pending else f.severity
    tag_text = "Not yet in force" if pending else _SEVERITY_WORD[f.severity]
    clause = f"Clause {escape(f.clause_id.lstrip('csp'))} &middot; " if f.clause_id else ""
    law = " ".join(x for x in (f.statute, f.section) if x)
    doubt = (
        ""
        if f.applicability == "applies"
        else f'<p class="small">Whether this law applies to this lease is {escape(f.applicability)}.</p>'
    )
    note = f'<p class="small">{escape(f.note)}</p>' if f.note else ""
    fix = (
        f'<p class="fix"><strong>Fix:</strong> {escape(f.suggested_fix)}</p>'
        if f.suggested_fix
        else ""
    )
    return (
        f'<div class="finding"><p><span class="tag {tag_class}">{tag_text}</span>'
        f"{_quote(f.explanation)}</p>"
        f'<p class="law">{clause}{escape(law)} &middot; {escape(f.rule_id)}</p>{doubt}{note}{fix}</div>'
    )


def render_report(analysis: Analysis, audience: Audience) -> str:
    a, r = analysis.abstract, analysis.report
    violations, pending, advisories = r.violations(), r.pending(), r.advisories()
    order = {"high": 0, "medium": 1, "low": 2, "info": 3}
    violations = sorted(violations, key=lambda f: order[f.severity])

    if violations:
        n = len(violations)
        serious = sum(1 for f in violations if f.severity == "high")
        headline = f"{n} problem{'s' if n != 1 else ''} found"
        if serious:
            headline += f", {serious} serious"
        verdict = f'<div class="card verdict bad"><strong>{headline}</strong>'
    else:
        verdict = (
            '<div class="card verdict"><strong>No problems found</strong>'
            f"<p>None of the {r.rules_evaluated} checks found wording that conflicts with the "
            "law in force. That is not a guarantee the lease is sound.</p>"
        )
    verdict += f'<p class="small">{escape(a.source_name)} &middot; {r.rules_evaluated} checks run</p></div>'

    sections = [verdict]
    if violations:
        sections.append(
            '<div class="card"><h2>Where this lease falls short of the law</h2>'
            + "".join(_finding_html(f) for f in violations)
            + "</div>"
        )
    if pending:
        sections.append(
            '<div class="card"><h2>Law that is passed but not yet in force</h2>'
            + "".join(_finding_html(f, pending=True) for f in pending)
            + "</div>"
        )

    who = "tenant" if audience == "tenant" else "landlord"
    sections.append(
        f'<div class="card"><h2>Plain-English summary for the {who}</h2>'
        f"<pre>{_quote(analysis.summary(audience))}</pre></div>"
    )

    rows = []
    for name, field in a.fields():
        if field.present:
            cite = f"Clause {escape(field.source_clause_id.lstrip('csp'))}" if field.source_clause_id else ""
            quote = f" &middot; &ldquo;{_quote(_clip(field.extracted_text, 400))}&rdquo;" if field.extracted_text else ""
            cell = f'{_field_value(field.value)}<span class="small">{cite}{quote}</span>'
        else:
            cell = '<span class="small">Not found in the lease</span>'
        rows.append(f"<tr><th>{_FIELD_LABEL.get(name, name)}</th><td>{cell}</td></tr>")
    sections.append(
        '<div class="card"><h2>What the lease says</h2>'
        '<p class="small">Each value is quoted from the clause it came from.</p>'
        f"<table>{''.join(rows)}</table></div>"
    )

    if advisories:
        notes = "".join(f"<p>{escape(f.explanation)}</p>" for f in advisories)
        sections.append(f'<div class="card"><h2>Notes</h2>{notes}</div>')

    sections.append(
        '<p class="noprint"><a class="button" href="/">Check another lease</a></p>'
        f'<p class="small">{escape(PRIVACY)}</p>'
    )
    return _page(f"Lease report: {a.source_name}", "<h1>Lease report</h1>" + "".join(sections))


def _clip(text: str | None, limit: int = 160) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "\u2026"


# ---------------------------------------------------------------------------- app

_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def _read_upload(file: UploadFile | None) -> tuple[str | None, bytes | None]:
    if file is None or not file.filename:
        return None, None
    # Read one byte past the limit so an oversized file is detected without loading it all.
    return file.filename, file.file.read(MAX_UPLOAD_BYTES + 1)


def create_app() -> FastAPI:
    app = FastAPI(
        title="lease-abstract",
        version=__version__,
        description="South African residential lease abstraction and compliance checks.",
    )

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        if not request.url.path.startswith(("/docs", "/redoc", "/openapi")):
            for key, value in _SECURITY_HEADERS.items():
                response.headers.setdefault(key, value)
        return response

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict:
        return {"status": "ok", "version": __version__}

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index() -> str:
        return render_form()

    @app.post("/analyse", response_class=HTMLResponse, include_in_schema=False)
    def analyse_page(
        file: Annotated[UploadFile | None, File()] = None,
        text: Annotated[str, Form()] = "",
        audience: Annotated[Audience, Form()] = "tenant",
    ) -> HTMLResponse:
        filename, data = _read_upload(file)
        try:
            lease_text, name = text_from_input(filename, data, text)
        except LeaseInputError as exc:
            return HTMLResponse(
                render_form(error=str(exc), pasted=text, audience=audience),
                status_code=exc.status_code,
            )
        return HTMLResponse(render_report(analyse_text(lease_text, name), audience))

    @app.post("/api/analyse", summary="Analyse a lease and return JSON")
    def analyse_api(
        file: Annotated[
            UploadFile | None, File(description="PDF or plain-text lease")
        ] = None,
        text: Annotated[str, Form(description="Lease text, used when no file is sent")] = "",
    ) -> JSONResponse:
        filename, data = _read_upload(file)
        try:
            lease_text, name = text_from_input(filename, data, text)
        except LeaseInputError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return JSONResponse(analyse_text(lease_text, name).as_dict())

    return app


__all__ = [
    "Analysis",
    "LeaseInputError",
    "MAX_UPLOAD_BYTES",
    "analyse_text",
    "create_app",
    "render_form",
    "render_report",
    "text_from_input",
]
