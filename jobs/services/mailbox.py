"""The user's own mailbox: sends alerts to that same address, sends an application when the user presses Send, and looks for
employers' replies without changing anything."""
import email
import email.policy
import imaplib
import mimetypes
import re
import smtplib
import ssl
from datetime import timedelta, timezone as tz
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, getaddresses, make_msgid, parsedate_to_datetime

import keyring
from django.utils import timezone

from .documents import html_to_text, tidy

VAULT = "AI Job Search mailbox"
MAX_MESSAGES = 40
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
# Anyone can have an address at these, so only the exact address counts as the employer.
SHARED = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "ymail.com", "outlook.com", "hotmail.com", "hotmail.co.uk", "live.com",
    "msn.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "gmx.net", "mail.com", "zoho.com",
    "yandex.com", "fastmail.com", "linkedin.com", "indeed.com", "indeedemail.com", "freelancer.com", "upwork.com",
}


class MailError(Exception):
    pass


class Unsure(MailError):
    """The connection broke after sending began, so the email may or may not have gone."""


def connected(prefs):
    return bool(prefs.mail_address)


def save_password(address, password):
    keyring.set_password(VAULT, address, password)


def forget(address):
    try:
        keyring.delete_password(VAULT, address)
    except keyring.errors.PasswordDeleteError:
        pass


def _password(prefs):
    saved = keyring.get_password(VAULT, prefs.mail_address)
    if not saved:
        raise MailError("The mailbox password isn't saved on this laptop any more. Connect the mailbox again in Settings.")
    return saved


def _explain(exc, host):
    if isinstance(exc, (imaplib.IMAP4.error, smtplib.SMTPAuthenticationError)):
        return ("The mailbox refused the sign-in. For Gmail, use a 16-letter app password from your Google account, not your normal password.")
    return f"{host} couldn't be reached. Check the server name and your internet connection."


def _imap(prefs, password=None):
    try:
        box = imaplib.IMAP4_SSL(prefs.imap_host, 993, ssl_context=ssl.create_default_context(), timeout=30)
        box.login(prefs.mail_address, password or _password(prefs))
        return box
    except (imaplib.IMAP4.error, OSError) as exc:
        raise MailError(_explain(exc, prefs.imap_host)) from exc


def _smtp(prefs, password=None):
    try:
        server = smtplib.SMTP_SSL(prefs.smtp_host, 465, context=ssl.create_default_context(), timeout=30)
        server.login(prefs.mail_address, password or _password(prefs))
        return server
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(_explain(exc, prefs.smtp_host)) from exc


def test_sign_in(prefs, password):
    _imap(prefs, password).logout()
    _smtp(prefs, password).quit()


def send_to_self(prefs, subject, body):
    """Alerts and tests. The recipient is always the user's own mailbox."""
    msg = EmailMessage()
    msg["Subject"] = " ".join(subject.split())[:200]
    msg["From"] = formataddr(("AI Job Search", prefs.mail_address))
    msg["To"] = prefs.mail_address
    msg["Message-ID"] = make_msgid(domain="ai-job-search.local")
    msg.set_content(body)
    with _smtp(prefs) as server:
        try:
            server.send_message(msg)
        except (smtplib.SMTPException, OSError) as exc:
            raise MailError("The alert email couldn't be sent. It will be tried again later.") from exc


def send_application(prefs, sender_name, to, subject, body, files):
    """Sends one reviewed application. Only the Send button calls this, never an agent. Returns the addresses that were refused."""
    msg = EmailMessage()
    msg["Subject"] = " ".join(subject.split())
    msg["From"] = formataddr((sender_name, prefs.mail_address))
    msg["To"] = ", ".join(to)
    msg["Message-ID"] = make_msgid(domain=domain_of(prefs.mail_address))
    msg["Date"] = format_datetime(timezone.localtime())
    msg.set_content(body)
    for name, data in files:
        kind = DOCX if name.lower().endswith(".docx") else mimetypes.guess_type(name)[0] or ""
        main, _, sub = kind.partition("/") if kind.startswith(("application/", "image/")) else ("application", "/", "octet-stream")
        msg.add_attachment(data, maintype=main, subtype=sub, filename=name)
    server = _smtp(prefs)  # Nothing has been sent if this fails.
    try:
        return list(server.send_message(msg))
    except smtplib.SMTPRecipientsRefused as exc:
        raise MailError("The address was refused, so nothing was sent. Check it for typing mistakes.") from exc
    except smtplib.SMTPResponseException as exc:
        raise MailError(f"Your mailbox refused the email, so nothing was sent. It said: {_said(exc)}") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise Unsure("The connection broke while sending, so it may or may not have gone. Look in your mailbox's Sent folder before trying again.") from exc
    finally:
        try:
            server.quit()
        except (smtplib.SMTPException, OSError):
            pass


def _said(exc):
    text = exc.smtp_error.decode("utf-8", "replace") if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
    return f"{exc.smtp_code} {' '.join(text.split())[:200]}"


def first_address(text):
    """Adverts write addresses in many ways, such as "Send to a@b.com or c@d.com"."""
    found = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text or "")
    return found[0] if found else ""


def domain_of(address):
    return address.rpartition("@")[2].strip().lower()


def from_employer(sender, applied_to):
    """True for the address applied to, or anyone at the same company domain (or a part of it, such as hr.company.com)."""
    sender, applied_to = sender.strip().lower(), applied_to.strip().lower()
    if not sender or "@" not in applied_to:
        return False
    if sender == applied_to:
        return True
    ours, theirs = domain_of(applied_to), domain_of(sender)
    if ours in SHARED or theirs in SHARED:
        return False
    if theirs == ours or theirs.endswith("." + ours):
        return True
    return ours.endswith("." + theirs) and not _suffix(theirs)


def _suffix(domain):
    """Endings such as co.uk or org.mw, which many organisations share."""
    parts = domain.split(".")
    return len(parts) == 2 and len(parts[1]) == 2 and parts[0] in {"co", "com", "org", "net", "ac", "gov", "edu", "or", "go", "ne"}


def _folders(box):
    """The inbox, plus spam, where replies from new senders often land."""
    names = [("INBOX", False)]
    status, rows = box.list()
    for row in rows if status == "OK" else []:
        text = row.decode("utf-8", "replace") if isinstance(row, bytes) else ""
        found = re.match(r'\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$', text)
        if found and "\\junk" in found["flags"].lower():
            names.append((found["name"], True))
    return names


def _body(msg):
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, ValueError):
        return ""
    text = html_to_text(text) if part.get_content_type() == "text/html" else tidy(text)
    # Leave out the quoted copy of the application below the reply.
    return re.split(r"\n(?:On .{5,200}wrote:|-{3,} ?Original Message|From: .+\n(?:Sent|Date): )", text, maxsplit=1)[0].strip()[:4000]


def find_replies(prefs, addresses, since):
    """Reads messages from these employers since a date. Opens folders read-only, so nothing is marked as read."""
    searches = {a.lower() if domain_of(a) in SHARED else domain_of(a) for a in addresses}
    found = []
    box = _imap(prefs)
    try:
        for folder, spam in _folders(box):
            if box.select(folder, readonly=True)[0] != "OK":
                continue
            for term in searches:
                if not re.fullmatch(r"[\w.@+-]+", term):
                    continue
                status, data = box.uid("SEARCH", None, "SINCE", (since - timedelta(days=1)).strftime("%d-%b-%Y"), "FROM", f'"{term}"')
                ids = data[0].split()[-MAX_MESSAGES:] if status == "OK" and data and data[0] else []
                for uid in ids:
                    status, rows = box.uid("FETCH", uid, "(BODY.PEEK[]<0.300000>)")
                    raw = next((r[1] for r in rows if isinstance(r, tuple)), None) if status == "OK" else None
                    if raw:
                        found.append(_read(raw, spam))
    except (imaplib.IMAP4.error, OSError) as exc:
        raise MailError("The mailbox stopped answering. It will be checked again later.") from exc
    finally:
        try:
            box.logout()
        except (imaplib.IMAP4.error, OSError):
            pass
    return list({m["key"]: m for m in found}.values())


def _read(raw, spam):
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    people = getaddresses([str(msg.get("From", ""))])
    name, address = people[0] if people else ("", "")
    try:
        at = parsedate_to_datetime(str(msg["Date"]))
        at = at if at.tzinfo else at.replace(tzinfo=tz.utc)
    except (TypeError, ValueError):
        at = timezone.now()
    subject = str(msg.get("Subject", "")) or "(no subject)"
    return {"key": (str(msg.get("Message-ID", "")).strip() or f"{address}|{at.isoformat()}|{subject}")[:300], "sender": address.lower()[:200],
            "sender_name": name[:200], "subject": subject[:300], "body": _body(msg), "at": at, "spam": spam}
