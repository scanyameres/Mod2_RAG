"""Export of a conversation as Markdown, CSV or JSON, and of the work product as PDF (no Streamlit code).

All three take a conversation as page_chat.py builds it for the history (user_store.py):
a dict with "id", "title", "messages", "workspace", "settings" and "usage".

- Markdown: to read or to paste into a document: every question and answer, the references
  each answer cites, and the work product at the end. Labels in the user's language.
- CSV: one row per message (number, role, text, cited references), for Excel. The column
  names stay English, as in any data file. Written with a BOM, so Excel reads the accents.
- JSON: the complete conversation, also the search steps, settings and costs; the same
  format as the saved history.
- PDF (only the work product, document_pdf()): its Markdown (Workspace.export_document(), with
  the list of references) is turned into HTML (markdown library), which fpdf2 lays out.

Public: to_markdown(), to_csv(), to_json(), document_pdf().
"""

import csv
import io
import json
from datetime import date

import markdown
from fpdf import FPDF
from fpdf.fonts import FontFace

from scanya_ae_afa_updated0209_2_5 import settings, translations
from scanya_ae_afa_updated0209_2_5.workspace import Workspace, citation_numbers, reference_list


def _cited_sources(message: dict) -> list[dict]:
    """The passages an assistant message cites, by number (none for a user message)."""
    numbers = citation_numbers(message["content"])
    cited = [source for source in message.get("sources", []) if source["number"] in numbers]
    return sorted(cited, key=lambda source: source["number"])


def to_markdown(conversation: dict, language: str = translations.DEFAULT_LANGUAGE) -> str:
    """The conversation as a Markdown text, with its work product at the end."""

    def text(key: str, **values) -> str:
        return translations.text(key, language, **values)

    parts = [
        f"# {text('conversation')}: {conversation['title']}",
        f"*{text('exported_on', date=date.today().isoformat())}*",
    ]
    for message in conversation["messages"]:
        speaker = text("you") if message["role"] == "user" else text("assistant")
        parts.append(f"## {speaker}\n\n{message['content']}")
        cited = _cited_sources(message)
        if cited:
            parts.append(f"**{text('references')}**\n\n{reference_list(cited, language)}")
    workspace = Workspace(**conversation["workspace"])
    if workspace.document:
        parts.append("---\n\n" + workspace.export_document(language))
    return "\n\n".join(parts) + "\n"


def to_csv(conversation: dict) -> bytes:
    """The conversation as CSV: one row per message. UTF-8 with BOM, for Excel."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["number", "role", "text", "references"])
    for number, message in enumerate(conversation["messages"], start=1):
        references = "; ".join(
            f"[{source['number']}] {source['source']}" + (f", p. {source['page']}" if source["page"] else "")
            for source in _cited_sources(message)
        )
        writer.writerow([number, message["role"], message["content"], references])
    return output.getvalue().encode("utf-8-sig")


def to_json(conversation: dict) -> str:
    """The complete conversation as JSON (the format of the saved history)."""
    return json.dumps(conversation, ensure_ascii=False, indent=1)


# Colour of the PDF's headings and list markers: the green of the knowledge base in the app
# (flow_diagram.COLOURS["knowledge"]).
PDF_COLOUR = (47, 111, 98)


def document_pdf(workspace: Workspace, language: str = translations.DEFAULT_LANGUAGE) -> bytes:
    """The work product as a PDF: title, the document, the references it cites (A4, DejaVu Sans).

    `language`: language of the labels added to the document ("References", "page").
    """
    text = workspace.export_document(language)
    # The model's text may contain HTML tags; escaped, they are printed as they are written.
    html = markdown.markdown(text.replace("<", "&lt;"), extensions=["tables", "sane_lists"])

    pdf = FPDF(format="A4")
    pdf.set_title(workspace.document_title)
    for style, file_name in (("", "DejaVuSans.ttf"), ("B", "DejaVuSans-Bold.ttf"), ("I", "DejaVuSans-Oblique.ttf")):
        pdf.add_font("DejaVu", style, settings.FONTS_DIR / file_name)
    pdf.add_font("DejaVu", "BI", settings.FONTS_DIR / "DejaVuSans-Bold.ttf")  # Bold italic: bold is enough.
    pdf.add_page()
    pdf.set_font("DejaVu", size=10)
    headings = {f"h{level}": FontFace(color=PDF_COLOUR, size_pt=size) for level, size in ((1, 18), (2, 14), (3, 12))}
    pdf.write_html(html, font_family="DejaVu", li_prefix_color=PDF_COLOUR, tag_styles=headings)
    return bytes(pdf.output())
