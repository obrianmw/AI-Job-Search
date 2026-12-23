"""Web access for job links: public addresses only, robots.txt respected, size limited."""
import ipaddress
import socket
import threading
import time
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests

AGENT = "JobAgents/1.0 (personal job search)"
MAX_BYTES = 6 * 1024 * 1024
BLOCKED = {
    "linkedin.com": "LinkedIn", "indeed.com": "Indeed", "glassdoor.com": "Glassdoor", "upwork.com": "Upwork",
    "fiverr.com": "Fiverr", "facebook.com": "Facebook",
}
_robots = {}
_lock = threading.Lock()


class FetchError(Exception):
    pass


class Refused(FetchError):
    """The site doesn't want automated readers."""


def blocked_site(url):
    host = (urlsplit(url).hostname or "").lower()
    for domain, name in BLOCKED.items():
        if host == domain or host.endswith("." + domain):
            return name
    return ""


def blocked_message(name):
    return (f"{name} doesn't allow automated reading. Open the advert yourself, then add it as pasted text, "
            f"a screenshot, a PDF or a saved alert email.")


def check_public(url):
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError("Links must start with http:// or https://.")
    try:
        found = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
    except (OSError, ValueError) as exc:
        raise FetchError(f"{parts.hostname} couldn't be found. Check the link and your internet connection.") from exc
    for item in found:
        if not ipaddress.ip_address(item[4][0].split("%")[0]).is_global:
            raise FetchError("That link points to a private network address, so it wasn't opened.")


def _request(url):
    """One GET that checks every redirect before following it."""
    for _ in range(6):
        name = blocked_site(url)
        if name:
            raise Refused(blocked_message(name))
        check_public(url)
        try:
            with requests.get(url, headers={"User-Agent": AGENT}, timeout=(10, 25), stream=True, allow_redirects=False) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers["location"])
                    continue
                body, end = b"", time.monotonic() + 45
                for chunk in r.iter_content(65536):
                    body += chunk
                    if len(body) > MAX_BYTES or time.monotonic() > end:
                        raise FetchError("The page is too large or too slow to read.")
                return r.status_code, r.headers.get("content-type", ""), body, url
        except requests.RequestException as exc:
            raise FetchError(f"{urlsplit(url).hostname} didn't respond.") from exc
    raise FetchError("The link redirects too many times.")


def allowed_by_robots(url):
    parts = urlsplit(url)
    root = f"{parts.scheme}://{parts.netloc}"
    with _lock:
        known = _robots.get(root)
    if not known or time.monotonic() - known[1] > 86400:
        parser = RobotFileParser()
        try:
            status, _, body, _ = _request(root + "/robots.txt")
            parser.parse(body.decode("utf-8", "replace").splitlines() if status == 200 else [])
        except FetchError:
            parser.parse([])
        known = (parser, time.monotonic())
        with _lock:
            _robots[root] = known
    return known[0].can_fetch(AGENT, url)


def safe_get(url, api=False):
    """Returns (content_type, bytes, final_url). `api` marks published feeds, which robots.txt isn't about."""
    if blocked_site(url):
        raise Refused(blocked_message(blocked_site(url)))
    check_public(url)
    if not api and not allowed_by_robots(url):
        raise Refused("This site asks automated readers not to open that page. Add the advert by hand instead.")
    status, ctype, body, final = _request(url)
    if status in (401, 403, 429):
        raise Refused(f"The site refused automated reading (code {status}). Add its adverts by hand instead.")
    if status >= 400:
        raise FetchError(f"The site answered with an error (code {status}). Check the link.")
    return ctype, body, final
