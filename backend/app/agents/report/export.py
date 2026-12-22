"""Markdown and PDF exports. Both keep the FACT / CALCULATED / AI tags, the numbered source list with links and
timestamps, the limitations and the disclaimer."""

import io
from datetime import datetime
from xml.sax.saxutils import escape

from .schemas import Block, MetricRow, ResearchReport, SourceRef


def _cite(ids: list[int]) -> str:
    return "".join(f"[{i}]" for i in ids)


def _when(value: datetime | None) -> str:
    return value.strftime("%Y-%m-%d %H:%M UTC") if value else "n/a"


def _block_md(block: Block) -> str:
    extra = f" _(method: {block.method})_" if block.method else ""
    cite = f" {_cite(block.source_ids)}" if block.source_ids else ""
    return f"- **[{block.tag}]** {block.text}{cite}{extra}"


def _md_cell(text: str | None) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


def _table_md(rows: list[MetricRow]) -> list[str]:
    lines = ["| Metric | Value | Period | Tag | Sources | Method |", "|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {_md_cell(r.label)} | {_md_cell(r.value)} | {_md_cell(r.period)} | {r.tag} | "
                     f"{_cite(r.source_ids)} | {_md_cell(r.method)} |")
    return lines


def _source_md(s: SourceRef) -> str:
    title = f"[{s.title}]({s.url})" if s.url else s.title
    published = f", published {_when(s.published_at)}" if s.published_at else ""
    provider = f" ({s.provider})" if s.provider else ""
    return f"{s.id}. {title}{provider}, {s.type}{published}, retrieved {_when(s.retrieved_at)}"


def to_markdown(report: ResearchReport) -> str:
    lines = [
        f"# Research report: {report.company_name or report.ticker} ({report.ticker})",
        "",
        f"Market: {report.market} | As of: {report.as_of or 'n/a'} | Generated: {_when(report.generated_at)} | "
        f"Status: **{report.status.upper()}**",
        "",
        "Tags: **FACT** = data from a cited source, **CALCULATED** = computed in code, **AI** = AI interpretation.",
        "",
    ]
    if report.status == "partial":
        lines += ["> **Partial report.**", *[f"> - {reason}" for reason in
                                               report.metadata.get("partial_reasons", report.unavailable.values())], ""]
    for section in report.sections:
        lines += [f"## {section.title}", ""]
        if section.key == "sources":
            lines += [_source_md(s) for s in report.sources] or ["No sources."]
            lines.append("")
            continue
        if section.notice:
            lines += [f"> {section.notice}", ""]
        if section.key == "conflicts" and report.conflicts:
            for c in report.conflicts:
                lines.append(f"- **[CALCULATED] {c.title}** (agents: {', '.join(c.agents)}; severity: "
                             f"{c.severity or 'n/a'})")
                if c.explanation:
                    lines.append(f"  - {c.explanation}")
                if c.resolution:
                    lines.append(f"  - Rule-based note: {c.resolution}")
                if c.ai_explanation:
                    lines.append(f"  - **[AI]** {c.ai_explanation}")
            lines.append("")
            continue
        if section.table:
            lines += [*_table_md(section.table), ""]
        if section.blocks:
            lines += [*(_block_md(b) for b in section.blocks), ""]
    quality = report.metadata.get("quality") or {}
    if quality:
        lines += ["## Report quality", "",
                  f"- Citation coverage: {quality.get('citation_coverage')}",
                  f"- Citation validity: {quality.get('citation_validity')}",
                  f"- Section completeness: {quality.get('section_completeness')}",
                  f"- Number-grounding pass rate: {quality.get('grounding_pass_rate')}",
                  f"- Generation time (s): {quality.get('generation_seconds')}", ""]
    lines += ["---", f"**Disclaimer:** {report.disclaimer}", ""]
    return "\n".join(lines)


def to_pdf(report: ResearchReport) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    body, small = styles["BodyText"], styles["BodyText"].clone("small", fontSize=8, leading=10)
    tag_colors = {"FACT": "#1d4ed8", "CALCULATED": "#047857", "AI": "#7c3aed"}

    def p(text: str, style=body) -> Paragraph:
        return Paragraph(text, style)

    def tagged(block: Block) -> Paragraph:
        cite = f" {_cite(block.source_ids)}" if block.source_ids else ""
        method = f" <i>(method: {escape(block.method)})</i>" if block.method else ""
        return p(f"<font color='{tag_colors[block.tag]}'><b>[{block.tag}]</b></font> {escape(block.text)}{cite}{method}")

    story = [
        p(f"Research report: {escape(report.company_name or report.ticker)} ({escape(report.ticker)})", styles["Title"]),
        p(f"Market {escape(report.market)} | As of {escape(report.as_of or 'n/a')} | Generated "
          f"{_when(report.generated_at)} | Status <b>{report.status.upper()}</b>"),
        p("Tags: FACT = data from a cited source, CALCULATED = computed in code, AI = AI interpretation.", small),
        Spacer(1, 4 * mm),
    ]
    if report.status == "partial":
        reasons = report.metadata.get("partial_reasons") or list(report.unavailable.values())
        story.append(p("<b>Partial report.</b> " + escape(" ".join(reasons))))
    for section in report.sections:
        story += [Spacer(1, 3 * mm), p(escape(section.title), styles["Heading2"])]
        if section.key == "sources":
            for s in report.sources:
                link = f" <link href='{escape(s.url)}' color='blue'>{escape(s.url)}</link>" if s.url else ""
                published = f", published {_when(s.published_at)}" if s.published_at else ""
                story.append(p(f"[{s.id}] {escape(s.title)} ({escape(s.type)}){published}, retrieved "
                               f"{_when(s.retrieved_at)}.{link}", small))
            continue
        if section.notice:
            story.append(p(f"<i>{escape(section.notice)}</i>"))
        if section.key == "conflicts":
            for c in report.conflicts:
                story.append(p(f"<font color='#b45309'><b>[CALCULATED] {escape(c.title)}</b></font> (agents: "
                               f"{escape(', '.join(c.agents))}). {escape(c.explanation or '')}"))
                if c.resolution:
                    story.append(p(f"Rule-based note: {escape(c.resolution)}", small))
                if c.ai_explanation:
                    story.append(p(f"<font color='{tag_colors['AI']}'><b>[AI]</b></font> {escape(c.ai_explanation)}"))
            if not report.conflicts:
                story += [tagged(b) for b in section.blocks]
            continue
        if section.table:
            data = [["Metric", "Value", "Period", "Tag", "Src"]] + [
                [p(escape(r.label), small), p(escape(r.value), small), p(escape(r.period or ""), small), r.tag,
                 _cite(r.source_ids)] for r in section.table]
            table = Table(data, colWidths=[45 * mm, 40 * mm, 45 * mm, 25 * mm, 20 * mm], repeatRows=1)
            table.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e5e7eb")),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#9ca3af")),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]))
            story += [table, Spacer(1, 2 * mm)]
        story += [tagged(b) for b in section.blocks]
    story += [Spacer(1, 6 * mm), p(f"<b>Disclaimer:</b> {escape(report.disclaimer)}", small)]

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm,
                            bottomMargin=15 * mm, title=f"{report.ticker} research report")
    doc.build(story)
    return buffer.getvalue()
