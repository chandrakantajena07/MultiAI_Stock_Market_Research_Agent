"""Markdown and PDF exports. Both keep the FACT / CALCULATED / AI tags, the numbered source list with links and
timestamps, unavailable sections, limitations and the disclaimer. Text is sanitized (control characters stripped,
markup escaped); the PDF registers a Unicode TTF when one is available and transliterates what the font lacks."""

import io
import os
import re
import unicodedata
from collections.abc import Iterable
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from .schemas import Block, MetricRow, ResearchReport, SourceRef

TAGS = ("FACT", "CALCULATED", "AI")
TAG_MEANING = {"FACT": "data from a cited source", "CALCULATED": "computed in code", "AI": "AI interpretation"}
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b-\u200f\u2028\u2029\ufeff]")
MAX_CELL_CHARS = 600  # a single table row must fit on one page
CHART_NOTE = "Interactive charts are available in the dashboard."


# ---------- shared helpers ----------

def clean(text: Any) -> str:
    """str() of any value with control and zero-width characters removed. None becomes ''."""
    if text is None:
        return ""
    value = CONTROL.sub("", str(text)).replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    return value.strip()


def _when(value: datetime | str | None) -> str:
    if value is None or value == "":
        return "n/a"
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return clean(value)
    return value.strftime("%Y-%m-%d %H:%M UTC")


def _cite(ids: Iterable[int] | None) -> str:
    return "".join(f"[{i}]" for i in (ids or []))


def report_date(report: ResearchReport) -> str:
    as_of = clean(report.as_of)[:10]
    try:
        return date.fromisoformat(as_of).isoformat()
    except ValueError:
        return (report.generated_at or datetime.now(timezone.utc)).date().isoformat()


def report_filename(report: ResearchReport, extension: str) -> str:
    """{TICKER}_research_report_{YYYY-MM-DD}.{ext}; the ticker keeps only filename-safe characters."""
    ticker = re.sub(r"\.{2,}", ".", re.sub(r"[^A-Za-z0-9.-]+", "", clean(report.ticker).upper())).strip(".-") or "REPORT"
    return f"{ticker}_research_report_{report_date(report)}.{extension}"


def _partial_reasons(report: ResearchReport) -> list[str]:
    reasons = (report.metadata or {}).get("partial_reasons") or list((report.unavailable or {}).values())
    return [clean(r) for r in reasons if clean(r)]


def _unavailable(report: ResearchReport) -> list[tuple[str, str]]:
    titles = {s.key: s.title for s in report.sections}
    return [(clean(titles.get(key, key)), clean(reason)) for key, reason in (report.unavailable or {}).items()]


# ---------- Markdown ----------

def _md_inline(text: Any) -> str:
    return clean(text).replace("\n", " ")


def _md_cell(text: Any) -> str:
    return _md_inline(text).replace("\\", "\\\\").replace("|", "\\|") or "—"


def _md_link_text(text: Any) -> str:
    return _md_inline(text).replace("[", "\\[").replace("]", "\\]")


def _md_block(block: Block) -> str:
    text = _md_inline(block.text)
    cite = f" {_cite(block.source_ids)}" if block.source_ids else ""
    method = f" _Method: {_md_inline(block.method)}_" if block.method else ""
    return f"- [{block.tag}] {text}{cite}{method}"


def _md_table(rows: list[MetricRow]) -> list[str]:
    lines = ["| Metric | Value | Period | Tag | Sources | Method |", "| --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        lines.append(f"| {_md_cell(r.label)} | {_md_cell(r.value)} | {_md_cell(r.period)} | [{r.tag}] | "
                     f"{_md_cell(_cite(r.source_ids))} | {_md_cell(r.method)} |")
    return lines


def _md_source(s: SourceRef) -> str:
    title = _md_link_text(s.title) or "Untitled source"
    url = clean(s.url)
    linked = f"[{title}]({url.replace(' ', '%20').replace(')', '%29')})" if url else title
    parts = [p for p in (clean(s.provider), clean(s.type).replace("_", " ")) if p]
    published = f", published {_when(s.published_at)}" if s.published_at else ""
    return f"{s.id}. {linked} ({', '.join(parts)}){published}, retrieved {_when(s.retrieved_at)}"


def to_markdown(report: ResearchReport) -> str:
    name = clean(report.company_name) or clean(report.ticker)
    lines = [
        f"# {_md_inline(name)} ({_md_inline(report.ticker)}): research report",
        "",
        "| Ticker | Market | As of | Generated | Status |",
        "| --- | --- | --- | --- | --- |",
        f"| {_md_cell(report.ticker)} | {_md_cell(report.market)} | {_md_cell(report.as_of or 'n/a')} | "
        f"{_md_cell(_when(report.generated_at))} | {report.status.upper()} |",
        "",
        "Tags: " + "; ".join(f"[{tag}] = {TAG_MEANING[tag]}" for tag in TAGS) + ".",
        "",
    ]
    if report.question:
        lines += [f"Research question: \"{_md_inline(report.question)}\"", ""]
    if report.status == "partial" or report.unavailable:
        lines += ["> **Partial report. Unavailable sections and reasons:**", ">"]
        lines += [f"> - **{title}**: {reason}" for title, reason in _unavailable(report)]
        others = [r for r in _partial_reasons(report) if r not in dict(_unavailable(report)).values()]
        lines += [f"> - {reason}" for reason in others]
        lines.append("")
    metrics = [m for m in report.key_metrics]
    if metrics:
        lines += ["## Key metrics", "", "| Metric | Value | Tag | Sources |", "| --- | --- | --- | --- |"]
        lines += [f"| {_md_cell(m.label)} | {_md_cell(m.value or 'N/A')} | [{m.tag}] | {_md_cell(_cite(m.source_ids))} |"
                  for m in metrics]
        lines.append("")
    for section in report.sections:
        lines += [f"## {_md_inline(section.title)}", ""]
        if section.key == "sources":
            lines += [_md_source(s) for s in report.sources] or ["No sources were recorded."]
            lines.append("")
            continue
        if section.key == "disclaimer":
            lines += [_md_inline(report.disclaimer), ""]
            continue
        if not section.available:
            lines += [f"> Unavailable: {_md_inline(section.notice) or 'no data'}", ""]
            continue
        if section.notice:
            lines += [f"> {_md_inline(section.notice)}", ""]
        if section.key == "conflicts" and report.conflicts:
            for c in report.conflicts:
                agents = ", ".join(clean(a) for a in c.agents) or "unknown"
                lines.append(f"- [{c.tag}] **{_md_inline(c.title)}** (agents: {agents}; severity: "
                             f"{clean(c.severity) or 'n/a'})")
                if c.explanation:
                    lines.append(f"  - {_md_inline(c.explanation)}")
                if c.resolution:
                    lines.append(f"  - Rule-based note: {_md_inline(c.resolution)}")
                if c.ai_explanation:
                    lines.append(f"  - [AI] {_md_inline(c.ai_explanation)}")
            lines.append("")
            continue
        if section.table:
            lines += [*_md_table(section.table), ""]
        if section.charts:
            lines += [f"_{CHART_NOTE}_", ""]
        if section.blocks:
            lines += [*(_md_block(b) for b in section.blocks), ""]
        if not section.table and not section.blocks:
            lines += ["No content.", ""]
    quality = (report.metadata or {}).get("quality") or {}
    if quality:
        def pct(value: Any) -> str:
            return f"{round(value * 100)}%" if isinstance(value, (int, float)) else "n/a"
        lines += ["## Report quality", "",
                  "| Check | Result |", "| --- | --- |",
                  f"| Citation coverage | {pct(quality.get('citation_coverage'))} |",
                  f"| Citation validity | {pct(quality.get('citation_validity'))} |",
                  f"| Section completeness | {pct(quality.get('section_completeness'))} |",
                  f"| Number-grounding pass rate | {pct(quality.get('grounding_pass_rate'))} |",
                  f"| Generation time | {quality.get('generation_seconds', 'n/a')} s |", ""]
    if not any(s.key == "disclaimer" for s in report.sections):
        lines += ["## Disclaimer", "", _md_inline(report.disclaimer), ""]
    lines += ["---", "", f"**Not financial advice.** {_md_inline(report.disclaimer)}", ""]
    return "\n".join(lines)


# ---------- PDF ----------

BUNDLED_FONTS = Path(__file__).resolve().parents[2] / "assets" / "fonts"  # DejaVu Sans, shipped with the app
FONT_CANDIDATES: tuple[tuple[str, str], ...] = (
    (str(BUNDLED_FONTS / "DejaVuSans.ttf"), str(BUNDLED_FONTS / "DejaVuSans-Bold.ttf")),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/TTF/DejaVuSans.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
    ("C:/Windows/Fonts/DejaVuSans.ttf", "C:/Windows/Fonts/DejaVuSans-Bold.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    ("/Library/Fonts/Arial Unicode.ttf", "/Library/Fonts/Arial Unicode.ttf"),
    ("/System/Library/Fonts/Supplemental/Arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
)
TRANSLIT = {"₹": "Rs.", "€": "EUR", "£": "GBP", "¥": "JPY", "–": "-", "—": "-", "‘": "'", "’": "'", "“": '"',
            "”": '"', "…": "...", "•": "-", "×": "x", "≈": "~", "≤": "<=", "≥": ">=", "→": "->", "\u00a0": " "}


class PdfFont:
    def __init__(self, regular: str, bold: str, glyphs: set[int] | None) -> None:
        self.regular, self.bold, self.glyphs = regular, bold, glyphs  # glyphs None: only Latin-1 is safe

    def has(self, char: str) -> bool:
        code = ord(char)
        return code in self.glyphs if self.glyphs is not None else code < 256


@lru_cache(maxsize=1)
def pdf_font() -> PdfFont:
    """Register the first Unicode TTF found (env REPORT_PDF_FONT[_BOLD], DejaVu, Arial, reportlab's Vera),
    else fall back to the built-in Helvetica."""
    from reportlab import rl_config
    from reportlab.lib.fonts import addMapping
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    candidates: list[tuple[str, str]] = []
    if os.getenv("REPORT_PDF_FONT"):
        candidates.append((os.environ["REPORT_PDF_FONT"], os.getenv("REPORT_PDF_FONT_BOLD") or os.environ["REPORT_PDF_FONT"]))
    candidates += list(FONT_CANDIDATES)
    for folder in rl_config.TTFSearchPath:
        candidates.append((os.path.join(folder, "Vera.ttf"), os.path.join(folder, "VeraBd.ttf")))
    for regular, bold in candidates:
        if not os.path.isfile(regular):
            continue
        try:
            font = TTFont("ReportSans", regular)
            pdfmetrics.registerFont(font)
            pdfmetrics.registerFont(TTFont("ReportSans-Bold", bold if os.path.isfile(bold) else regular))
            for italic in (0, 1):
                addMapping("ReportSans", 0, italic, "ReportSans")
                addMapping("ReportSans", 1, italic, "ReportSans-Bold")
            return PdfFont("ReportSans", "ReportSans-Bold", set(font.face.charToGlyph.keys()))
        except Exception:  # noqa: BLE001 - a broken font file falls through to the next candidate
            continue
    return PdfFont("Helvetica", "Helvetica-Bold", None)


def pdf_text(text: Any, font: PdfFont | None = None, limit: int | None = None) -> str:
    """Sanitized, Paragraph-safe text: unsupported characters are transliterated, accents dropped, else '?'."""
    font = font or pdf_font()
    value = clean(text)
    if limit and len(value) > limit:
        value = value[:limit - 1].rstrip() + "..."
    out: list[str] = []
    for char in value:
        if char == "\n":
            out.append(" ")
        elif font.has(char):
            out.append(char)
        elif char in TRANSLIT:
            out.append(TRANSLIT[char])
        else:
            base = "".join(c for c in unicodedata.normalize("NFKD", char) if not unicodedata.combining(c))
            out.append(base if base and all(font.has(c) for c in base) else "?")
    return escape("".join(out))


def _chart_drawings(report: ResearchReport, width: float) -> list[tuple[str, Any]]:
    """Static line charts from the report's own chart data (price with SMA 50, drawdown)."""
    from reportlab.graphics.charts.lineplots import LinePlot
    from reportlab.graphics.shapes import Drawing, String
    from reportlab.lib import colors

    font = pdf_font()
    out: list[tuple[str, Any]] = []
    charts = report.charts or {}

    def plot(title: str, rows: list[dict[str, Any]], series: list[tuple[str, str, Any]]) -> None:
        lines = []
        for key, _, _ in series:
            points = [(i, float(r[key])) for i, r in enumerate(rows)
                      if isinstance(r, dict) and isinstance(r.get(key), (int, float))]
            lines.append(points)
        if not any(len(p) >= 2 for p in lines):
            return
        kept = [(pts, s) for pts, s in zip(lines, series) if len(pts) >= 2]
        height = 150
        drawing = Drawing(width, height)
        chart = LinePlot()
        chart.x, chart.y, chart.width, chart.height = 40, 28, width - 60, height - 50
        chart.data = [pts for pts, _ in kept]
        for index, (_, (_, _, color)) in enumerate(kept):
            chart.lines[index].strokeColor = color
            chart.lines[index].strokeWidth = 1.2 if index == 0 else 0.8
        chart.xValueAxis.visibleLabels = False
        chart.yValueAxis.labels.fontName = font.regular
        chart.yValueAxis.labels.fontSize = 7
        drawing.add(chart)
        first, last = clean(rows[0].get("date")), clean(rows[-1].get("date"))
        drawing.add(String(40, 14, first, fontName=font.regular, fontSize=7))
        drawing.add(String(width - 20, 14, last, fontName=font.regular, fontSize=7, textAnchor="end"))
        legend = "   ".join(label for _, (_, label, _) in kept)
        drawing.add(String(40, height - 12, legend, fontName=font.regular, fontSize=7, fillColor=colors.HexColor("#444444")))
        out.append((title, drawing))

    price = [r for r in charts.get("price") or [] if isinstance(r, dict)]
    if price:
        plot("Price and moving average", price, [("close", "Close", colors.HexColor("#1d4ed8")),
                                                  ("sma_50", "SMA 50", colors.HexColor("#b45309"))])
    drawdown = [r for r in charts.get("drawdown") or [] if isinstance(r, dict)]
    if drawdown:
        plot("Drawdown from previous high (%)", drawdown, [("drawdown", "Drawdown %", colors.HexColor("#b91c1c"))])
    return out


def to_pdf(report: ResearchReport) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        CondPageBreak,
        KeepTogether,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    font = pdf_font()
    ink, muted = colors.HexColor("#111827"), colors.HexColor("#4b5563")
    body = ParagraphStyle("body", fontName=font.regular, fontSize=9.5, leading=13, textColor=ink, alignment=TA_LEFT,
                          splitLongWords=1, spaceAfter=3)
    small = ParagraphStyle("small", parent=body, fontSize=8, leading=10.5, textColor=muted, spaceAfter=2)
    cell = ParagraphStyle("cell", parent=body, fontSize=8, leading=10, spaceAfter=0)
    cell_bold = ParagraphStyle("cellb", parent=cell, fontName=font.bold)
    title = ParagraphStyle("title", parent=body, fontName=font.bold, fontSize=17, leading=21, spaceAfter=4)
    h2 = ParagraphStyle("h2", parent=body, fontName=font.bold, fontSize=12.5, leading=16, spaceBefore=10, spaceAfter=5,
                        keepWithNext=1)
    h3 = ParagraphStyle("h3", parent=body, fontName=font.bold, fontSize=10, leading=13, spaceBefore=4, keepWithNext=1)
    tag_colors = {"FACT": "#1d4ed8", "CALCULATED": "#047857", "AI": "#6d28d9"}
    width = A4[0] - 30 * mm

    def t(text: Any, limit: int | None = None) -> str:
        return pdf_text(text, font, limit)

    def tag(name: str) -> str:
        return f"<font name='{font.bold}' color='{tag_colors.get(name, '#111827')}'>[{t(name)}]</font>"

    def block(b: Block) -> Paragraph:
        cite = f" <font color='#1d4ed8'>{t(_cite(b.source_ids))}</font>" if b.source_ids else ""
        method = f" <font color='#4b5563' size='7.5'>(method: {t(b.method)})</font>" if b.method else ""
        return Paragraph(f"{tag(b.tag)} {t(b.text)}{cite}{method}", body)

    def table(header: list[str], rows: list[list[Any]], widths: list[float]) -> Table:
        data = [[Paragraph(t(h), cell_bold) for h in header]]
        data += [[c if isinstance(c, Paragraph) else Paragraph(t(c, MAX_CELL_CHARS), cell) for c in row] for row in rows]
        out = Table(data, colWidths=widths, repeatRows=1, splitByRow=1, hAlign="LEFT")
        out.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e5e7eb")),
            ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.HexColor("#6b7280")),
            ("LINEBELOW", (0, 1), (-1, -1), 0.25, colors.HexColor("#d1d5db")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f9fafb")]),
        ]))
        return out

    def boxed(paragraphs: list[Paragraph], border: str, fill: str) -> Table:
        box = Table([[paragraphs]], colWidths=[width])
        box.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor(border)),
                                 ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(fill)),
                                 ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                                 ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
        return box

    name = clean(report.company_name) or clean(report.ticker)
    story: list[Any] = [
        Paragraph(f"{t(name)} ({t(report.ticker)})", title),
        Paragraph("Research report", h3),
        table(["Ticker", "Market", "As of", "Generated", "Status"],
              [[report.ticker, report.market, report.as_of or "n/a", _when(report.generated_at), report.status.upper()]],
              [width * 0.16, width * 0.14, width * 0.18, width * 0.32, width * 0.2]),
        Spacer(1, 3 * mm),
        Paragraph("Tags: " + "; ".join(f"{tag(k)} {TAG_MEANING[k]}" for k in TAGS) + ".", small),
    ]
    if report.question:
        story.append(Paragraph(f'Research question: "{t(report.question)}"', body))
    if report.status == "partial" or report.unavailable:
        lines = [Paragraph(f"<font name='{font.bold}'>Partial report: unavailable sections</font>", body)]
        lines += [Paragraph(f"- <font name='{font.bold}'>{t(title_)}</font>: {t(reason)}", small)
                  for title_, reason in _unavailable(report)]
        others = [r for r in _partial_reasons(report) if r not in dict(_unavailable(report)).values()]
        lines += [Paragraph(f"- {t(reason)}", small) for reason in others]
        story += [Spacer(1, 3 * mm), boxed(lines, "#b45309", "#fffbeb")]
    if report.key_metrics:
        story += [Paragraph("Key metrics", h2),
                  table(["Metric", "Value", "Tag", "Sources"],
                        [[m.label, m.value or "N/A", Paragraph(tag(m.tag), cell), _cite(m.source_ids)]
                         for m in report.key_metrics],
                        [width * 0.35, width * 0.3, width * 0.17, width * 0.18])]

    charts_done = False
    for section in report.sections:
        story += [CondPageBreak(30 * mm), Paragraph(t(section.title), h2)]
        if section.key == "sources":
            if not report.sources:
                story.append(Paragraph("No sources were recorded.", body))
            for s in report.sources:
                url = clean(s.url)
                link = (f"<br/><link href={quoteattr(url)} color='#1d4ed8'>{t(url)}</link>" if url else "")
                published = f", published {_when(s.published_at)}" if s.published_at else ""
                kind = ", ".join(x for x in (clean(s.provider), clean(s.type).replace("_", " ")) if x)
                story.append(Paragraph(f"<font name='{font.bold}'>[{s.id}]</font> {t(s.title) or 'Untitled source'}"
                                       f" ({t(kind)}){t(published)}, retrieved {t(_when(s.retrieved_at))}.{link}", small))
            continue
        if section.key == "disclaimer":
            story.append(boxed([Paragraph(t(report.disclaimer), body)], "#6b7280", "#f3f4f6"))
            continue
        if not section.available:
            story.append(boxed([Paragraph(f"Unavailable: {t(section.notice) or 'no data'}", body)], "#b91c1c", "#fef2f2"))
            continue
        if section.notice:
            story.append(Paragraph(f"<i>{t(section.notice)}</i>", small))
        if section.key == "conflicts" and report.conflicts:
            for c in report.conflicts:
                parts = [Paragraph(f"{tag(c.tag)} <font name='{font.bold}'>{t(c.title)}</font>", body),
                         Paragraph(f"Agents: {t(', '.join(clean(a) for a in c.agents) or 'unknown')} | Severity: "
                                   f"{t((c.severity or 'n/a').upper())}", small)]
                if c.explanation:
                    parts.append(Paragraph(t(c.explanation), body))
                if c.resolution:
                    parts.append(Paragraph(f"Rule-based note: {t(c.resolution)}", small))
                if c.ai_explanation:
                    parts.append(Paragraph(f"{tag('AI')} {t(c.ai_explanation)}", body))
                story += [KeepTogether([boxed(parts, "#b45309", "#fffbeb")]), Spacer(1, 2 * mm)]
            continue
        if section.table:
            story += [table(["Metric", "Value", "Period", "Tag", "Src"],
                            [[r.label, r.value, r.period or "", Paragraph(tag(r.tag), cell), _cite(r.source_ids)]
                             for r in section.table],
                            [width * 0.3, width * 0.22, width * 0.24, width * 0.14, width * 0.1]),
                      Spacer(1, 2 * mm)]
        if section.charts and not charts_done and section.key in ("technical", "risk"):
            drawings = _chart_drawings(report, width) if section.key == "technical" else []
            for chart_title, drawing in drawings:
                story += [KeepTogether([Paragraph(t(chart_title), h3), drawing]), Spacer(1, 2 * mm)]
            if drawings:
                charts_done = True
            else:
                story.append(Paragraph(t(CHART_NOTE), small))
        elif section.charts:
            story.append(Paragraph(t(CHART_NOTE), small))
        story += [block(b) for b in section.blocks]
        if not section.table and not section.blocks:
            story.append(Paragraph("No content.", small))
    if not any(s.key == "disclaimer" for s in report.sections):
        story += [Paragraph("Disclaimer", h2), Paragraph(t(report.disclaimer), body)]

    header_text = f"{pdf_text(report.ticker, font)} research report | as of {pdf_text(report.as_of or 'n/a', font)}"

    def decorate(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#d1d5db"))
        canvas.setFont(font.regular, 7.5)
        canvas.setFillColor(muted)
        top = A4[1] - 10 * mm
        canvas.drawString(15 * mm, top, header_text.replace("&amp;", "&"))
        canvas.drawRightString(A4[0] - 15 * mm, top, f"Status: {report.status.upper()}")
        canvas.line(15 * mm, top - 2 * mm, A4[0] - 15 * mm, top - 2 * mm)
        canvas.line(15 * mm, 12 * mm, A4[0] - 15 * mm, 12 * mm)
        canvas.drawString(15 * mm, 8 * mm, "Not financial advice. Generated automatically from historical data.")
        canvas.drawRightString(A4[0] - 15 * mm, 8 * mm, f"Page {doc.page}")
        canvas.restoreState()

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=18 * mm,
                            bottomMargin=18 * mm, title=f"{clean(report.ticker)} research report",
                            author="Stock research workspace", subject="Automated research report")
    doc.build(story, onFirstPage=decorate, onLaterPages=decorate)
    return buffer.getvalue()
