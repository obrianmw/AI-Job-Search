"""Reads job feeds. Every parser returns plain dicts with the Vacancy field names."""
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin, urlsplit

import feedparser
from bs4 import BeautifulSoup

from .documents import decode, html_to_text
from .net import FetchError, safe_get

STARTERS = [
    ("Careers Malawi", "https://careersmw.com/feed/"),
    ("Job Search Malawi", "https://jobsearchmalawi.com/feed/"),
    ("Ntchito Malawi", "https://ntchito.com/feed/"),
    ("Himalayas (remote)", "https://himalayas.app/jobs/api/search"),
    ("Remotive (remote)", "https://remotive.com/api/remote-jobs"),
    ("Remote OK", "https://remoteok.com/api"),
    ("Jobicy (remote)", "https://jobicy.com/api/jobs"),
    ("We Work Remotely, design", "https://weworkremotely.com/categories/remote-design-jobs.rss"),
    ("Freelancer.com projects", "https://www.freelancer.com/api/projects/0.1/projects/active/"),
]
PERIODS = {"annual": "year", "annually": "year", "yearly": "year", "year": "year", "monthly": "month", "month": "month",
           "weekly": "week", "week": "week", "daily": "day", "day": "day", "hourly": "hour", "hour": "hour"}
# Remotive asks for its feed to be read at most four times a day.
REST_HOURS = {"remotive.com": 6}
FREELANCE = ("contract", "freelance", "contractor", "project")


# Lines job sites add around the employer's own words.
SITE_LINES = re.compile(r"\s*(Originally posted on Himalayas|To apply: https?://(www\.)?weworkremotely\.com/\S*"
                        r"|This is a beta feature to avoid spam applicants\. Companies can search these words[^\n]*)\s*$")
# Where the advert sits on a page, most exact first.
ADVERT_PARTS = [".cmw-cjm-single", "[itemprop=description]", ".job_description", ".job-description", "article", "main", "[role=main]"]
SITE_PARTS = "nav, aside, footer, form, dialog, [role=navigation], [role=banner], [role=contentinfo], [role=search], [role=dialog], [class*=cookie]"


def without_site_lines(text):
    return SITE_LINES.sub("", text or "")


def advert_text(soup):
    """Only the advert from a web page, without the site's menus, sidebars and footer."""
    everything = html_to_text(str(soup))
    for tag in soup.select(SITE_PARTS):
        tag.decompose()
    for tag in soup.find_all("header"):
        if not tag.find_parent(["article", "main"]):
            tag.decompose()
    for part in ADVERT_PARTS:
        found = soup.select(part)
        text = html_to_text(str(found[0])) if len(found) == 1 else ""  # Several means a list of jobs, so look wider.
        if len(text) >= 200:
            return text
    rest = html_to_text(str(soup))
    return rest if len(rest) >= 200 else everything


def when(value):
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)) or str(value).isdigit():
            return datetime.fromtimestamp(int(value), timezone.utc)
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (ValueError, OSError, OverflowError):
        return None


def number(value):
    try:
        n = float(value)
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def kind_of(value):
    text = " ".join(value) if isinstance(value, list) else str(value or "")
    return "task" if any(w in text.lower().replace("_", " ") for w in FREELANCE) else "job"


def as_text(value):
    return ", ".join(map(str, value)) if isinstance(value, list) else str(value or "")


def pay(lo, hi, currency, period):
    lo, hi = number(lo), number(hi)
    if not (lo or hi) or not currency:
        return {}
    return {"pay_min": lo, "pay_max": hi, "pay_currency": str(currency)[:3].upper(), "pay_period": PERIODS.get(str(period).lower(), "year")}


def _himalayas(data):
    for j in data["jobs"]:
        limits, text = j.get("locationRestrictions") or [], without_site_lines(html_to_text(j.get("description")))
        if len(limits) > 4:  # The full list won't fit in the location, so keep it where the Matcher reads it.
            text += f"\n\nOpen to people in: {', '.join(limits)}"
        yield dict(title=j["title"], company=j["companyName"], url=j.get("applicationLink") or j["guid"], remote=True,
                   location=as_text(j.get("locationRestrictions")) or "Worldwide", kind=kind_of(j.get("employmentType")),
                   description=text, posted=when(j.get("pubDate")),
                   **pay(j.get("minSalary"), j.get("maxSalary"), j.get("currency"), j.get("salaryPeriod")))


def _remotive(data):
    for j in data["jobs"]:
        text = html_to_text(j.get("description"))
        if j.get("salary"):
            text = f"Salary: {j['salary']}\n\n{text}"
        yield dict(title=j["title"], company=j["company_name"], url=j["url"], remote=True, kind=kind_of(j.get("job_type")),
                   location=j.get("candidate_required_location") or "Worldwide", description=text, posted=when(j.get("publication_date")))


def repaired(text):
    """Remote OK sends some letters garbled, such as Â for a space."""
    def fix(m):
        try:
            return m[0].encode("latin-1").decode("utf-8")
        except UnicodeError:
            return m[0]
    return re.sub("[\xc2-\xf4][\x80-\xbf]+", fix, text or "")


def _remoteok(data):
    for j in data:
        if j.get("position"):
            yield dict(title=j["position"], company=j.get("company") or "", url=j["url"], remote=True,
                       location=j.get("location") or "Worldwide", kind=kind_of(j.get("tags")),
                       description=without_site_lines(html_to_text(repaired(j.get("description")))), posted=when(j.get("epoch")),
                       **pay(j.get("salary_min"), j.get("salary_max"), "USD", "year"))


def _jobicy(data):
    for j in data["jobs"]:
        yield dict(title=j["jobTitle"], company=j["companyName"], url=j["url"], remote=True, kind=kind_of(j.get("jobType")),
                   location=as_text(j.get("jobGeo")), description=html_to_text(j.get("jobDescription") or j.get("jobExcerpt")),
                   posted=when(j.get("pubDate")),
                   **pay(j.get("salaryMin"), j.get("salaryMax"), j.get("salaryCurrency"), j.get("salaryPeriod")))


def _arbeitnow(data):
    for j in data["data"]:
        yield dict(title=j["title"], company=j["company_name"], url=j["url"], remote=bool(j.get("remote")),
                   location=j.get("location") or "", kind=kind_of(j.get("job_types")),
                   description=html_to_text(j.get("description")), posted=when(j.get("created_at")))


def _freelancer(data):
    for j in data["result"]["projects"]:
        budget = j.get("budget") or {}
        money = pay(budget.get("minimum"), budget.get("maximum"), (j.get("currency") or {}).get("code"), "hour")
        if money and j.get("type") != "hourly":
            money["pay_period"] = "fixed"
        bids = (j.get("bid_stats") or {}).get("bid_count")
        text = html_to_text(j.get("description") or j.get("preview_description"))
        if bids is not None:
            text += f"\n\nBids so far: {bids}"
        yield dict(title=j["title"], company="Client on Freelancer.com", url="https://www.freelancer.com/projects/" + j["seo_url"],
                   remote=not j.get("local"), location="Remote", kind="task", description=text, posted=when(j.get("submitdate")), **money)


# host -> (parser, search address with {q}, or None when one read returns everything)
APIS = {
    "himalayas.app": (_himalayas, "https://himalayas.app/jobs/api/search?q={q}"),
    "remotive.com": (_remotive, None),
    "remoteok.com": (_remoteok, None),
    "jobicy.com": (_jobicy, None),
    "www.arbeitnow.com": (_arbeitnow, None),
    "www.freelancer.com": (_freelancer, "https://www.freelancer.com/api/projects/0.1/projects/active/?query={q}&limit=30&full_description=true"),
}


def resting(source, now):
    """Whether a site that limits how often it's read was read too recently."""
    hours = REST_HOURS.get((urlsplit(source.url).hostname or "").removeprefix("www."))
    return bool(hours and source.ok and source.last_checked and now - source.last_checked < timedelta(hours=hours))


def _api_for(url):
    parts = urlsplit(url)
    return APIS.get(parts.hostname or "") if "/api" in parts.path else None


def _feed(body):
    parsed = feedparser.parse(body)
    out = []
    for e in parsed.entries:
        content = e.content[0].value if e.get("content") else e.get("summary", "")
        title, company = e.get("title", "").strip(), ""
        if "weworkremotely.com" in e.get("link", "") and ": " in title:
            company, title = title.split(": ", 1)
        stamp = e.get("published_parsed") or e.get("updated_parsed")
        out.append(dict(title=title, company=company, url=e.get("link", ""), location=e.get("region", ""),
                        remote=True if company else None, kind=kind_of(e.get("type", "")), description=without_site_lines(html_to_text(content)),
                        posted=datetime(*stamp[:6], tzinfo=timezone.utc) if stamp else None))
    return [v for v in out if v["title"]]


def _careers_malawi():
    """Each post is a table of that day's jobs. The advert text itself is read later, only for good matches."""
    out = []
    for page in (1, 2):
        _, body, _ = safe_get(f"https://careersmw.com/feed/?paged={page}")
        for post in _feed(body):
            _, html, _ = safe_get(post["url"])
            for row in BeautifulSoup(decode(html), "html.parser").select("table tr"):
                cells, link = [c.get_text(" ", strip=True) for c in row.find_all("td")], row.find("a", href=True)
                if len(cells) >= 3 and link:
                    out.append(dict(title=cells[0], company=cells[1], location=cells[2], url=urljoin(post["url"], link["href"]),
                                    remote=None, kind=kind_of(cells[0]), description="", posted=post["posted"]))
    if not out:
        raise FetchError("Careers Malawi's daily job lists couldn't be read. Its layout may have changed.")
    return out


def _json_ld(soup, base):
    """Many job sites describe vacancies for search engines; use that when present."""
    out = []

    def walk(node):
        if isinstance(node, list):
            for n in node:
                walk(n)
        elif isinstance(node, dict):
            if node.get("@type") == "JobPosting" and node.get("title"):
                org = node.get("hiringOrganization")
                place = node.get("jobLocation")
                place = place[0] if isinstance(place, list) and place else place
                address = place.get("address") if isinstance(place, dict) else ""
                if isinstance(address, dict):
                    address = ", ".join(str(address[k]) for k in ("addressLocality", "addressRegion", "addressCountry")
                                        if isinstance(address.get(k), str))
                salary = node.get("baseSalary") if isinstance(node.get("baseSalary"), dict) else {}
                value = salary.get("value") if isinstance(salary.get("value"), dict) else {}
                deadline = when(node.get("validThrough"))
                out.append(dict(title=str(node["title"]), company=org.get("name", "") if isinstance(org, dict) else str(org or ""),
                                url=urljoin(base, str(node.get("url") or base)), location=address if isinstance(address, str) else "",
                                remote=True if node.get("jobLocationType") == "TELECOMMUTE" else None,
                                kind=kind_of(node.get("employmentType")), description=html_to_text(str(node.get("description", ""))),
                                posted=when(node.get("datePosted")), deadline=deadline.date() if deadline else None,
                                **pay(value.get("minValue") or value.get("value"), value.get("maxValue"), salary.get("currency"),
                                      value.get("unitText", "year"))))
            else:
                for n in node.values():
                    walk(n)

    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            walk(json.loads(tag.string or ""))
        except ValueError:
            pass
    return out


def page_text(soup, base):
    """Page text that keeps link addresses, for the Scout to read."""
    for a in soup.find_all("a", href=True):
        if len(a.get_text(strip=True)) > 8:
            a.append(f" [{urljoin(base, a['href'])[:300]}] ")
    return html_to_text(str(soup))


def fetch_source(url, queries, read_page, country=""):
    """Returns vacancy dicts. `read_page(text, url)` is the Scout, used only for ordinary web pages."""
    if urlsplit(url).hostname in ("careersmw.com", "www.careersmw.com") and "/job/" not in url:
        return _careers_malawi()
    api = _api_for(url)
    if api:
        parser, search = api
        addresses = [search.format(q=quote(q)) for q in queries[:6]] if search else [url]
        found = []
        for address in addresses:
            if parser is _himalayas and country:
                address += f"&country={quote(country)}"
            _, body, _ = safe_get(address, api=True)
            try:
                found += list(parser(json.loads(body)))
            except (ValueError, KeyError, TypeError) as exc:
                raise FetchError("The feed's format has changed, so it couldn't be read.") from exc
        return found
    ctype, body, final = safe_get(url)
    start = body[:600].lower()
    if "xml" in ctype or b"<rss" in start or b"<feed" in start:
        return _feed(body)
    soup = BeautifulSoup(decode(body), "html.parser")
    found = _json_ld(soup, final)
    if found:
        return found
    link = soup.find("link", type=["application/rss+xml", "application/atom+xml"], href=True)
    if link and "comment" not in link["href"]:
        try:
            _, feed_body, _ = safe_get(urljoin(final, link["href"]))
            found = _feed(feed_body)
        except FetchError:
            found = []
        if found:
            return found
    return read_page(page_text(soup, final), final)


def fetch_advert_page(url):
    """One advert behind a link: (vacancies already structured, the advert's text)."""
    ctype, body, final = safe_get(url)
    if "html" not in ctype and "text" not in ctype:
        raise FetchError("That link is a file, not a page. Download it and add the file instead.")
    soup = BeautifulSoup(decode(body), "html.parser")
    return _json_ld(soup, final), advert_text(soup)
