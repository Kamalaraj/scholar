import io
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from pypdf import PdfReader

from app.db.models import Depth, RunStatus
from app.reports.pdf import markdown_to_html, render_report_html, render_report_pdf
from app.schemas.run import ReportOut, RunDetail, SourceOut
from tests.test_run_flow import _wait_for, graph_enabled  # noqa: F401
from tests.test_stream import _finished_run


def _detail(markdown: str, sources: list[SourceOut] | None = None) -> RunDetail:
    now = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
    return RunDetail(
        id=uuid.uuid4(),
        question="How do solid-state batteries work?",
        depth=Depth.QUICK,
        status=RunStatus.COMPLETED,
        error=None,
        created_at=now,
        updated_at=now,
        completed_at=now,
        sources=sources
        if sources is not None
        else [
            SourceOut(
                citation_num=1,
                url="https://a.org/x",
                title="Alpha",
                domain="a.org",
                quote="A quoted line.",
            ),
            SourceOut(
                citation_num=2, url="https://b.org/y", title="Beta", domain="b.org", quote=None
            ),
        ],
        report=ReportOut(markdown=markdown, key_findings=["First finding.", "Second finding."]),
    )


def _text(pdf: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)


def _links(pdf: bytes) -> list[str]:
    """Every link target in the PDF: URIs for web links, names for in-document jumps."""
    out: list[str] = []
    for page in PdfReader(io.BytesIO(pdf)).pages:
        for annot in page.get("/Annots") or []:
            action = annot.get_object().get("/A")
            if action is not None:
                out.append(str(action.get("/URI") or action.get("/D")))
    return out


@pytest.mark.usefixtures("graph_enabled")
async def test_report_pdf_download(
    client: AsyncClient, user_a: dict[str, str], user_b: dict[str, str]
) -> None:
    run_id = await _finished_run(client, user_a)
    res = await client.get(f"/api/v1/runs/{run_id}/report.pdf", headers=user_a)
    assert res.status_code == 200
    assert res.headers["content-type"] == "application/pdf"
    assert (
        'attachment; filename="how-do-solid-state-batteries-work.pdf"'
        in res.headers["content-disposition"]
    )
    assert res.content.startswith(b"%PDF-")
    text = _text(res.content)
    assert "How do solid-state batteries work?" in text
    assert "KEY FINDINGS" in text and "SOURCES" in text
    run = (await client.get(f"/api/v1/runs/{run_id}", headers=user_a)).json()
    for source in run["sources"]:
        assert source["url"] in _links(res.content)

    assert (await client.get(f"/api/v1/runs/{run_id}/report.pdf")).status_code == 401
    assert (
        await client.get(f"/api/v1/runs/{run_id}/report.pdf", headers=user_b)
    ).status_code == 404


@pytest.mark.usefixtures("graph_enabled")
async def test_report_pdf_is_404_before_the_report_exists(
    client: AsyncClient, user_a: dict[str, str]
) -> None:
    run_id = (
        await client.post(
            "/api/v1/runs", json={"question": "What is quantum computing?"}, headers=user_a
        )
    ).json()["id"]
    await _wait_for(client, user_a, run_id, "awaiting_approval")
    res = await client.get(f"/api/v1/runs/{run_id}/report.pdf", headers=user_a)
    assert res.status_code == 404


def test_citations_link_to_their_source_and_attach_to_the_word() -> None:
    html = markdown_to_html("Batteries store energy [1] [2]. Made up [9].", [1, 2])
    assert (
        'energy<sup class="cite"><a href="#source-1">1</a></sup>'
        '<sup class="cite">,</sup><sup class="cite"><a href="#source-2">2</a></sup>.'
    ) in html
    assert "Made up [9]." in html  # a number with no stored source stays plain text
    assert 'id="source-1"' in render_report_html(_detail("Text [1]."))


def test_citations_inside_code_and_links_are_left_alone() -> None:
    html = markdown_to_html("`arr[1]` and [see [1]](https://x.org)", [1])
    assert "<code>arr[1]</code>" in html
    assert "#source-1" not in html


def test_untrusted_markdown_cannot_inject_html_or_scripts() -> None:
    html = render_report_html(
        _detail(
            '<script>alert(1)</script>\n\n<img src="http://evil.test/x.png">\n\n'
            "[click](javascript:alert(1))",
            [
                SourceOut(
                    citation_num=1,
                    url="javascript:alert(1)",
                    title="<b>Bad</b>",
                    domain="evil.test",
                    quote="<i>q</i>",
                )
            ],
        )
    )
    assert "<script>" not in html and "<img" not in html and "<b>Bad" not in html
    assert "&lt;script&gt;" in html and "&lt;b&gt;Bad&lt;/b&gt;" in html
    assert 'href="javascript:' not in html  # neither in the body nor as a source link


def test_pdf_engine_never_fetches_remote_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Image and link URLs in model output must not make the server send requests (SSRF)."""
    from weasyprint.urls import URLFetcher

    fetched: list[str] = []
    original = URLFetcher.fetch

    def spy(self: URLFetcher, url: str, headers: object = None) -> object:
        fetched.append(url)
        return original(self, url, headers)

    monkeypatch.setattr(URLFetcher, "fetch", spy)
    pdf = render_report_pdf(_detail("![x](http://169.254.169.254/latest/meta-data/)\n\nSee [1]."))
    assert pdf.startswith(b"%PDF-")
    assert fetched, "the stylesheet and fonts should load through the fetcher"
    assert all(url.startswith("file://") for url in fetched), fetched
    assert not any("169.254" in url for url in fetched)


def test_pdf_uses_the_bundled_fonts() -> None:
    pdf = render_report_pdf(_detail("Body text with a citation [1]."))
    fonts = {
        str(font.get_object()["/BaseFont"])
        for page in PdfReader(io.BytesIO(pdf)).pages
        for font in (page["/Resources"].get("/Font") or {}).values()
    }
    assert any("Source-Serif-4" in f for f in fonts), fonts
    assert any("Inter" in f for f in fonts), fonts


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS library lookup only")
def test_pdf_renders_without_a_library_path_set_at_startup() -> None:
    """`uv run uvicorn ...` on macOS has no DYLD_FALLBACK_LIBRARY_PATH; Homebrew Pango must load."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("DYLD_")}
    script = (
        "from tests.test_report_pdf import _detail\n"
        "from app.reports.pdf import render_report_pdf\n"
        "print(render_report_pdf(_detail('Text [1].'))[:5].decode())\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=120
    )
    assert done.stdout.strip().splitlines()[-1:] == ["%PDF-"], done.stderr[-500:]


@pytest.mark.parametrize(
    ("depth", "label", "hint"),
    [
        (Depth.QUICK, "Quick research", "about 3 angles"),
        (Depth.DEEP, "Deep research", "about 6 angles"),
    ],
)
def test_template_shows_logo_and_research_mode(depth: Depth, label: str, hint: str) -> None:
    detail = _detail("Text [1].").model_copy(update={"depth": depth})
    html = render_report_html(detail)
    assert html.count('class="logo-mark"') == 2  # masthead and running header
    assert f'class="mode-badge mode-{depth.value}"' in html
    assert label in html and hint in html

    text = _text(render_report_pdf(detail))
    assert label in text
    assert "Page 1 of 1" in text  # footer page counter
