"""Branded PDF export: every report goes through one HTML/CSS template rendered by WeasyPrint.

The report body is model-written Markdown built from untrusted web pages, so it is rendered with
raw HTML off, images shown as their alt text, and a URL fetcher that can only read the bundled
template files. Rendering never touches the network (no SSRF through the PDF engine).
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from markdown_it.rules_core import StateCore
from markdown_it.token import Token
from markupsafe import Markup

from app.schemas.run import RunDetail

if TYPE_CHECKING:
    from weasyprint.urls import URLFetcherResponse

_ROOT = Path(__file__).resolve().parent
_TEMPLATES = _ROOT / "templates"

_jinja = Environment(
    loader=FileSystemLoader(_TEMPLATES),
    autoescape=select_autoescape(["html"]),
    trim_blocks=True,
    lstrip_blocks=True,
)
_CITE = re.compile(r"\[(\d{1,3})\]")


def _citations(state: StateCore) -> None:
    """Turn [n] into a superscript link to source n, only for numbers this run really has."""
    valid: set[int] = state.env.get("citations", set())
    for block in state.tokens:
        if block.type != "inline" or not block.children:
            continue
        out: list[Token] = []
        in_link = 0
        for tok in block.children:
            if tok.type == "link_open":
                in_link += 1
            elif tok.type == "link_close":
                in_link -= 1
            if tok.type != "text" or in_link or not _CITE.search(tok.content):
                out.append(tok)
                continue
            pos, after_cite = 0, False
            for m in _CITE.finditer(tok.content):
                num = int(m.group(1))
                if num not in valid:
                    continue
                # "word [1] [2]" -> "word¹,²": attach to the word, separate neighbours by commas.
                before = tok.content[pos : m.start()]
                if after_cite and not before.strip():
                    out.append(_html('<sup class="cite">,</sup>'))
                elif before.rstrip():
                    out.append(_text(before.rstrip()))
                out.append(_html(f'<sup class="cite"><a href="#source-{num}">{num}</a></sup>'))
                pos, after_cite = m.end(), True
            if pos < len(tok.content):
                out.append(_text(tok.content[pos:]))
        block.children = out


def _html(content: str) -> Token:
    tok = Token("html_inline", "", 0)
    tok.content = content
    return tok


def _text(content: str) -> Token:
    tok = Token("text", "", 0)
    tok.content = content
    return tok


def _image_as_text(_self: Any, tokens: list[Token], idx: int, _options: Any, _env: Any) -> str:
    """Images would be fetched by the PDF engine; show the alt text instead."""
    return escapeHtml(tokens[idx].content)


_md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")
_md.core.ruler.after("text_join", "citations", _citations)
_md.add_render_rule("image", _image_as_text)


def markdown_to_html(markdown: str, citations: Iterable[int]) -> str:
    html: str = _md.render(markdown, {"citations": set(citations)})
    return html


# Same wording as the depth choice in frontend/components/research/brief-composer.tsx.
_MODES: dict[str, dict[str, str]] = {
    depth: {"key": depth, "short": short, "label": f"{short} research", "hint": hint}
    for depth, short, hint in [
        ("quick", "Quick", "about 3 angles"),
        ("deep", "Deep", "about 6 angles"),
    ]
}


def _safe_url(url: str) -> str | None:
    return url if re.match(r"https?://", url, re.IGNORECASE) else None


def render_report_html(detail: RunDetail) -> str:
    """The filled-in template. Split out from the PDF step so tests can check the HTML."""
    if detail.report is None:
        raise ValueError("run has no report")
    when = detail.completed_at or detail.created_at
    return _jinja.get_template("report.html").render(
        question=detail.question,
        mode=_MODES.get(detail.depth.value, _MODES["quick"]),
        angles=len(detail.plan),
        date_long=f"{when.day} {when:%B %Y}",
        date_iso=when.date().isoformat(),
        key_findings=detail.report.key_findings,
        body_html=Markup(
            markdown_to_html(detail.report.markdown, (s.citation_num for s in detail.sources))
        ),
        sources=[
            {
                "num": s.citation_num,
                "title": re.sub(r"\s+", " ", s.title).strip() or s.domain,
                "domain": s.domain,
                "url": _safe_url(s.url),
                "quote": re.sub(r"\s+", " ", s.quote).strip() if s.quote else None,
            }
            for s in detail.sources
        ],
    )


def _find_homebrew_libraries() -> None:
    """Let WeasyPrint find Homebrew's Pango on macOS without any setup when starting the server.

    uv's Python does not search Homebrew's lib folder. When a plain dlopen fails, cffi falls back
    to ctypes.util.find_library, which reads DYLD_FALLBACK_LIBRARY_PATH from os.environ at call
    time, so adding the folder here (before the first import) is enough."""
    if sys.platform != "darwin":
        return
    current = [p for p in os.environ.get("DYLD_FALLBACK_LIBRARY_PATH", "").split(":") if p]
    extra = [d for d in ("/opt/homebrew/lib", "/usr/local/lib") if os.path.isdir(d)]
    os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = ":".join(dict.fromkeys(current + extra))


def render_report_pdf(detail: RunDetail) -> bytes:
    """CPU-bound (about a second): call it through asyncio.to_thread from async code."""
    # Imported here so the rest of the app runs without Pango (only PDF export needs it).
    _find_homebrew_libraries()
    try:
        from weasyprint import HTML
        from weasyprint.urls import URLFetcher
    except OSError as exc:  # Pango missing, or not on the library path (macOS + uv's Python)
        raise RuntimeError(
            "PDF export needs Pango: brew install pango (macOS) or "
            "apt-get install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 (Debian)."
        ) from exc

    class TemplateOnlyFetcher(URLFetcher):  # type: ignore[misc]
        """Serves the bundled stylesheet and fonts; refuses everything else."""

        def fetch(self, url: str, headers: Any = None) -> URLFetcherResponse:
            if not url.startswith("file://"):
                raise ValueError(f"blocked: {url[:80]}")
            path = Path(url.removeprefix("file://").split("?")[0]).resolve()
            if not path.is_relative_to(_ROOT):
                raise ValueError(f"blocked: {url[:80]}")
            return super().fetch(url, headers)

    html = HTML(
        string=render_report_html(detail),
        base_url=str(_TEMPLATES) + "/",
        url_fetcher=TemplateOnlyFetcher(allowed_protocols={"file"}, allow_redirects=False),
    )
    pdf: bytes = html.write_pdf()
    return pdf
