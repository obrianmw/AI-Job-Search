"""Reads the user's own page behind a link: a website, portfolio, online profile or CV file."""
import re
import tempfile
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup

from .documents import SUPPORTED, DocumentError, DocumentText, decode, html_to_text, read_document
from .net import FetchError, Refused, safe_get

MORE = re.compile(r"\b(about|bio|cv|resume|résumé|curriculum|experience|skills|services|projects|portfolio|contact)\b", re.I)
MAX_MORE = 4
MAX_TEXT = 60_000
MIN_TEXT = 150
TYPES = {"application/pdf": ".pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx"}
BY_HAND = "Open the page yourself, save it as a PDF, and add that file here."


def _file(ctype, body, url):
    ext = TYPES.get(ctype.split(";")[0].strip().lower()) or Path(urlsplit(url).path).suffix.lower()
    if ext not in SUPPORTED:
        raise FetchError("That link isn't a page or document that can be read. Download the file and add it here instead.")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"profile{ext}"
        path.write_bytes(body)
        return read_document(path)


def _page(body, url):
    """(text, links worth reading as well)"""
    soup = BeautifulSoup(decode(body), "html.parser")
    head = [soup.title.get_text(" ", strip=True)] if soup.title else []
    for tag in soup.find_all("meta", attrs={"name": "description"}):
        head.append(tag.get("content", ""))
    more = []
    for a in soup.find_all("a", href=True):
        href, label = a["href"].strip(), a.get_text(" ", strip=True)
        if href.startswith(("mailto:", "tel:")) or "linkedin.com/in/" in href:
            a.append(f" [{href[:200]}]")
            continue
        try:
            link = urldefrag(urljoin(url, href)).url
            same = urlsplit(link).netloc == urlsplit(url).netloc
        except ValueError:
            continue
        # Only short menu labels, or addresses such as /about: not every post that mentions "projects".
        name = urlsplit(link).path.rstrip("/").rsplit("/", 1)[-1]
        if same and link not in more and ((len(label) <= 30 and MORE.search(label)) or MORE.fullmatch(name.rsplit(".", 1)[0])):
            more.append(link)
    return "\n".join([*head, html_to_text(str(soup))]).strip(), more


def fetch_profile(url):
    """Returns (DocumentText, number of pages read)."""
    try:
        ctype, body, final = safe_get(url)
    except Refused as exc:
        raise FetchError(f"{urlsplit(url).hostname} doesn't allow automated reading. {BY_HAND}") from exc
    if "html" not in ctype:
        return _file(ctype, body, final), 1
    text, more = _page(body, final)
    texts, images, seen = [text], [], {url.rstrip("/"), final.rstrip("/")}
    # A shared site (github.com/name) has its own About and Contact pages, so only follow links below the user's address.
    base = final.rstrip("/") + "/" if urlsplit(final).path.strip("/") else urljoin(final, "/")
    for link in [x for x in more if x.startswith(base) and x.rstrip("/") not in seen][:MAX_MORE]:
        try:
            ctype, body, link = safe_get(link)
            if "html" in ctype:
                extra = _page(body, link)[0]
            else:
                content = _file(ctype, body, link)
                extra, images = content.text, images + content.images
        except (FetchError, DocumentError):
            continue
        texts.append(f"\n--- {link} ---\n{extra}")
    result = "\n".join(texts)[:MAX_TEXT]
    if len(result) < MIN_TEXT and not images:
        raise FetchError(f"That page shows almost no text to automated readers. {BY_HAND}")
    return DocumentText(result, images[:8]), len(texts)
