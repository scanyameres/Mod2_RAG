"""Export of a conversation (Markdown, CSV, JSON, PDF) and of its work product (Markdown, PDF).

All take a conversation as conversations.bundle() returns it. Labels are in the visitor's
language (locales/<lang>/ask.toml).

- Markdown: every question and answer, the references each answer cites, and the work product
  at the end; to read or paste into a document.
- CSV: one row per message (number, role, text, cited references), for Excel. Column names in
  English, as in any data file; written with a BOM so Excel reads the accents.
- JSON: everything, also the search steps, settings and costs.
- PDF: the Markdown turned into HTML (markdown library) and laid out by fpdf2 with DejaVu Sans
  (assets/fonts), which has the signs regulations use (≥ ≤ → –). Ends with the disclaimer.
"""

import csv
import io
import json
from datetime import date

import markdown
from fpdf import FPDF
from fpdf.fonts import FontFace

from rulebook import i18n, settings
from rulebook.conversations import Workspace, citation_numbers, reference_line

PDF_COLOUR = (18, 64, 224)  # The app's cobalt.


def _cited(message: dict) -> list[dict]:
    numbers = citation_numbers(message["content"])
    return sorted((s for s in message.get("sources", []) if s["number"] in numbers), key=lambda s: s["number"])


def _references(sources: list[dict], lang: str) -> str:
    page = i18n.t("ask.page_short", lang)
    return "\n".join(f"- {reference_line(s, page)}" for s in sources)


def document_markdown(workspace: Workspace, lang: str = settings.DEFAULT_LANGUAGE) -> str:
    """The work product as Markdown, with the list of the references it cites."""
    text = f"# {workspace.document_title}\n\n{workspace.document}\n"
    cited = workspace.cited_in_document()
    if cited:
        text += f"\n## {i18n.t('ask.references', lang)}\n\n{_references(cited, lang)}\n"
    return text


def to_markdown(conversation: dict, lang: str = settings.DEFAULT_LANGUAGE) -> str:
    """The conversation as Markdown, with its work product at the end."""
    parts = [
        f"# {i18n.t('ask.conversation', lang)}: {conversation['title']}",
        f"*{i18n.t('ask.exported_on', lang, date=date.today().isoformat())}*",
    ]
    for message in conversation["messages"]:
        speaker = i18n.t("ask.you", lang) if message["role"] == "user" else i18n.t("ask.assistant", lang)
        parts.append(f"## {speaker}\n\n{message['content']}")
        cited = _cited(message)
        if cited:
            parts.append(f"**{i18n.t('ask.references', lang)}**\n\n{_references(cited, lang)}")
    workspace = Workspace.from_json(conversation["workspace"])
    if workspace.document:
        parts.append("---\n\n" + document_markdown(workspace, lang))
    parts.append(f"---\n\n*{i18n.t('common.not_legal_advice', lang)}*")
    return "\n\n".join(parts) + "\n"


def to_csv(conversation: dict) -> bytes:
    """One row per message. UTF-8 with BOM, for Excel."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["number", "role", "text", "references"])
    for number, message in enumerate(conversation["messages"], start=1):
        references = "; ".join(reference_line(s) for s in _cited(message))
        writer.writerow([number, message["role"], message["content"], references])
    return output.getvalue().encode("utf-8-sig")


def to_json(conversation: dict) -> str:
    return json.dumps(conversation, ensure_ascii=False, indent=1)


def markdown_pdf(title: str, text: str, footer: str = "") -> bytes:
    """A Markdown text as an A4 PDF (DejaVu Sans)."""
    # The model's text may contain HTML tags; escaped, they are printed as written.
    html = markdown.markdown(text.replace("<", "&lt;"), extensions=["tables", "sane_lists"])
    if footer:
        html += f"<p><i>{footer.replace('<', '&lt;')}</i></p>"
    pdf = FPDF(format="A4")
    pdf.set_title(title)
    for style, file_name in (("", "DejaVuSans.ttf"), ("B", "DejaVuSans-Bold.ttf"), ("I", "DejaVuSans-Oblique.ttf"),
                             ("BI", "DejaVuSans-Bold.ttf")):
        pdf.add_font("DejaVu", style, str(settings.FONTS_DIR / file_name))
    pdf.add_page()
    pdf.set_font("DejaVu", size=10)
    headings = {f"h{level}": FontFace(color=PDF_COLOUR, size_pt=size) for level, size in ((1, 18), (2, 14), (3, 12))}
    pdf.write_html(html, font_family="DejaVu", li_prefix_color=PDF_COLOUR, tag_styles=headings)
    return bytes(pdf.output())


def document_pdf(workspace: Workspace, lang: str = settings.DEFAULT_LANGUAGE) -> bytes:
    """The work product as PDF, with its references and the disclaimer."""
    return markdown_pdf(workspace.document_title, document_markdown(workspace, lang), i18n.t("common.not_legal_advice", lang))


def to_pdf(conversation: dict, lang: str = settings.DEFAULT_LANGUAGE) -> bytes:
    """The whole conversation as PDF (the Markdown export laid out)."""
    return markdown_pdf(conversation["title"] or "Rulebook", to_markdown(conversation, lang))
