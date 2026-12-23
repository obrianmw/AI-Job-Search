"""What happens for each kind of queued work."""
import re
import threading
from datetime import date, datetime, timedelta

from django.utils import timezone

from jobs.models import AICall, Advert, Application, Preferences, Profile, ProfileDocument, Reply, SkillSet, Source, Task, Vacancy
from jobs.services import mailbox, money, showing
from jobs.services.documents import DocumentError, read_document
from jobs.services.matching import best_skill_set, fingerprint, open_to, overall_score
from jobs.services.net import FetchError
from jobs.services.profile_page import fetch_profile
from jobs.services.sources import fetch_advert_page, fetch_source, resting

from . import roles
from .llm import AIError, AIUnavailable, can_search

FIELDS = {f.name: getattr(f, "max_length", None) for f in Vacancy._meta.fields}
YES_NO = {"yes": True, "no": False}


def enqueue(kind, ref=None, label="", agent=""):
    waiting = Task.objects.filter(kind=kind, ref=ref, status__in=["queued", "running"]).first()
    return waiting or Task.objects.create(kind=kind, ref=ref, label=label[:300], agent=agent)


def parse_date(value):
    try:
        return date.fromisoformat(value or "")
    except ValueError:
        return None


def clean_from_ai(row):
    """Turns the Scout's answer into Vacancy fields."""
    v = dict(row, remote=YES_NO.get(row.get("remote")), deadline=parse_date(row.get("deadline")))
    if not v.get("pay_currency") or not (v.get("pay_min") or v.get("pay_max")):
        v.update(pay_min=None, pay_max=None, pay_currency="", pay_period="")
    if not str(v.get("url", "")).startswith("http"):
        v["url"] = ""
    return v


def save_vacancy(data, source=None, advert=None, quick=0, skill_set=None, status="new"):
    """Returns (vacancy, created). A vacancy already known is returned unchanged."""
    data = {k: (str(v)[:FIELDS[k]] if FIELDS.get(k) and isinstance(v, str) else v) for k, v in data.items() if k in FIELDS and v is not None}
    data["apply_email"] = mailbox.first_address(data.get("apply_email"))
    data["title"] = " ".join(data["title"].split())
    if not str(data.get("url", "")).startswith(("http://", "https://")):
        data["url"] = ""
    key = fingerprint(data["title"], data.get("company"), data.get("url", ""), data.get("description"))
    return Vacancy.objects.get_or_create(fingerprint=key, defaults=dict(
        data, source=source, advert=advert, quick_match=quick, skill_set=skill_set, status=status))


# Search -------------------------------------------------------------------
def search_queries(skill_sets):
    """One phrase from each skill set in turn, so no skill set crowds out another."""
    lists = [list(dict.fromkeys([s.name.lower(), *s.keyword_list])) for s in skill_sets]
    out = []
    for i in range(max(map(len, lists), default=0)):
        out += [l[i] for l in lists if i < len(l)]
    return list(dict.fromkeys(out))


def pays_enough(v, skill_set, profile, table):
    """Only stated pay can rule a vacancy out. Unknown pay and project fees always pass."""
    if not skill_set.min_monthly_pay:
        return True
    top = money.to_monthly(v.get("pay_max") or v.get("pay_min"), v.get("pay_currency"), v.get("pay_period"), profile.currency, table)
    return top is None or top >= skill_set.min_monthly_pay


def search_one(source, skill_sets, profile, prefs):
    country = profile.location.split(",")[-1].strip()
    places = [country.lower(), *SkillSet.split(prefs.work_from)] if country else []
    found = fetch_source(source.url, search_queries(skill_sets),
                         lambda text, url: [clean_from_ai(r) for r in roles.read_adverts(text, url=url, listing=True)], country)
    oldest = timezone.now() - timedelta(days=prefs.max_age_days)
    new, back, table = 0, 0, money.rates()
    for v in found:
        if (v.get("posted") and v["posted"] < oldest) or (v.get("deadline") and v["deadline"] < timezone.localdate()):
            continue
        if not open_to(v, places):
            continue
        quick, skill_set = best_skill_set(v, [x for x in skill_sets if pays_enough(v, x, profile, table)], profile.background.get("skills", []))
        if skill_set and quick >= prefs.min_quick_match:
            known, created = save_vacancy(v, source=source, quick=quick, skill_set=skill_set)
            new += created
            if created:
                try:
                    fill_description(known)
                except FetchError:
                    pass  # Scoring tries again, and the page links to the original.
            if not created and Vacancy.objects.leftover().filter(pk=known.pk).exists():
                # Found again by a link that is in use, so it belongs on the dashboard.
                back += Vacancy.objects.filter(pk=known.pk).update(source=source, quick_match=quick, skill_set=skill_set)
    return len(found), new, back


def run_search(task):
    prefs, profile = Preferences.load(), Profile.load()
    skill_sets = list(SkillSet.objects.filter(active=True))
    if not skill_sets:
        raise AIError("Add a skill set in Settings first, so the Scout knows what to look for.")
    sources = Source.objects.filter(enabled=True)
    if task.ref:
        sources = Source.objects.filter(pk=task.ref)
    total, returned, problems = 0, 0, 0
    if not task.ref:
        sources = [s for s in sources if not resting(s, timezone.now())]
    for source in sources:
        try:
            read, new, back = search_one(source, skill_sets, profile, prefs)
            source.ok, source.message = True, f"Read {read}, kept {new} new" + (f", brought back {back} earlier" if back else "")
            total += new
            returned += back
        except (FetchError, AIError) as exc:
            source.ok, source.message = False, str(exc)[:400]
            problems += 1
        source.last_checked = timezone.now()
        source.save()
    if problems and problems == len(sources):
        raise AIError("None of your job links could be read. Check your internet connection. Settings shows what went wrong with each one.")
    if not task.ref:
        Preferences.objects.filter(pk=1).update(last_search=timezone.now())
    queue_scores()
    return f"{total} new vacanc{'y' if total == 1 else 'ies'}" + (f", {returned} earlier brought back" if returned else "") + (f"; {problems} source{'s' * (problems != 1)} had a problem (see Settings)" if problems else "")


def refresh_uploads(retry=True):
    """Matches uploaded adverts to the current skill sets, and reads again any that failed. Returns how many are being read."""
    skill_sets, skills = list(SkillSet.objects.filter(active=True)), Profile.load().background.get("skills", [])
    for v in Vacancy.objects.exclude(advert=None).filter(status__in=["new", "saved"]):
        row = {n: getattr(v, n) for n in ("title", "description", "location", "kind", "remote")}
        v.quick_match, v.skill_set = best_skill_set(row, skill_sets, skills)
        v.save(update_fields=["quick_match", "skill_set"])
    unread = Advert.objects.exclude(status="read") if retry else []
    for advert in unread:
        Advert.objects.filter(pk=advert.pk).update(status="reading", message="")
        enqueue("advert", advert.pk, f"Read {advert.name}", "Scout")
    return len(unread)


def queue_scores():
    """Sends the best unscored vacancies to the Matcher, within the daily limit."""
    profile = Profile.load()
    if not profile.ready:
        return 0
    used = AICall.objects.filter(agent="Matcher", ok=True, at__date=timezone.localdate()).count()
    waiting = Task.objects.filter(kind="score", status__in=["queued", "running"]).count()
    prefs = Preferences.load()
    room = max(0, prefs.daily_ai_scores - used - waiting)
    best = Vacancy.objects.current().filter(overall=None, status__in=["new", "saved"]).order_by("-quick_match", "-found")[:room]
    best = list(best) + needs_requirements(prefs, profile)[:room - len(best)]
    for v in best:
        enqueue("score", v.pk, f"Score {v.title}", "Matcher")
    return len(best)


def needs_requirements(prefs, profile):
    """New finds scored before minimum requirements were recorded. Judged again only when that setting is on and nothing else rules them out."""
    if not prefs.show_requirements:
        return []
    scored = Vacancy.objects.current().filter(status="new", advert=None).exclude(overall=None).order_by("-overall")
    return [v for v in scored if "requirements" not in v.match_detail and not showing.reasons(v, prefs, profile.currency)]


# Documents and adverts ----------------------------------------------------
def merge_profile(profile, found):
    """Adds what a document says without overwriting anything already there."""
    for name in ("full_name", "headline", "email", "phone", "location", "linkedin_url", "portfolio_url", "summary"):
        if not getattr(profile, name) and found.get(name):
            limit = Profile._meta.get_field(name).max_length
            setattr(profile, name, found[name][:limit] if limit else found[name])
    b = profile.background
    have = {s.lower() for s in b.setdefault("skills", [])}
    for s in found["skills"]:
        if s.strip() and s.strip().lower() not in have:
            have.add(s.strip().lower())
            b["skills"].append(s.strip())
    keys = {"experience": ("title", "employer"), "education": ("qualification", "institution"), "certifications": ("name",),
            "projects": ("name",), "languages": ("name",)}
    for section, names in keys.items():
        rows = b.setdefault(section, [])
        ident = lambda r: tuple(" ".join(str(r.get(n, "")).lower().split()) for n in names)
        known = {ident(r): r for r in rows}
        for row in found[section]:
            if not row.get(names[0], "").strip():
                continue
            old = known.get(ident(row))
            if old is None:
                rows.append(row)
                known[ident(row)] = row
            else:
                old.update({k: v for k, v in row.items() if v and not old.get(k)})
    profile.save()


def run_document(task):
    doc = ProfileDocument.objects.get(pk=task.ref)
    note = ""
    if doc.url:
        content, pages = fetch_profile(doc.url)
        found = roles.read_profile(content.text, content.images, doc.url)
        if not any(v for k, v in found.items() if k not in ("linkedin_url", "portfolio_url")):
            raise AIError("Nothing about you was found on that page. Link to your About or CV page, or save the page as a PDF and add it here.")
        found["portfolio_url"] = found.get("portfolio_url") or doc.url
        mine, theirs = Profile.load().full_name, found.get("full_name", "")
        if mine and theirs and not set(mine.lower().split()) & set(theirs.lower().split()):
            note = f" The page is about {theirs}, so make sure it's yours."
        if pages > 1:
            note = f" {pages} pages were read." + note
    else:
        content = read_document(doc.file.path)
        found = roles.read_profile(content.text, content.images)
    merge_profile(Profile.load(), found)
    doc.status, doc.message = "read", "Added to your profile. Check the details below." + note
    doc.save()
    return doc.message


def basic_vacancy(text, advert):
    """Used when the AI can't be reached, so a readable advert is never lost."""
    lines = [l.strip(" -*#") for l in text.splitlines() if l.strip(" -*#")]
    return dict(title=(lines[0] if lines else advert.name)[:200], description=text, url=advert.url)


def run_advert(task):
    advert = Advert.objects.get(pk=task.ref)
    text, images, structured, note = advert.text, [], [], ""
    if advert.file:
        content = read_document(advert.file.path)
        text, images = content.text, content.images
    elif advert.url and not text:
        structured, text = fetch_advert_page(advert.url)
    if structured:
        rows = structured
    else:
        try:
            rows = [clean_from_ai(r) for r in roles.read_adverts(text, images, advert.url)]
        except AIUnavailable as exc:
            if images or len(text) < 60:
                raise
            rows, note = [basic_vacancy(text, advert)], f" Saved as plain text because the AI wasn't available. {exc}"
    rows = [r for r in rows if r.get("title", "").strip()]
    if not rows:
        raise AIError("No vacancy was found in this. Try pasting the advert's text instead.")
    profile = Profile.load()
    skill_sets = list(SkillSet.objects.filter(active=True))
    known = 0
    for r in rows:
        if len(rows) == 1 and advert.url:
            r["url"] = r.get("url") or advert.url
        quick, skill_set = best_skill_set(r, skill_sets, profile.background.get("skills", []))
        v, created = save_vacancy(r, advert=advert, quick=quick, skill_set=skill_set, status="saved")
        if not created:
            known += 1
            v.advert = advert
            v.status = "saved" if v.status in ("new", "dismissed") else v.status
            v.save()
        if profile.ready and v.overall is None:
            enqueue("score", v.pk, f"Score {v.title}", "Matcher")
    advert.status = "read"
    count = len(rows)
    advert.message = f"Found {count} vacanc{'y' if count == 1 else 'ies'}." + (f" {known} already on your dashboard." if known else "") + note
    advert.save()
    return advert.message


# Scoring and writing ------------------------------------------------------
def split_listing_line(text):
    """Careers Malawi puts the employer and dates above each advert. Returns (the advert, date posted, closing date)."""
    m = re.match(r"[^\n]{0,250}\n?Posted (\w+ \d{1,2}, \d{4})(?: Listing expires (\w+ \d{1,2}, \d{4}))?\s*", text)
    try:
        days = [datetime.strptime(d, "%B %d, %Y") if d else None for d in m.groups()] if m else None
    except ValueError:
        days = None
    if not days:
        return text, None, None
    return text[m.end():], timezone.make_aware(days[0]), days[1] and days[1].date()


def fill_description(v):
    """Some lists give only a title, so read the advert itself."""
    if len(v.description) < 60 and v.url:
        structured, text = fetch_advert_page(v.url)
        row = structured[0] if structured else {"description": text}
        v.description, posted, closes = split_listing_line(row["description"] or text)
        v.posted = posted or v.posted
        v.deadline = v.deadline or row.get("deadline") or closes
        v.save(update_fields=["description", "posted", "deadline"])


def score(v, profile):
    try:
        fill_description(v)
    except FetchError:
        pass  # The title, employer and location can still be judged.
    if v.pay_estimated:  # An earlier guess of ours. Judge the advert afresh, or the guess would come back as stated pay.
        v.pay_min = v.pay_max = None
        v.pay_currency, v.pay_period, v.pay_estimated = "", "", False
    m = roles.match(v, profile)
    if (m["pay_min"] or m["pay_max"]) and m["pay_currency"] and m["pay_period"] and not v.pay_text:
        v.pay_min, v.pay_max, v.pay_period, v.pay_estimated = m["pay_min"], m["pay_max"], m["pay_period"], False
        v.pay_currency = m["pay_currency"][:3].upper()
    v.deadline = v.deadline or parse_date(m["deadline"])
    v.apply_email = v.apply_email or mailbox.first_address(m["apply_email"])
    v.remote = YES_NO.get(m["remote"]) if v.remote is None else v.remote
    v.relevance, v.chance = m["relevance"], m["chance"]
    v.match_detail = {k: m[k] for k in ("verdict", "blocker", "reasons", "gaps", "requirements")}
    i = roles.impact(v, profile)
    if not v.pay_text and i["estimate_currency"] and i["estimate_period"] and (i["estimate_min"] or i["estimate_max"]):
        v.pay_min, v.pay_max, v.pay_period, v.pay_estimated = i["estimate_min"], i["estimate_max"], i["estimate_period"], True
        v.pay_currency = i["estimate_currency"][:3].upper()
    v.living = i["living"]
    v.impact_detail = {k: i[k] for k in ("summary", "positives", "costs", "assumptions", "estimate_basis")}
    refresh_financial(v, profile)
    # Only the scoring fields, so a status or note changed meanwhile isn't undone.
    v.save(update_fields=["pay_min", "pay_max", "pay_period", "pay_estimated", "pay_currency", "deadline", "apply_email", "remote",
                          "relevance", "chance", "match_detail", "living", "impact_detail", "financial", "overall"])


def refresh_financial(v, profile):
    result = money.financial_impact(v, profile, money.rates())
    v.financial = result["score"]
    v.impact_detail["money"] = result
    v.overall = overall_score({k: getattr(v, k) for k in ("relevance", "chance", "financial", "living")})


def need_profile():
    profile = Profile.load()
    if not profile.ready:
        raise AIError("Complete your profile first: name, skills, and work experience or education.")
    return profile


def run_score(task):
    v = Vacancy.objects.get(pk=task.ref)
    score(v, need_profile())
    return f"Overall {v.overall}"


_checking = threading.Lock()  # Quick apply and Prepare application can ask about the same employer at once.


def check_employer(v):
    """Looks for warning signs once per vacancy, and keeps the result only if the advert hasn't been corrected meanwhile."""
    with _checking:
        v.refresh_from_db(fields=["employer_brief"])
        if not v.employer_brief or v.employer_brief.get("searched") is False and can_search():
            brief = roles.research(v)
            if Vacancy.objects.filter(pk=v.pk, company=v.company, description=v.description).update(employer_brief=brief):
                v.employer_brief = brief


def run_employer(task):
    v = Vacancy.objects.get(pk=task.ref)
    check_employer(v)
    n = len(v.employer_brief.get("cautions", []))
    return f"{n} warning sign{'s' * (n != 1)}" if n else "No warning signs in the advert. The employer wasn't looked up online" if v.employer_brief.get("searched") is False else "No warning signs found" if v.employer_brief.get("found") else "The employer couldn't be identified"


def run_prepare(task):
    profile, v = need_profile(), Vacancy.objects.get(pk=task.ref)
    if v.relevance is None:
        score(v, profile)
    if v.company and not v.employer_brief and "freelancer.com" not in v.company.lower():
        try:
            check_employer(v)
        except AIUnavailable:
            raise
        except AIError:
            pass  # The application can still be written from the advert alone.
    draft = roles.write(v, profile)
    concerns = roles.check(draft, v, profile)
    if concerns:
        draft = roles.write(v, profile, concerns)
        concerns = roles.check(draft, v, profile)
    Application.objects.update_or_create(vacancy=v, defaults=dict(draft, concerns=concerns, checked=True))
    Vacancy.objects.filter(pk=v.pk, status__in=["new", "saved", "dismissed"]).update(status="preparing")
    return "Ready to review" + (f", with {len(concerns)} claim(s) to check" if concerns else "")


def run_check(task):
    v = Vacancy.objects.get(pk=task.ref)
    app = v.application
    concerns = roles.check({"cv": app.cv, "cover_letter": app.cover_letter, "email_body": app.email_body}, v, need_profile())
    Application.objects.filter(pk=app.pk, updated=app.updated).update(concerns=concerns, checked=True)
    return f"{len(concerns)} claim(s) to check" if concerns else "Every claim is supported by your profile"


# Email --------------------------------------------------------------------
def alert_matches(prefs):
    """Strong and well paid, with no known barrier, good enough for the dashboard, and not already announced."""
    rows = Vacancy.objects.filter(alerted_at=None, status__in=["new", "saved"], overall__gte=prefs.alert_overall,
                                  financial__gte=prefs.alert_financial).order_by("-overall")
    today, hidden = timezone.localdate(), showing.left_out(prefs, Profile.load().currency)
    return [v for v in rows if v.pk not in hidden and not v.match_detail.get("blocker") and not (v.deadline and v.deadline < today)]


def alert_text(matches):
    parts = []
    for v in matches:
        money_lines = (v.impact_detail.get("money") or {}).get("lines", [])
        lines = [f"{v.title}" + (f", {v.company}" if v.company else ""), f"Overall {v.overall}. Relevance {v.relevance}, chance {v.chance}, money {v.financial}, living {v.living}.",
                 f"Pay: {v.pay_text}" + (" (estimated, not stated in the advert)" if v.pay_estimated else ""), *money_lines[1:2]]
        if v.location:
            lines.append(f"Place: {v.location[:120]}")
        if v.deadline:
            lines.append(f"Closes: {v.deadline:%d %B %Y}")
        lines += ["", v.match_detail.get("verdict", ""), ""]
        if v.url:
            lines.append(f"Advert: {v.url}")
        lines.append(f"Review on your laptop: http://127.0.0.1:8765/vacancy/{v.pk}")
        parts.append("\n".join(lines))
    return ("\n\n" + "-" * 40 + "\n\n").join(parts) + "\n\nScores are estimates. You can change when you're alerted in Settings."


def run_alert(task):
    prefs = Preferences.load()
    matches = alert_matches(prefs)
    if not matches or not prefs.mail_address:
        return "Nothing new to send"
    first = matches[0]
    subject = f"Strong match: {first.title}" + (f", {first.company}" if first.company else "") if len(matches) == 1 else f"{len(matches)} strong, well-paid matches"
    mailbox.send_to_self(prefs, subject, alert_text(matches))
    Vacancy.objects.filter(pk__in=[v.pk for v in matches]).update(alerted_at=timezone.now())
    return f"Emailed you about {len(matches)} match{'es' * (len(matches) != 1)}"


def tracked():
    """Applications waiting for an answer that have an address to watch."""
    return Vacancy.objects.filter(status__in=["applied", "interview"], applied_at__isnull=False).exclude(apply_email="")


def owner_of(message, waiting):
    """Which application a message answers: the one named in the subject, otherwise the latest one sent before it."""
    mine = [v for v in waiting if mailbox.from_employer(message["sender"], v.apply_email) and message["at"] >= v.applied_at - timedelta(hours=1)]
    named = [v for v in mine if v.title.lower() in message["subject"].lower()]
    return max(named or mine, key=lambda v: v.applied_at, default=None)


def run_replies(task):
    prefs, waiting = Preferences.load(), list(tracked())
    if not prefs.mail_address:
        raise mailbox.MailError("Connect your mailbox in Settings first.")
    new = 0
    if waiting:
        for m in mailbox.find_replies(prefs, {v.apply_email for v in waiting}, min(v.applied_at for v in waiting)):
            v = owner_of(m, waiting)
            if v:
                new += Reply.objects.get_or_create(key=m["key"], defaults=dict({k: x for k, x in m.items() if k != "key"}, vacancy=v))[1]
    Preferences.objects.filter(pk=1).update(replies_checked=timezone.now())
    return f"{new} new repl{'y' if new == 1 else 'ies'} from {len(waiting)} application{'s' * (len(waiting) != 1)}"


HANDLERS = {"alert": run_alert, "replies": run_replies, "search": run_search, "document": run_document, "advert": run_advert, "score": run_score, "prepare": run_prepare, "employer": run_employer, "check": run_check}
HOLDERS = {"document": ProfileDocument, "advert": Advert}
KNOWN_ERRORS = (AIError, FetchError, DocumentError, mailbox.MailError)


def run(task):
    """Returns (ok, message) and never raises for expected problems."""
    try:
        return True, HANDLERS[task.kind](task)
    except KNOWN_ERRORS as exc:
        message = str(exc)
    except (Vacancy.DoesNotExist, Advert.DoesNotExist, ProfileDocument.DoesNotExist, Application.DoesNotExist):
        message = "This was deleted before the work finished."
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Task %s failed", task.pk)
        message = "Something went wrong inside the system. The details are in the window where it's running."
    if task.kind in HOLDERS:
        HOLDERS[task.kind].objects.filter(pk=task.ref).update(status="failed", message=message)
    return False, message
