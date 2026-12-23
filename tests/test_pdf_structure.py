"""PDFs are cut along their own structure: bookmarks, else the layout of their headings."""

import pymupdf

from scanya_ae_afa_updated0209_2_5 import chunking


def _pdf(pages: list[list[tuple[str, float, bool]]], toc: list | None = None) -> bytes:
    """A PDF whose pages hold (text, font size, bold) lines, plus optional bookmarks."""
    doc = pymupdf.open()
    for lines in pages:
        page = doc.new_page()
        page.insert_text((300, 30), "Running header of the regulation", fontsize=8)  # repeats on every page
        y = 90
        for text, size, bold in lines:
            page.insert_text((72, y), text, fontsize=size, fontname="hebo" if bold else "helv")
            y += size * 2
    if toc:
        doc.set_toc(toc)
    return doc.tobytes()


BODY = "The width of the corridor shall be at least one metre and twenty centimetres."


def test_bookmarks_give_the_sections_and_headers_are_dropped():
    pages = [[("Chapter 1 Escape routes", 14, True), (BODY, 10, False)],
             [("Article 2 Doors", 12, True), (BODY, 10, False)],
             [(BODY, 10, False)],
             [("Chapter 2 Lighting", 14, True), (BODY, 10, False)]]
    toc = [[1, "Chapter 1 Escape routes", 1], [2, "Article 2 Doors", 2], [1, "Chapter 2 Lighting", 4]]
    chunks = chunking.split_file("rules.pdf", _pdf(pages, toc))
    assert [(c.page, c.section) for c in chunks] == [
        (1, "Chapter 1 Escape routes"),
        (2, "Chapter 1 Escape routes › Article 2 Doors"),
        (3, "Chapter 1 Escape routes › Article 2 Doors"),
        (4, "Chapter 2 Lighting"),
    ]
    assert not any("Running header" in c.text for c in chunks)


def test_without_bookmarks_the_heading_layout_is_used():
    pages = [[("Article 1 Scope", 10, True), (BODY, 10, False), ("Article 2 Width", 10, True), (BODY, 10, False)],
             [("Article 3 Height", 10, True), (BODY, 10, False)]]
    chunks = [c for c in chunking.split_file("rules.pdf", _pdf(pages)) if BODY in c.text]
    # (the running header stays here: it is only recognised in documents of 4 pages or more)
    assert [c.section for c in chunks] == ["Article 1 Scope", "Article 2 Width", "Article 3 Height"]


def test_text_files_keep_the_heading_rules():
    chunks = chunking.split_file("notes.md", b"# Doors\n\nAt least 80 cm wide.")
    assert chunks[0].section and chunks[0].page is None
