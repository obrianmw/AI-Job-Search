"""Turns any supported file into text, or into images when there is no text to read."""
import email
import email.policy
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
from bs4 import BeautifulSoup
from django.conf import settings

IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
SUPPORTED = {".pdf", ".docx", ".odt", ".rtf", ".txt", ".md", ".html", ".htm", ".eml"} | IMAGES
ACCEPT = ",".join(sorted(SUPPORTED))
MAX_TEXT = 60_000
MAX_PAGES = 8


class DocumentError(Exception):
    pass


@dataclass
class DocumentText:
    text: str = ""
    images: list = field(default_factory=list)  # PNG bytes


def html_to_text(html):
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "head"]):
        tag.decompose()
    for tag in soup.find_all(["p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "tr", "section", "article"]):
        tag.insert_before("\n- " if tag.name == "li" else "\n")
    return tidy(soup.get_text(" "))


def tidy(text):
    text = text.replace("\xa0", " ").replace("\x00", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()[:MAX_TEXT]


def decode(raw):
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


def check_upload(name, size):
    ext = Path(name).suffix.lower()
    if ext == ".doc":
        raise DocumentError("Old Word files (.doc) can't be read. Save it as .docx or PDF and add it again.")
    if ext not in SUPPORTED:
        raise DocumentError(f"{ext or 'This file type'} isn't supported. Use PDF, Word (.docx), an image, text, RTF, HTML, OpenDocument or a saved email (.eml).")
    if size > settings.MAX_UPLOAD_BYTES:
        raise DocumentError(f"{name} is larger than {settings.MAX_UPLOAD_BYTES // 1024 // 1024} MB.")


def read_document(path):
    path = Path(path)
    check_upload(path.name, path.stat().st_size)
    ext = path.suffix.lower()
    try:
        if ext == ".pdf":
            result = _pdf(path)
        elif ext in IMAGES:
            result = DocumentText(images=[_image(path)])
        elif ext == ".docx":
            result = DocumentText(_docx(path))
        elif ext == ".odt":
            result = DocumentText(_odt(path))
        elif ext == ".rtf":
            from striprtf.striprtf import rtf_to_text
            result = DocumentText(tidy(rtf_to_text(decode(path.read_bytes()), errors="ignore")))
        elif ext == ".eml":
            result = DocumentText(_eml(path))
        elif ext in {".html", ".htm"}:
            result = DocumentText(html_to_text(decode(path.read_bytes())))
        else:
            result = DocumentText(tidy(decode(path.read_bytes())))
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError(f"{path.name} couldn't be opened. It may be damaged or password protected.") from exc
    if not result.text and not result.images:
        raise DocumentError(f"{path.name} has no readable text.")
    return result


def _pdf(path):
    with pymupdf.open(stream=path.read_bytes(), filetype="pdf") as doc:
        if doc.needs_pass:
            raise DocumentError("This PDF is password protected. Save an unlocked copy and add it again.")
        text = tidy("\n".join(page.get_text(sort=False) for page in doc))
        if len(text) >= 80 * min(len(doc), 3):
            return DocumentText(text)
        images = []
        for page in list(doc)[:MAX_PAGES]:
            zoom = min(2.0, 1600 / max(page.rect.width, page.rect.height, 1))
            images.append(page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("png"))
        return DocumentText(text, images)


def _image(path):
    pix = pymupdf.Pixmap(path.read_bytes())
    if pix.colorspace is None or pix.colorspace.n > 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    while max(pix.width, pix.height) > 3200:
        pix.shrink(1)
    return pix.tobytes("png")


def _docx(path):
    import docx
    from docx.table import Table
    lines = []
    for block in docx.Document(str(path)).iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                cells = dict.fromkeys(c.text.strip() for c in row.cells if c.text.strip())
                lines.append(" | ".join(cells))
        else:
            lines.append(block.text)
    return tidy("\n".join(lines))


def _odt(path):
    with zipfile.ZipFile(path) as z:
        if z.getinfo("content.xml").file_size > 20_000_000:
            raise DocumentError("This document is too large to read.")
        soup = BeautifulSoup(z.read("content.xml"), "html.parser")
    return tidy("\n".join(p.get_text() for p in soup.find_all(["text:p", "text:h"])))


def _eml(path):
    msg = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
    body = msg.get_body(preferencelist=("html", "plain"))
    text = body.get_content() if body else ""
    if body and body.get_content_type() == "text/html":
        soup = BeautifulSoup(text, "html.parser")
        # Alert emails keep each vacancy behind a link, so keep the addresses.
        for a in soup.find_all("a", href=True):
            if a["href"].startswith("http") and a.get_text(strip=True):
                a.append(f" [{a['href'][:300]}] ")
        text = html_to_text(str(soup))
    return tidy(f"Subject: {msg['subject'] or ''}\nFrom: {msg['from'] or ''}\n\n{text}")
