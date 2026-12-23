"""The project report: the dossier written out as a document (printable page, Markdown, PDF).

One source, three renderings: `blocks()` turns the dossier into a list of simple blocks
(kind, text), and the page template, `markdown()` and `pdf()` each draw those blocks. Kinds:
h1, h2, p, li (a list item), sub (an indented, smaller line under an item), note.

The PDF uses fpdf2 with the DejaVu fonts of assets/fonts (they have every character the
reports need: ≥ ≤ → – and the accents of Catalan and Spanish).
"""

from __future__ import annotations

from datetime import date

from rulebook import dossier, i18n, settings


_MARK = {"complies": " ✓", "action": " !", "not_relevant": " –"}  # a section's review in the lists


def blocks(project_id: int, lang: str) -> list[tuple[str, str]]:
    """The report as (kind, text) blocks, in `lang` (facts and reasons as stored)."""
    t = lambda key, **kw: i18n.t(key, lang, **kw)  # noqa: E731
    v = dossier.view(project_id)
    p = v["project"]
    out: list[tuple[str, str]] = [("h1", t("dossier.report_title", name=p["name"])),
                                  ("note", t("dossier.report_draft", date=date.today().isoformat()))]
    out.append(("h2", t("dossier.report_project")))
    if p["brief"]:
        out.append(("p", p["brief"]))
    for key, fact in v["facts"].items():
        if fact["value"]:
            mark = "" if fact["confirmed"] else f" ({t('dossier.unconfirmed')})"
            out.append(("li", f"{t(f'dossier.fact_{key}')}: {fact['value']}{mark}"))
    sections = [("applies", "dossier.report_applies"), ("check", "dossier.report_check")]
    for verdict, heading in sections:
        docs = v["documents"][verdict]
        if not docs:
            continue
        out.append(("h2", t(heading, count=len(docs))))
        for d in docs:
            out.append(("li", f"{d['title']}: {d['reason']}"))
            if d["sections"]:
                out.append(("sub", t("dossier.report_sections") + " "
                            + "; ".join(f"{s['title']} (p. {s['page_start']}){_MARK.get(s['review']['status'], '')}"
                                        for s in d["sections"])))
    r = v["review"]
    if r["total"]:
        out.append(("h2", t("dossier.step3_title")))
        out.append(("p", t("dossier.report_review", reviewed=r["reviewed"], total=r["total"], action=r["action"])))
        noted = [(d, s) for verdict in ("applies", "check") for d in v["documents"][verdict] for s in d["sections"]
                 if s["review"]["status"] == "action" or s["review"]["note"]]
        noted.sort(key=lambda x: x[1]["review"]["status"] != "action")  # needs action first
        for d, s in noted:
            status = t(f"dossier.s_{s['review']['status'] or 'pending'}")
            out.append(("li", f"{d['title']} › {s['title']} (p. {s['page_start']})"))
            out.append(("sub", t("dossier.report_mark", status=status, note=s["review"]["note"] or "–")))
    issues = [(d, s, q) for verdict in ("applies", "check") for d in v["documents"][verdict] for s in d["sections"]
              if s["check"] for q in s["check"]["requirements"] if q["status"] == "does_not_comply"]
    if issues:
        out.append(("h2", t("dossier.report_check_issues", count=len(issues))))
        for d, s, q in issues:
            out.append(("li", f"{d['title']} › {s['title']} (p. {s['page_start']}): {q['requirement']}"))
            out.append(("sub", f"“{q['regulation_quote']}” — “{q['project_quote']}”. {q['explanation']}"))
    if v["documents"]["not_applicable"]:
        out.append(("h2", t("dossier.report_excluded", count=v["counts"]["not_applicable"])))
        for d in v["documents"]["not_applicable"]:
            if d["call"] == "not_relevant":
                out.append(("li", f"{d['title']}: {t('dossier.call_not')}"))
            else:
                out.append(("li", f"{d['title']}: {d['reason']}"))
                out.append(("sub", f"“{d['quote']}”"))
    if v["gaps"]:
        out.append(("h2", t("dossier.report_gaps", count=len(v["gaps"]))))
        out += [("li", f"{g['topic']}: {g['regulation']}") for g in v["gaps"]]
    open_points = [t(f"dossier.q_{k}") for k in v["missing"]] + \
                  [t("dossier.report_confirm", fact=t(f"dossier.fact_{k}")) for k in v["unconfirmed"]]
    if open_points:
        out.append(("h2", t("dossier.report_open")))
        out += [("li", x) for x in open_points]
    out.append(("note", t("dossier.report_disclaimer")))
    return out


def markdown(project_id: int, lang: str) -> str:
    """The report as Markdown."""
    prefix = {"h1": "# ", "h2": "\n## ", "li": "- ", "sub": "  - ", "p": "", "note": "_"}
    lines = []
    for kind, text in blocks(project_id, lang):
        lines.append(prefix[kind] + text + ("_" if kind == "note" else ""))
        if kind in ("h1", "h2", "p", "note"):
            lines.append("")
    return "\n".join(lines).strip() + "\n"


def pdf(project_id: int, lang: str) -> bytes:
    """The report as a PDF (A4)."""
    from fpdf import FPDF

    doc = FPDF(format="A4")
    doc.set_margins(18, 18, 18)
    doc.set_auto_page_break(True, 18)
    fonts = settings.FONTS_DIR
    doc.add_font("DejaVu", "", str(fonts / "DejaVuSans.ttf"))
    doc.add_font("DejaVu", "B", str(fonts / "DejaVuSans-Bold.ttf"))
    doc.add_font("DejaVu", "I", str(fonts / "DejaVuSans-Oblique.ttf"))
    doc.add_page()
    styles = {"h1": ("B", 16, 0, 4), "h2": ("B", 12.5, 0, 4), "p": ("", 10, 0, 2), "li": ("", 10, 4, 1),
              "sub": ("", 8.5, 9, 1.5), "note": ("I", 8.5, 0, 3)}
    for kind, text in blocks(project_id, lang):
        style, size, indent, gap = styles[kind]
        doc.set_font("DejaVu", style, size)
        doc.set_text_color(90 if kind in ("note", "sub") else 20)
        if kind == "h2":
            doc.ln(2)
        doc.set_x(doc.l_margin + indent)
        doc.multi_cell(0, size * 0.5, ("• " if kind == "li" else "") + text)
        doc.ln(gap)
    return bytes(doc.output())
