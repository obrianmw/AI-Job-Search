"""CV and cover letter as Word and PDF, in a simple layout that applicant-tracking software can read."""
import io
import re
from html import escape

import docx
import pymupdf
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

INK = RGBColor(0x1B, 0x3A, 0x34)


def contact(p):
    links = [re.sub(r"^https?://(www\.)?", "", x or "").rstrip("/") for x in (p.portfolio_url, p.linkedin_url)]
    return "  |  ".join(x for x in (p.location, p.phone, p.email, *links) if x)


def dates(row):
    return " to ".join(dict.fromkeys(x for x in (row.get("start"), row.get("end")) if x))


def join(*parts):
    return ", ".join(p for p in parts if p)


def cv_sections(cv):
    """[(heading, [(left, right, bullets)])] shared by both formats."""
    out = []
    if cv.get("summary"):
        out.append(("Profile", [(None, cv["summary"], [])]))
    if cv.get("skills"):
        out.append(("Skills", [(None, ", ".join(cv["skills"]), [])]))
    if cv.get("experience"):
        out.append(("Experience", [(join(e.get("title"), e.get("employer"), e.get("location")), dates(e), e.get("bullets", []))
                                   for e in cv["experience"]]))
    if cv.get("projects"):
        out.append(("Projects", [(e.get("name"), "", [l.strip() for l in [*(e.get("description") or "").splitlines(), e.get("link") or ""] if l.strip()]) for e in cv["projects"]]))
    if cv.get("education"):
        out.append(("Education", [(join(e.get("qualification"), e.get("institution")), dates(e),
                                   [l for l in e.get("details", "").splitlines() if l.strip()]) for e in cv["education"]]))
    if cv.get("certifications"):
        out.append(("Certifications and training", [(join(e.get("name"), e.get("issuer")), e.get("date", ""), []) for e in cv["certifications"]]))
    if cv.get("languages"):
        out.append(("Languages", [(None, ", ".join(l["name"] + (f" ({l['level']})" if l.get("level") else "") for l in cv["languages"]), [])]))
    return out


def _document():
    d = docx.Document()
    for s in d.sections:
        s.page_width, s.page_height = Cm(21), Cm(29.7)
        s.left_margin = s.right_margin = Cm(2.1)
        s.top_margin = s.bottom_margin = Cm(1.8)
    style = d.styles["Normal"]
    style.font.name, style.font.size = "Calibri", Pt(10.5)
    style.paragraph_format.space_after = Pt(4)
    return d


def _save(d):
    buffer = io.BytesIO()
    d.save(buffer)
    return buffer.getvalue()


def _heading(d, text):
    p = d.add_heading(text, level=2)
    p.paragraph_format.space_before, p.paragraph_format.space_after = Pt(12), Pt(4)
    for r in p.runs:
        r.font.name, r.font.size, r.font.color.rgb = "Calibri", Pt(12.5), INK
        r._element.rPr.rFonts.set(qn("w:asciiTheme"), "minorHAnsi")
    border = OxmlElement("w:pBdr")
    line = OxmlElement("w:bottom")
    for k, v in (("val", "single"), ("sz", "6"), ("space", "2"), ("color", "9DB5AE")):
        line.set(qn("w:" + k), v)
    border.append(line)
    # Word expects paragraph settings in a fixed order: borders come before spacing.
    p._p.get_or_add_pPr().insert_element_before(border, "w:shd", "w:tabs", "w:spacing", "w:ind", "w:jc", "w:outlineLvl", "w:rPr")


def _name(d, profile, headline, new_page=False):
    p = d.add_paragraph()
    p.paragraph_format.page_break_before = new_page
    p.paragraph_format.space_after = Pt(0)
    r = p.add_run(profile.full_name)
    r.bold, r.font.size, r.font.color.rgb = True, Pt(22), INK
    if headline:
        p = d.add_paragraph()
        p.paragraph_format.space_after = Pt(2)
        p.add_run(headline).font.size = Pt(12)
    d.add_paragraph().add_run(contact(profile)).font.size = Pt(9.5)


def _write_cv(d, cv, profile, new_page=False):
    _name(d, profile, cv.get("headline"), new_page)
    for title, rows in cv_sections(cv):
        _heading(d, title)
        for left, right, bullets in rows:
            p = d.add_paragraph()
            if left is None:
                p.add_run(right)
            else:
                p.paragraph_format.tab_stops.add_tab_stop(Cm(16.8), WD_TAB_ALIGNMENT.RIGHT)
                p.paragraph_format.space_after = Pt(2)
                p.paragraph_format.keep_with_next = bool(bullets)
                p.add_run(left).bold = True
                if right:
                    p.add_run("\t" + right)
            for b in bullets:
                d.add_paragraph(b, style="List Bullet").paragraph_format.space_after = Pt(1)


def cv_docx(cv, profile):
    d = _document()
    _write_cv(d, cv, profile)
    return _save(d)


def _write_letter(d, text, profile):
    _name(d, profile, "")
    for para in text.split("\n\n"):
        if para.strip():
            d.add_paragraph(para.strip()).paragraph_format.space_after = Pt(9)


def letter_docx(text, profile):
    d = _document()
    _write_letter(d, text, profile)
    return _save(d)


def joined_docx(letter, cv, pages, profile):
    """Letter, CV and certificate pages (JPEG) in one Word document, each starting on a new page."""
    d = _document()
    if letter:
        _write_letter(d, letter, profile)
    if cv:
        _write_cv(d, cv, profile, new_page=bool(letter))
    for i, jpg in enumerate(pages):
        p = d.add_paragraph()
        p.paragraph_format.page_break_before = bool(letter or cv or i)
        p.paragraph_format.space_after = Pt(0)
        shape = p.add_run().add_picture(io.BytesIO(jpg))
        scale = min(Cm(16.8) / shape.width, Cm(25) / shape.height)
        shape.width, shape.height = int(shape.width * scale), int(shape.height * scale)
    return _save(d)


CSS = """body{font-family:sans-serif;font-size:10pt;line-height:1.4;color:#222}
h1{font-size:21pt;margin:0;color:#1b3a34} .head{font-size:12pt;margin:0 0 3pt} .contact{font-size:8.5pt;color:#555;margin:0 0 6pt}
h2{font-size:12pt;color:#1b3a34;margin:12pt 0 4pt} p{margin:0 0 5pt} .row{font-weight:bold;margin:5pt 0 1pt}
.when{font-weight:normal;color:#555} ul{margin:0 0 4pt;padding-left:12pt} li{margin:0 0 1pt}"""


def _pdf(body):
    story = pymupdf.Story(html=f"<body>{body}</body>", user_css=CSS)
    buffer = io.BytesIO()
    writer = pymupdf.DocumentWriter(buffer)
    page = pymupdf.paper_rect("a4")
    more = 1
    while more:
        device = writer.begin_page(page)
        more, _ = story.place(page + (56, 48, -56, -48))
        story.draw(device)
        writer.end_page()
    writer.close()
    return buffer.getvalue()


def _top(profile, headline=""):
    return (f"<h1>{escape(profile.full_name)}</h1>" + (f"<p class='head'>{escape(headline)}</p>" if headline else "")
            + f"<p class='contact'>{escape(contact(profile))}</p>")


def cv_pdf(cv, profile):
    html = _top(profile, cv.get("headline", ""))
    for title, rows in cv_sections(cv):
        html += f"<h2>{escape(title)}</h2>"
        for left, right, bullets in rows:
            if left is None:
                html += f"<p>{escape(right)}</p>"
            else:
                html += f"<p class='row'>{escape(left)}" + (f" <span class='when'>({escape(right)})</span>" if right else "") + "</p>"
            if bullets:
                html += "<ul>" + "".join(f"<li>{escape(b)}</li>" for b in bullets) + "</ul>"
    return _pdf(html)


def letter_pdf(text, profile):
    paras = "".join(f"<p style='margin-bottom:9pt'>{escape(p.strip()).replace(chr(10), '<br/>')}</p>" for p in text.split("\n\n") if p.strip())
    return _pdf(_top(profile) + paras)
