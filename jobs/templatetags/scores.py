import re
from urllib.parse import urlsplit

from django import template
from django.utils.html import escape
from django.utils.safestring import mark_safe

register = template.Library()


@register.inclusion_tag("jobs/_meter.html")
def meter(label, value, note=""):
    return {"label": label, "value": value, "note": note}


@register.filter
def host(url):
    return (urlsplit(url or "").hostname or "").removeprefix("www.")


@register.filter
def get(mapping, key):
    return mapping.get(key, "") if isinstance(mapping, dict) else ""


@register.filter
def advert(text):
    """Advert text as paragraphs, lists and headings. Everything in it is escaped first."""
    out, items, lines = [], [], []

    def close():
        if items:
            out.append("<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>")
        if lines:
            out.append("<p>" + "<br>".join(lines) + "</p>")
        items.clear()
        lines.clear()

    rows = [r.strip() for r in (text or "").splitlines()]
    following = [next((r for r in rows[i + 1:i + 4] if r), "") for i in range(len(rows))]
    for raw, after in zip(rows, following):
        line = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escape(raw))
        if re.match(r"[-•*·]( |$)", line):
            if lines:
                close()
            if line[1:].strip():
                items.append(line[1:].strip())
        elif re.match(r"#{1,6} ", line):
            close()
            out.append(f"<h3>{line.lstrip('# ')}</h3>")
        elif raw and len(raw) <= 70 and raw[-1] not in ".,;!" and ": " not in raw and (re.match(r"([-•*·]|\d+\.) ", after) or len(after) > 110):
            close()  # A short line above a list or a long paragraph is a heading.
            out.append(f"<h3>{line}</h3>")
        elif line:
            if items:
                close()
            lines.append(line)
        elif lines:
            close()
    close()
    return mark_safe("".join(out))
