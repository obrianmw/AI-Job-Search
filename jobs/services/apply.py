"""Quick apply: the email template, and the attachments as separate files or one document, in PDF or Word."""
import re
import shutil
from pathlib import Path

import pymupdf
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from ..models import ProfileDocument, SentEmail, SupportingFile
from . import export
from .documents import IMAGES

FORMATS = [("pdf", "PDF", "Looks the same on every device"), ("docx", "Word", "Choose it when the advert asks for Word")]
PACKS = [("separate", "Separate files", "CV, letter and certificates each on their own"), ("one", "One document", "Everything joined: letter, CV, then certificates")]
MAX_TOTAL = 17 * 1024 * 1024  # Emails grow by a third when sent, and Gmail stops at 25 MB.
MAX_RECIPIENTS = 5


class ApplyError(Exception):
    pass


# Email --------------------------------------------------------------------
def listing(items):
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def template(v, p):
    """A plain email built only from the advert and the profile, for when the Writer hasn't prepared one."""
    at = f" at {v.company}" if v.company else ""
    if v.kind == "task":
        subject, opening = f"Proposal: {v.title}", f"I would like to offer my services for your project, {v.title}."
    else:
        subject, opening = f"Application for {v.title}", f"I would like to apply for the position of {v.title}{at}."
    advert = f"{v.title}\n{v.description}"
    shared = [s for s in p.background.get("skills", []) if len(s) > 1 and re.search(rf"(?<!\w){re.escape(s)}(?!\w)", advert, re.I)][:5]
    skills = f" My skills include {listing(shared)}, which your advert mentions." if shared else ""
    body = [f"Dear {v.contact_name or 'Hiring Manager'},", f"{opening}{skills}", "Please find my application documents attached.",
            "I would welcome the chance to discuss how I can help. Thank you for your time.",
            "\n".join(x for x in ("Kind regards,", p.full_name, p.phone, p.email, p.portfolio_url) if x)]
    return {"subject": subject[:300], "body": "\n\n".join(body)}


def recipients(text):
    """The typed addresses. Raises ApplyError when there are none or one looks wrong."""
    found = list(dict.fromkeys(a for a in re.split(r"[,;\s]+", text or "") if a))
    if not found:
        raise ApplyError("Enter the email address to send this to.")
    if len(found) > MAX_RECIPIENTS:
        raise ApplyError(f"Send to at most {MAX_RECIPIENTS} addresses.")
    for address in found:
        try:
            validate_email(address)
        except ValidationError:
            raise ApplyError(f"“{address}” isn't a complete email address.")
    return found


def advert_addresses(v):
    found = re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", v.description)
    return list(dict.fromkeys(a.lower() for a in found))[:6]


# Documents an advert asks for ---------------------------------------------
CERTIFICATES = ["msce", "alevel", "certificate", "diploma", "degree", "masters", "professional", "licence"]
SENDING = re.compile(r"\b(submit\w*|attach\w*|enclos\w*|send|sent|sending|forward(?:ed)?|e-?mail (?:your|their|a|the)|accompan\w+|together with|along with|"
                     r"cop(?:y|ies) of|application letters?|curriculum vitae|please (?:include|provide|share|upload)|(?:include|provide|share|upload) (?:your|copies|certified))\b", re.I)
NOT_NOW = re.compile(r"\b(do not|don['’]t|should not|must not|need not|no need|shortlisted|successful (?:candidate|applicant)s?|if selected|upon (?:offer|request))\b", re.I)


def _paper(words):
    """A qualification counts only when its paper is wanted: "copy of your degree", not "a degree in IT"."""
    return rf"\b(?:cop(?:y|ies)|certified|scanned)\b[^.;]{{0,60}}\b(?:{words})\b|\b(?:{words})\s+certificate\b"


ASKS = [(label, re.compile(pattern, re.I), kinds) for label, pattern, kinds in (
    ("National ID", r"\bnational\s+id\w*|\bidentity (?:card|document)s?|\bproof of identi\w+|\bidentification (?:card|document)s?|\bID cards?\b|\bcop(?:y|ies) of (?:\w+ ){0,2}IDs?\b", ["id"]),
    ("Passport", r"\bpassports?\b(?![\s-]*(?:sized?|photo))", ["passport"]),
    ("Birth certificate", r"\bbirth certificates?\b", ["birth"]),
    ("Driving licence", r"\bdriv\w+(?:['’]s)?\s+licen[cs]es?\b", ["driving"]),
    ("Passport-size photo", r"\bpassport[\s-]*(?:sized?|photo\w*)|\brecent photo\w*", ["photo"]),
    ("Certificates", r"(?<!birth )\bcertificates\b|\bcopies of (?:\w+ ){0,3}(?:qualifications|credentials)\b|\bacademic (?:documents|papers|credentials)\b", CERTIFICATES),
    ("MSCE / O-Level", _paper(r"MSCE|O[\s-]?levels?|school leaving"), ["msce"]),
    ("A-Level", _paper(r"A[\s-]levels?"), ["alevel"]),
    ("Diploma", _paper("diplomas?"), ["diploma"]),
    ("Degree", _paper(r"degrees?|bachelor\S*"), ["degree", "masters"]),
    ("Academic transcript", r"\btranscripts?\b", ["transcript"]),
    ("Professional licence", r"\b(?:professional|practi[sc]ing) (?:registration|licen[cs]e|membership|certificate)", ["licence"]),
    ("Reference letter", r"\b(?:reference|recommendation) letters?\b|\bletters? of (?:reference|recommendation)\b", ["reference"]),
    ("Police clearance", r"\bpolice (?:clearance|report|certificate)", ["police"]),
    ("Portfolio or work samples", r"\bportfolio\b|\bwork samples?\b|\bsamples? of (?:\w+ ){0,2}work\b", ["portfolio"]),
)]
EITHER = re.compile(r"(?:\bID\w*|identity card)[^.;]{0,20}(?:\bor\b|/)[^.;]{0,20}passport|passport[^.;]{0,20}(?:\bor\b|/)[^.;]{0,25}(?:\bID\b|identity)", re.I)


def how_to_apply(text):
    """The sentences that say what to send, including a list that follows one ("Submit the following:")."""
    found, kind = [], ""  # kind: "" outside a list, "open" just after its heading, then how its items look.
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            kind = "" if kind == "plain" else kind
            continue
        item = "bullet" if re.match(r"[-•*–\d(]", line) else "plain" if len(line) < 70 and not line.endswith(":") else ""
        if kind and item and kind in ("open", item):
            kind = item
            found.append(line)
            continue
        parts = [s for s in re.split(r"(?<=[.!?])\s+", line) if SENDING.search(s) and not NOT_NOW.search(s)]
        found += parts
        kind = "open" if line.endswith(":") and parts else ""
    return found


def asked_for(v):
    """[(label, types that answer it, whether one of them is enough)] from the advert's own words. No AI is involved."""
    lines = how_to_apply(v.description)
    asks = [(label, kinds, False) for label, pattern, kinds in ASKS if any(pattern.search(s) for s in lines)]
    names = {label for label, *_ in asks}
    if "Certificates" in names:  # It already covers each kind of certificate.
        asks = [a for a in asks if a[0] == "Certificates" or not set(a[1]) <= set(CERTIFICATES)]
    if {"National ID", "Passport"} <= names and any(EITHER.search(s) for s in lines):
        asks = [("National ID or passport", ["id", "passport"], True)] + [a for a in asks if a[0] not in ("National ID", "Passport")]
    return asks


def matching(v, docs):
    """({key: what it answers} for the documents the advert asks for, [what is asked for but not on file])."""
    keys, missing = {}, []
    for label, kinds, one_is_enough in asked_for(v):
        have = [k for k in kinds if any(d["kind"] == k for d in docs)]
        if label == "Certificates":  # A transcript stands in where that school hasn't issued a certificate yet.
            schools = {d["issuer"].lower() for d in docs if d["kind"] in kinds}
            stand_in = [d["key"] for d in docs if d["kind"] == "transcript" and d["issuer"].lower() not in schools]
            keys.update(dict.fromkeys(stand_in, label))
            have = have or stand_in
        if not have:
            missing.append(label)
        for d in docs:
            if d["kind"] in (have[:1] if one_is_enough else have):
                keys[d["key"]] = label
    return keys, missing


# Attachments --------------------------------------------------------------
def supporting():
    """Certificates, IDs and the like that can be attached. `own` ones can be removed in Quick apply."""
    out = [{"key": f"s{f.pk}", "name": f.title, "path": f.file.path, "own": True, "kind": f.kind, "titled": f.title != f.name, "pk": f.pk, "issuer": f.issuer,
            "note": f.issuer if f.issuer not in f.title else ""} for f in SupportingFile.objects.order_by("pk")]
    return out + [{"key": f"p{d.pk}", "name": d.name, "path": d.file.path, "own": False, "kind": "", "titled": False, "pk": d.pk, "issuer": "", "note": ""}
                  for d in ProfileDocument.objects.exclude(file="").order_by("pk")]


def profile_cv(p):
    """The full profile as a CV, for when the Writer hasn't tailored one."""
    b = p.background
    jobs = [{**e, "bullets": [l.strip() for l in e.get("details", "").splitlines() if l.strip()]} for e in b.get("experience", [])]
    return {**{k: b.get(k, []) for k in ("skills", "education", "certifications", "projects", "languages")},
            "headline": p.headline, "summary": p.summary, "experience": jobs}


def clean(name):
    return re.sub(r"\s+", " ", re.sub(r"[^\w .()&-]+", "", name)).strip(" .")[:110] or "document"


def pictures(path):
    """Every page of a PDF or picture as a JPEG, turned the right way up and small enough to email."""
    out = []
    with pymupdf.open(path) as doc:
        for page in doc:
            pix = page.get_pixmap(matrix=pymupdf.Matrix(*[1700 / max(page.rect.width, page.rect.height)] * 2), alpha=False)
            out.append(pix.tobytes("jpg", jpg_quality=85))
    return out


def joinable(path):
    """Whether a file can become pages of another document."""
    ext = Path(path).suffix.lower()
    if ext != ".pdf" and ext not in IMAGES:
        return False
    try:
        with pymupdf.open(path) as doc:
            return not doc.needs_pass and len(doc) > 0
    except (RuntimeError, ValueError, OSError):
        return False


def one_pdf(parts, extras):
    with pymupdf.open() as out:
        for data in parts:
            with pymupdf.open(stream=data, filetype="pdf") as d:
                out.insert_pdf(d)
        for path in extras:
            if Path(path).suffix.lower() == ".pdf":
                with pymupdf.open(path) as d:
                    out.insert_pdf(d)
            else:
                for jpg in pictures(path):
                    page = out.new_page(width=595, height=842)
                    page.insert_image(page.rect + (36, 36, -36, -36), stream=jpg)
        return out.tobytes(garbage=3, deflate=True)


def build(v, app, p, choice):
    """Returns ([(file name, bytes)], [notes]) for the chosen attachments."""
    fmt, extras, notes, files = choice["format"], [], [], []
    cv = (app.cv if app else profile_cv(p)) if choice["cv"] else None
    letter = app.cover_letter if choice["letter"] and app and app.cover_letter.strip() else ""
    # A typed document is named for the person opening it, such as "Ada Banda National ID.pdf".
    chosen = [(clean(f"{p.full_name} {d['name']}") + Path(d["path"]).suffix.lower() if d["titled"] else d["name"], d["path"])
              for d in supporting() if d["key"] in choice["files"]]
    for name, path in chosen:
        if not Path(path).is_file():
            raise ApplyError(f"{name} is no longer on this laptop. Remove it and add it again.")
    if choice["pack"] == "one":
        extras = [(n, f) for n, f in chosen if joinable(f)]
        for n, f in chosen:
            if (n, f) not in extras:
                notes.append(f"{n} couldn't be joined to the others, so it's attached on its own.")
        chosen = [c for c in chosen if c not in extras]
        if cv or letter or extras:
            paths = [f for _, f in extras]
            if fmt == "pdf":
                data = one_pdf([d for d in (export.letter_pdf(letter, p) if letter else None, export.cv_pdf(cv, p) if cv else None) if d], paths)
            else:
                data = export.joined_docx(letter, cv, [jpg for f in paths for jpg in pictures(f)], p)
            files.append((clean(f"{p.full_name} Application {v.title}") + "." + fmt, data))
    else:
        if cv:
            files.append((clean(f"{p.full_name} CV") + "." + fmt, (export.cv_pdf if fmt == "pdf" else export.cv_docx)(cv, p)))
        if letter:
            kind = "Proposal" if v.kind == "task" else "Cover letter"
            files.append((clean(f"{p.full_name} {kind}") + "." + fmt, (export.letter_pdf if fmt == "pdf" else export.letter_docx)(letter, p)))
    taken = {n.lower() for n, _ in files}
    for name, path in chosen:
        stem, ext = clean(Path(name).stem), Path(path).suffix.lower()
        final, n = stem + ext, 2
        while final.lower() in taken:
            final, n = f"{stem} ({n}){ext}", n + 1
        taken.add(final.lower())
        files.append((final, Path(path).read_bytes()))
    total = sum(len(d) for _, d in files)
    if total > MAX_TOTAL:
        raise ApplyError(f"The attachments come to {total / 1048576:.0f} MB, and most mailboxes refuse more than 17 MB. Leave some out or use smaller scans.")
    return files, notes


# Drafts -------------------------------------------------------------------
def folder(mail):
    return settings.MEDIA_ROOT / "sent" / str(mail.pk)


def discard(mail):
    shutil.rmtree(folder(mail), ignore_errors=True)
    mail.delete()


def save_draft(v, to, subject, body, choice, files, notes):
    """Keeps the exact email and files, so what is reviewed is what gets sent."""
    for old in SentEmail.objects.filter(vacancy=v, status__in=["draft", "failed"]):
        discard(old)
    mail = SentEmail.objects.create(vacancy=v, to=", ".join(to), subject=subject, body=body, choice=choice, notes=notes,
                                    files=[{"name": n, "size": len(d)} for n, d in files])
    folder(mail).mkdir(parents=True, exist_ok=True)
    for name, data in files:
        (folder(mail) / name).write_bytes(data)
    return mail
