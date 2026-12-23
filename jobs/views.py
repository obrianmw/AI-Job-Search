import json
import logging
import math
import re
from collections import Counter
from pathlib import Path
from urllib.parse import quote, urlsplit

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, F, Max, Q
from django.db.models.functions import Coalesce
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .agents import llm, services
from .agents.pipeline import enqueue, parse_date, queue_scores, refresh_financial, refresh_uploads
from .models import AICall, Advert, Application, Preferences, Profile, ProfileDocument, Reply, SentEmail, ServerIncident, SkillSet, Source, SupportingFile, Task, Vacancy
from .services import apply as applying, export, mailbox, places, showing
from .services.control import Refused, server
from .services.documents import ACCEPT, DocumentError, check_upload
from .services.net import FetchError, blocked_message, blocked_site, check_public
from .services.worker import next_refresh

STATUSES = dict(Vacancy.STATUS)
SECTIONS = [
    ("experience", "Work experience", "role", [("title", "Job title"), ("employer", "Employer"), ("location", "Location"), ("start", "From"), ("end", "To"), ("details", "What you did and achieved, one per line")]),
    ("education", "Education", "qualification", [("qualification", "Qualification"), ("institution", "Institution"), ("start", "From"), ("end", "To"), ("details", "Details")]),
    ("certifications", "Certifications and training", "certificate", [("name", "Name"), ("issuer", "Issued by"), ("date", "Date")]),
    ("projects", "Projects and portfolio pieces", "project", [("name", "Name"), ("description", "Description"), ("link", "Link")]),
    ("languages", "Languages", "language", [("name", "Language"), ("level", "Level")]),
]


def back(request, name, *args):
    target = request.POST.get("next", "")
    if target and url_has_allowed_host_and_scheme(target, {request.get_host()}):
        return redirect(target)
    return redirect(name, *args)


def amount(text):
    """A positive number typed by a person, such as "1,200,000". None when empty or not a number."""
    try:
        n = float(re.sub(r"[,\s]", "", text or ""))
        return n if math.isfinite(n) and n >= 0 else None
    except ValueError:
        return None


# Dashboard ----------------------------------------------------------------
REVIEW = ("new", "saved", "preparing")
PAGE = 20


def place_groups(country, home):
    return "home" if country == home else {places.WORLDWIDE: "worldwide", places.UNKNOWN: "unknown"}.get(country, "elsewhere")


def dashboard(request):
    g, home = request.GET, places.home_country(Profile.load())
    status = g.get("status") if g.get("status") in STATUSES or g.get("status") == "all" else "review"
    old = "old" in g
    prefs, currency = Preferences.load(), Profile.load().currency
    hidden = {} if old else showing.left_out(prefs, currency)
    below = "below" in g and not old  # The ones left out, with the reason on each card.
    if below:
        status = "new"
    everything = Vacancy.objects.leftover() if old else Vacancy.objects.current()
    counts = dict(everything.order_by().values_list("status").annotate(n=Count("pk")))
    if hidden:
        counts["new"] -= len(hidden)
    rows = everything.select_related("source", "skill_set", "advert").annotate(rank=Coalesce(F("overall"), F("quick_match") / 2))
    if status != "all":
        rows = rows.filter(status__in=REVIEW if status == "review" else [status])
    if g.get("kind") in ("job", "task"):
        rows = rows.filter(kind=g["kind"])
    if g.get("set", "").isdigit():
        rows = rows.filter(skill_set_id=int(g["set"]))
    if g.get("q"):
        rows = rows.filter(Q(title__icontains=g["q"]) | Q(company__icontains=g["q"]) | Q(location__icontains=g["q"]))
    order = {"chance": [F("chance").desc(nulls_last=True)], "money": [F("financial").desc(nulls_last=True)], "newest": ["-found"],
             "deadline": [F("deadline").asc(nulls_last=True)]}.get(g.get("sort"), ["-rank"])
    rows = [v for v in rows.order_by(*order, "-pk") if (v.pk in hidden) == below]
    for v in rows:
        v.short = hidden.get(v.pk)
        v.origin = "uploaded" if v.advert_id else "online"
        v.mode = {True: "remote", False: "onsite", None: "unstated"}[v.remote]
        v.country = places.country_of(v, home)
        v.where = place_groups(v.country, home)

    picked = {"from": g.get("from", ""), "mode": g.get("mode", ""), "where": g.get("where", ""), "country": g.get("country", "")}
    values = {"from": lambda v: v.origin, "mode": lambda v: v.mode, "where": lambda v: v.where, "country": lambda v: v.country}

    if picked["country"]:
        picked["where"] = "home" if picked["country"] == home else "elsewhere"

    def matching(*skip):
        return [v for v in rows if all(not want or k in skip or values[k](v) == want for k, want in picked.items())]

    def segment(name, first, options, *skip):
        """Each choice with how many results it would show, given the other choices."""
        found = Counter(values[name](v) for v in matching(name, *skip))
        return [("", first, sum(found.values()))] + [(k, label, found[k]) for k, label in options if found[k] or k == picked[name] or k != "unstated" and k != "unknown"]

    shown = sorted(matching(), key=lambda v: v.origin != "uploaded")  # Yours first, then each group in the chosen order.
    sheet = Paginator(shown, PAGE).get_page(g.get("page"))
    abroad = Counter(v.country for v in matching("where", "country") if v.where == "elsewhere")
    sections = [(title, [v for v in sheet if v.origin == key], sum(v.origin == key for v in shown))
                for key, title in (("uploaded", "Uploaded by you"), ("online", "Found online"))]
    return render(request, "jobs/dashboard.html", {
        "sections": [s for s in sections if s[1]], "sheet": sheet, "sheets": list(sheet.paginator.get_elided_page_range(sheet.number, on_each_side=1, on_ends=1)), "status": status, "g": g, "picked": picked, "old": old, "below": below, "hidden": len(hidden),
        "origins": segment("from", "All", [("online", "Online"), ("uploaded", "Uploaded")]),
        "modes": segment("mode", "Any", [("onsite", "Onsite"), ("remote", "Remote"), ("unstated", "Not stated")]),
        "wheres": segment("where", "Anywhere", [("home", f"In {home}"), ("elsewhere", "Elsewhere"), ("worldwide", "Worldwide"), ("unknown", "Not stated")], "country"),
        "abroad": sorted(abroad.items(), key=lambda x: (-x[1], x[0])),
        "tabs": [("review", "To review", sum(counts.get(k, 0) for k in REVIEW))] + [(k, label, counts.get(k, 0)) for k, label in Vacancy.STATUS] + [("all", "All", sum(counts.values()))],
        "skill_sets": SkillSet.objects.all(), "prefs": prefs, "today": timezone.localdate(), "leftovers": Vacancy.objects.leftover().count(),
        "ai_ready": llm.ready(), "links_on": Source.objects.filter(enabled=True).count(),
        "next_refresh": next_refresh(prefs, timezone.now()), "refreshing": Task.objects.filter(kind="search", ref=None, status__in=["queued", "running"]).exists(),
        "unscored": Vacancy.objects.current().filter(overall=None, status__in=["new", "saved"]).count(),
    })


@require_POST
def search_now(request):
    """Refresh: searches the job links in use now, and brings uploaded adverts up to date."""
    llm.reset()
    links, uploads = Source.objects.filter(enabled=True).count(), Advert.objects.count()
    can_search = links and SkillSet.objects.filter(active=True).exists()
    if not can_search and not uploads:
        messages.error(request, "Add a skill set first, so the Scout knows what to look for." if links else "Add a job link or upload an advert first, so there is something to check.")
        return redirect("settings")
    reading = refresh_uploads()
    done = []
    if can_search:
        enqueue("search", label="Refresh from job links", agent="Scout")
        done.append(f"Checking {links} job link{'s' * (links != 1)}.")
    else:
        queue_scores()
        done.append("No job links were searched: add a skill set in Settings first." if links else "No job links are turned on, so only your uploads were refreshed.")
    if uploads:
        done.append(f"Reading {reading} upload{'s' * (reading != 1)} again." if reading else "Your uploads are matched to your current skill sets.")
    messages.success(request, " ".join(done))
    return back(request, "dashboard")


@require_POST
def score_waiting(request):
    if not Profile.load().ready:
        messages.error(request, "Complete your profile first, so there is something to score against.")
        return redirect("profile")
    llm.reset()
    n = queue_scores()
    if n:
        messages.success(request, f"Scoring {n} vacanc{'y' if n == 1 else 'ies'}, best keyword matches first.")
    else:
        messages.info(request, "Nothing to score now. Either everything is scored, or today's scoring limit is used up.")
    return redirect("dashboard")


# Vacancy ------------------------------------------------------------------
def vacancy(request, pk):
    v = get_object_or_404(Vacancy.objects.select_related("source", "advert", "skill_set"), pk=pk)
    app = Application.objects.filter(vacancy=v).first()
    replies = list(v.replies.order_by("-at"))
    Reply.objects.filter(vacancy=v, seen=False).update(seen=True)
    tasks = Task.objects.filter(ref=pk, kind__in=["score", "prepare", "check"])
    prefs = Preferences.load()
    return render(request, "jobs/vacancy.html", {
        "v": v, "app": app, "replies": replies, "need": showing.requirements(v), "short": showing.reasons(v, prefs, Profile.load().currency) if v.status == "new" and not v.advert_id else [],
        "mail_on": prefs.mail_address, "shared_mail": mailbox.domain_of(v.apply_email) in mailbox.SHARED, "statuses": Vacancy.STATUS, "periods": Vacancy.PERIODS, "emails": v.emails.exclude(status__in=["draft", "failed"]).order_by("-pk"), "today": timezone.localdate(),
        "active": tasks.filter(status__in=["queued", "running"]).first(),
        "failed": tasks.order_by("-pk").first() if tasks.exists() and tasks.order_by("-pk").first().status == "failed" else None,
        "cv_experience": [(i, e, "\n".join(e.get("bullets", []))) for i, e in enumerate(app.cv.get("experience", []))] if app else [],
    })


@require_POST
def set_status(request, pk):
    if request.POST.get("status") not in STATUSES:
        raise Http404
    v = get_object_or_404(Vacancy, pk=pk)
    v.status = request.POST["status"]
    if v.status == "applied" and not v.applied_at:
        v.applied_at = timezone.now()
    v.save(update_fields=["status", "applied_at"])
    if v.status == "applied" and not v.apply_email:
        messages.info(request, "To watch for a reply, add the employer's email under Correct the details.")
    messages.success(request, f"Moved “{v.title}” to {STATUSES[v.status]}.")
    return back(request, "vacancy", pk)


def applied(request):
    """Every job applied for, latest first, with what was sent and what came back."""
    own = Preferences.load().mail_address
    rows = Vacancy.objects.applied().select_related("source").prefetch_related("emails", "replies")
    counts = dict(rows.order_by().values_list("status").annotate(n=Count("pk")))
    status = request.GET.get("status") if counts.get(request.GET.get("status")) else ""
    rows = list(rows.filter(status=status) if status else rows)
    for v in rows:
        sent = sorted((m for m in v.emails.all() if m.status in ("sent", "unsure")), key=lambda m: m.sent_at)
        v.times, v.last_sent = len(sent), sent[-1] if sent else None
        v.last_at = max((at for at in (v.applied_at, sent[-1].sent_at if sent else None) if at), default=None)
        v.only_self = bool(sent) and all(only_to(own, m.to.split(",")) for m in sent)
        v.answers = len(v.replies.all())
        v.new_answers = sum(not r.seen for r in v.replies.all())
    rows.sort(key=lambda v: (v.last_at is not None, v.last_at.timestamp() if v.last_at else 0, v.pk), reverse=True)
    sheet = Paginator(rows, PAGE).get_page(request.GET.get("page"))
    return render(request, "jobs/applied.html", {
        "sheet": sheet, "sheets": list(sheet.paginator.get_elided_page_range(sheet.number, on_each_side=1, on_ends=1)), "status": status, "today": timezone.localdate(),
        "tabs": [("", "All", sum(counts.values()))] + [(k, label, counts[k]) for k, label in Vacancy.STATUS if counts.get(k)]})


@require_POST
def start_work(request, pk, kind):
    v = get_object_or_404(Vacancy, pk=pk)
    names = {"score": ("Score", "Matcher"), "prepare": ("Prepare application for", "Writer"), "check": ("Check application for", "Checker")}
    if kind not in names:
        raise Http404
    if not Profile.load().ready:
        messages.error(request, "Complete your profile first: name, skills, and work experience or education.")
        return redirect("profile")
    llm.reset()
    enqueue(kind, pk, f"{names[kind][0]} {v.title}", names[kind][1])
    return redirect("vacancy", pk)


@require_POST
def save_details(request, pk):
    v, p = get_object_or_404(Vacancy, pk=pk), request.POST
    before = (v.company, v.apply_email, v.description.split())
    if "notes" in p:
        v.notes = p["notes"]
        v.save(update_fields=["notes"])
        messages.success(request, "Notes saved.")
        return redirect("vacancy", pk)
    if not p.get("title", "").strip():
        messages.error(request, "The vacancy needs a title.")
        return redirect("vacancy", pk)
    for name in ("title", "company", "location", "apply_email", "contact_name"):
        setattr(v, name, p.get(name, "").strip()[:Vacancy._meta.get_field(name).max_length])
    v.apply_email = mailbox.first_address(v.apply_email)
    v.description = p.get("description", "")
    if (v.company, v.apply_email, v.description.split()) != before:
        v.employer_brief = {}  # It was about the old details. Quick apply checks again.
    v.kind = "task" if p.get("kind") == "task" else "job"
    v.remote = {"yes": True, "no": False}.get(p.get("remote"))
    v.deadline = parse_date(p.get("deadline"))
    lo, hi = amount(p.get("pay_min")), amount(p.get("pay_max"))
    currency, period = p.get("pay_currency", "").strip().upper()[:3], p.get("pay_period", "")
    if (lo, hi, currency, period) != (v.pay_min, v.pay_max, v.pay_currency, v.pay_period):
        v.pay_min, v.pay_max, v.pay_currency, v.pay_estimated = lo, hi, currency, False
        v.pay_period = period if period in dict(Vacancy.PERIODS) else ""
    if v.relevance is not None:
        refresh_financial(v, Profile.load())
    v.save()
    messages.success(request, "Details saved. Score it again if the requirements changed.")
    return redirect("vacancy", pk)


@require_POST
def save_application(request, pk):
    app, p = get_object_or_404(Application, vacancy_id=pk), request.POST
    cv = app.cv
    cv["headline"], cv["summary"] = p.get("headline", ""), p.get("summary", "")
    cv["skills"] = [s.strip() for s in p.get("skills", "").replace("\n", ",").split(",") if s.strip()]
    for i, e in enumerate(cv.get("experience", [])):
        if f"bullets-{i}" in p:
            e["bullets"] = [l.strip() for l in p[f"bullets-{i}"].splitlines() if l.strip()]
    app.cover_letter = p.get("cover_letter", "").replace("\r\n", "\n")
    app.email_subject, app.email_body = p.get("email_subject", "")[:300], p.get("email_body", "").replace("\r\n", "\n")
    app.checked = False
    app.save()
    messages.success(request, "Your changes are saved and used in the downloads.")
    return redirect("vacancy", pk)


def download(request, pk, what, fmt):
    app = get_object_or_404(Application.objects.select_related("vacancy"), vacancy_id=pk)
    makers = {("cv", "docx"): export.cv_docx, ("cv", "pdf"): export.cv_pdf, ("letter", "docx"): export.letter_docx, ("letter", "pdf"): export.letter_pdf}
    if (what, fmt) not in makers:
        raise Http404
    p = Profile.load()
    data = makers[what, fmt](app.cv if what == "cv" else app.cover_letter, p)
    kind = "application/pdf" if fmt == "pdf" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    name = re.sub(r"[^\w -]+", "", f"{p.full_name} {'CV' if what == 'cv' else 'Cover letter'} {app.vacancy.company or app.vacancy.title}")
    name = re.sub(r"\s+", " ", name).strip()[:110]
    response = HttpResponse(data, content_type=kind)
    response["Content-Disposition"] = f"attachment; filename=\"{name.encode('ascii', 'ignore').decode()}.{fmt}\"; filename*=UTF-8''{quote(name)}.{fmt}"
    return response


# Quick apply --------------------------------------------------------------
UNSURE = ("warning", "checking", "unchecked", "unsearched")  # Sending then takes a deliberate tick.


def employer_check_context(v, send=False):
    last = Task.objects.filter(kind="employer", ref=v.pk).order_by("-pk").first()
    b = v.employer_brief
    if last and last.status in ("queued", "running"):
        state = "checking"
    elif b:
        state = "warning" if b.get("cautions") else "unsearched" if b.get("searched") is False else "clear" if b.get("found") else "unknown"
    else:
        state = "unchecked"
    why = llm.unavailable_message() or (last.message if last and last.status == "failed" else "")
    return {"v": v, "state": state, "why": why, "send": send, "can_search": llm.can_search(), "ai_name": llm.service_name(), "prefs": Preferences.load()}


def start_employer_check(v):
    enqueue("employer", v.pk, f"Check the employer for {v.title}", "Recruiter research")


def employer_check(request, pk):
    """The result shown in Quick apply. The page fetches it again until the check is done, so typed text is never lost."""
    v = get_object_or_404(Vacancy, pk=pk)
    if request.method == "POST":
        llm.reset()
        start_employer_check(v)
        if "X-In-Place" not in request.headers:
            return back(request, "apply", pk)
    return render(request, "jobs/_employer_check.html", employer_check_context(v, "send" in request.GET))


def keep_files(request):
    """Stores uploaded IDs and certificates with their type and issuer. Returns (their keys, whether any was refused)."""
    d, keys, refused = request.POST, [], False
    kind = d.get("kind") if d.get("kind") in SupportingFile.KINDS else ""
    for f in request.FILES.getlist("uploads"):
        try:
            check_upload(f.name, f.size)
        except DocumentError as exc:
            messages.error(request, str(exc))
            refused = True
            continue
        item = SupportingFile.objects.create(name=f.name[:300], file=f, kind=kind, issuer=" ".join(d.get("issuer", "").split())[:200])
        keys.append(f"s{item.pk}")
    return keys, refused


def issuers():
    """Suggestions for who issued a document: the usual Malawian bodies and the institutions on the profile."""
    b = Profile.load().background
    own = [e.get("institution", "") for e in b.get("education", [])] + [c.get("issuer", "") for c in b.get("certifications", [])]
    return list(dict.fromkeys(x for x in [*own, "National Registration Bureau (NRB)", "Department of Immigration and Citizenship Services",
                                          "Malawi National Examinations Board (MANEB)", "Malawi Police Service"] if x))


def open_file(path):
    # Only types a browser shows safely open in it. Anything else is saved.
    if not path.is_file():
        raise Http404
    safe = path.suffix.lower() in {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp"}
    return FileResponse(path.open("rb"), as_attachment=not safe, filename=path.name)


def apply(request, pk):
    v, p = get_object_or_404(Vacancy, pk=pk), Profile.load()
    if not p.ready:
        messages.error(request, "Complete your profile first: name, skills, and work experience or education.")
        return redirect("profile")
    app = Application.objects.filter(vacancy=v).first()
    letter = bool(app and app.cover_letter.strip())
    d = request.POST
    if request.method == "POST":
        form = {"to": d.get("to", "").strip(), "subject": " ".join(d.get("subject", "").split())[:300], "body": d.get("body", "").replace("\r\n", "\n").strip()}
        choice = {"cv": "cv" in d, "letter": "letter" in d and letter, "files": d.getlist("files"),
                  "pack": d.get("pack") if d.get("pack") in ("separate", "one") else "separate", "format": d.get("format") if d.get("format") in ("pdf", "docx") else "pdf"}
        added, problems = keep_files(request)
        choice["files"] += added
        gone = d.get("remove", "")
        if re.fullmatch(r"s\d+", gone):
            for item in SupportingFile.objects.filter(pk=int(gone[1:])):
                item.file.delete(save=False)
                item.delete()
            choice["files"] = [k for k in choice["files"] if k != gone]
        if "review" in d and not problems:
            try:
                to = applying.recipients(form["to"])
                if not form["subject"] or not form["body"]:
                    raise applying.ApplyError("The email needs a subject and a message.")
                files, notes = applying.build(v, app, p, choice)
                mail = applying.save_draft(v, to, form["subject"], form["body"], choice, files, notes)
                if not v.apply_email:
                    v.apply_email = to[0][:200]
                    v.save(update_fields=["apply_email"])
                return redirect("review_email", mail.pk)
            except applying.ApplyError as exc:
                messages.error(request, str(exc))
    else:
        # A failed check waits for the button, so reopening the page doesn't keep using the AI plan.
        if not v.employer_brief and not llm.unavailable_message() and not Task.objects.filter(kind="employer", ref=pk).exclude(status="done").exists():
            start_employer_check(v)
        draft = v.emails.filter(status__in=["draft", "failed"]).order_by("-pk").first()
        last = draft or SentEmail.objects.order_by("-pk").first()
        # What the advert asks for is ticked already, unless the employer looks suspicious.
        wanted = [] if v.employer_brief.get("cautions") else list(applying.matching(v, applying.supporting())[0])
        choice = {"cv": True, "letter": letter, "files": wanted, "pack": "separate", "format": "pdf"}
        if last:  # The same packaging as last time.
            choice |= {k: last.choice[k] for k in ("pack", "format")}
        if draft and (app is None or app.updated < draft.created):
            form, choice = {"to": draft.to, "subject": draft.subject, "body": draft.body}, choice | draft.choice
            newer = {f"s{n}" for n in SupportingFile.objects.filter(added__gt=draft.created).values_list("pk", flat=True)}
            choice["files"] = choice["files"] + [k for k in wanted if k in newer and k not in choice["files"]]
        else:
            made = applying.template(v, p)
            own = Preferences.load().mail_address  # An application tried out on yourself leaves your own address here.
            to = next(iter(applying.advert_addresses(v)), "") if only_to(own, [v.apply_email]) else v.apply_email
            form = {"to": to, "subject": app and app.email_subject or made["subject"], "body": app and app.email_body or made["body"]}
    used, docs = form["to"].lower(), applying.supporting()
    asked, missing = applying.matching(v, docs)
    if p.portfolio_url:  # The link in the email answers this one.
        missing = [m for m in missing if not m.startswith("Portfolio")]
    for item in docs:
        item["asked"] = item["key"] in asked
    sent = v.emails.filter(status="sent").order_by("-pk").first()
    return render(request, "jobs/apply.html", {
        "sent_to_self": bool(sent) and all(only_to(Preferences.load().mail_address, m.to.split(",")) for m in v.emails.filter(status__in=["sent", "unsure"])),
        "again": bool(sent) or v.status in Vacancy.APPLIED,
        "v": v, "app": app, "letter": letter, "choice": choice, "posted": request.method == "POST", "today": timezone.localdate(), "accept": ACCEPT,
        "supporting": sorted(docs, key=lambda x: not x["asked"]), "missing": missing, "asks": [a[0] for a in applying.asked_for(v)], "groups": SupportingFile.GROUPS, "issuers": issuers(),
        **employer_check_context(v), "packs": applying.PACKS, "formats": applying.FORMATS, **form,
        "others": [a for a in applying.advert_addresses(v) if a not in used], "sent": sent,
        "active": Task.objects.filter(ref=pk, kind="prepare", status__in=["queued", "running"]).exists()})


def only_to(own, addresses):
    return bool(own) and all(a.strip().lower() == own.lower() for a in addresses)


def review_email(request, pk):
    """Shows the exact email. Posting is the Send button, the only way anything reaches an employer."""
    mail = get_object_or_404(SentEmail.objects.select_related("vacancy"), pk=pk)
    v, p, prefs = mail.vacancy, Profile.load(), Preferences.load()
    if mail.status not in ("draft", "failed"):
        messages.info(request, "This email was already dealt with, so nothing more was sent.")
        return redirect("vacancy", v.pk)
    if request.method == "POST":
        if not prefs.mail_address:
            messages.error(request, "Connect your mailbox in Settings first.")
            return redirect("review_email", pk)
        state = employer_check_context(v)["state"]
        if state in UNSURE and request.POST.get("sure") != state:
            messages.error(request, "Nothing was sent. Read the employer check below, then tick the box if you still want to send this.")
            return redirect("review_email", pk)
        # Claimed in one step, so pressing Send twice can't send two emails.
        if not SentEmail.objects.filter(pk=pk, status__in=["draft", "failed"]).update(status="sending"):
            return redirect("vacancy", v.pk)
        to, state, note = mail.to.split(", "), "sent", ""
        try:
            files = [(f["name"], (applying.folder(mail) / f["name"]).read_bytes()) for f in mail.files]
            refused = mailbox.send_application(prefs, p.full_name, to, mail.subject, mail.body, files)
            note = f"These addresses were refused: {', '.join(refused)}." if refused else ""
        except mailbox.Unsure as exc:
            state, note = "unsure", str(exc)
        except mailbox.MailError as exc:
            state, note = "failed", str(exc)
        except OSError:
            state, note = "failed", "An attachment is missing from this laptop. Go back and review it again."
        except Exception:
            SentEmail.objects.filter(pk=pk).update(status="failed", message="Something went wrong before it was sent.")
            raise
        now = timezone.now()
        SentEmail.objects.filter(pk=pk).update(status=state, message=note, sent_at=None if state == "failed" else now)
        logging.getLogger("mailbox").info("Application email %s: %s", {"sent": "sent", "failed": "NOT sent"}.get(state, "may not have been sent"), v.title)
        if state == "failed":
            return redirect("review_email", pk)
        if state == "unsure":
            messages.error(request, note)
            return redirect("vacancy", v.pk)
        if only_to(prefs.mail_address, to):  # Trying it out on yourself isn't applying.
            SentEmail.objects.filter(pk=pk).update(status="test")
            messages.success(request, "Sent to your own address as a test. The employer hasn't received anything, so this job wasn't moved to Applied.")
            return redirect("vacancy", v.pk)
        v.apply_email = next((a for a in to if a not in refused), to[0])[:200]
        v.applied_at = v.applied_at or now
        if v.status in ("new", "saved", "preparing", "dismissed", "rejected"):  # Applying again reopens one that wasn't successful.
            v.status = "applied"
        v.save(update_fields=["apply_email", "applied_at", "status"])
        messages.success(request, f"Application sent to {mail.to}." + (f" {note}" if note else ""))
        return redirect("vacancy", v.pk)
    warnings = list(mail.notes)
    if not mail.files:
        warnings.append("Nothing is attached to this email.")
    if re.search(r"cover(ing)? letter", mail.body, re.I) and not mail.choice.get("letter"):
        warnings.append("Your message mentions a cover letter, but none is attached.")
    if re.search(r"\bCV\b|r[eé]sum[eé]", mail.body) and not mail.choice.get("cv") and not mail.choice.get("files"):
        warnings.append("Your message mentions a CV, but none is attached.")
    asked, missing = applying.matching(v, applying.supporting())
    left = [label for label in dict.fromkeys(asked.values()) if not any(asked.get(k) == label for k in mail.choice.get("files", []))]
    absent = [m for m in missing + left if not (p.portfolio_url and m.startswith("Portfolio"))]
    if absent:
        warnings.append(f"The advert asks for these, and they aren't attached: {', '.join(absent)}.")
    personal = [a for a in mail.to.split(", ") if mailbox.domain_of(a) in mailbox.SHARED]
    if personal:
        warnings.append(f"{', '.join(personal)} is a free email account, not an organisation's own address. Some small businesses use one, but so do scammers. Check who it belongs to before sending your ID.")
    if v.deadline and v.deadline < timezone.localdate():
        warnings.append(f"This vacancy closed on {v.deadline:%d %B %Y}.")
    return render(request, "jobs/review.html", {
        "v": v, "p": p, "mail": mail, "prefs": prefs, "warnings": warnings, **employer_check_context(v, send=True),
        "mailto": f"mailto:{quote(mail.to.replace(' ', ''), safe='@,')}?subject={quote(mail.subject)}&body={quote(mail.body)}"})


def email_file(request, pk, n):
    mail = get_object_or_404(SentEmail, pk=pk)
    if n >= len(mail.files):
        raise Http404
    return open_file(applying.folder(mail) / mail.files[n]["name"])


# Adding adverts by hand ---------------------------------------------------
def add_advert(request):
    if request.method == "POST":
        added = 0
        for f in request.FILES.getlist("files"):
            try:
                check_upload(f.name, f.size)
            except DocumentError as exc:
                messages.error(request, str(exc))
                continue
            advert = Advert.objects.create(name=f.name[:300], file=f)
            enqueue("advert", advert.pk, f"Read {f.name}", "Scout")
            added += 1
        text, url = request.POST.get("text", "").strip(), request.POST.get("url", "").strip()
        if url and "://" not in url:
            url = "https://" + url
        if url and not text and blocked_site(url):
            messages.error(request, blocked_message(blocked_site(url)))
        elif text or url:
            name = text.splitlines()[0][:120] if text else url[:300]
            advert = Advert.objects.create(name=name, text=text, url=url[:1000])
            enqueue("advert", advert.pk, f"Read {name}", "Scout")
            added += 1
        if added:
            messages.success(request, f"Reading {added} advert{'s' * (added != 1)}. They appear on your dashboard under Uploaded by you.")
        elif not (text or url or request.FILES):
            messages.error(request, "Choose a file, paste the advert's text, or enter its link.")
        return redirect("add_advert")
    return render(request, "jobs/add.html", {"accept": ACCEPT, "adverts": Advert.objects.prefetch_related("vacancies").order_by("-pk")[:30]})


@require_POST
def retry_advert(request, pk):
    advert = get_object_or_404(Advert, pk=pk)
    llm.reset()
    Advert.objects.filter(pk=pk).update(status="reading", message="")
    enqueue("advert", pk, f"Read {advert.name}", "Scout")
    return redirect("add_advert")


# Profile ------------------------------------------------------------------
def profile(request):
    p = Profile.load()
    if request.method == "POST":
        d = request.POST
        for name in ("full_name", "headline", "email", "phone", "location", "linkedin_url", "portfolio_url"):
            setattr(p, name, d.get(name, "").strip()[:Profile._meta.get_field(name).max_length])
        p.summary, p.living_notes = d.get("summary", "").strip(), d.get("living_notes", "").strip()
        p.currency = (re.sub(r"[^A-Z]", "", d.get("currency", "").upper()) or "MWK")[:3]
        p.current_income, p.monthly_costs = amount(d.get("current_income")), amount(d.get("monthly_costs"))
        p.can_relocate = "can_relocate" in d
        background = {"skills": list(dict.fromkeys(s.strip() for s in d.get("skills", "").replace(",", "\n").splitlines() if s.strip()))}
        for key, _, _, fields in SECTIONS:
            columns = [d.getlist(f"{key}-{name}") for name, _ in fields]
            rows = [dict(zip([n for n, _ in fields], (x.strip() for x in values))) for values in zip(*columns)]
            background[key] = [r for r in rows if any(r.values())]
        p.background = background
        p.save()
        for v in Vacancy.objects.exclude(relevance=None):
            refresh_financial(v, p)
            v.save(update_fields=["financial", "impact_detail", "overall"])
        messages.success(request, "Profile saved. The money comparison is updated on every scored vacancy.")
        return redirect("profile")
    sections = [{"key": k, "title": t, "one": one, "fields": f, "rows": [[(n, l, r.get(n, "")) for n, l in f] for r in p.background.get(k, [])]}
                for k, t, one, f in SECTIONS]
    return render(request, "jobs/profile.html", {"p": p, "sections": sections, "accept": ACCEPT,
                                                "skills": "\n".join(p.background.get("skills", [])), "documents": ProfileDocument.objects.order_by("-pk"),
                                                "papers": SupportingFile.objects.order_by("pk"), "groups": SupportingFile.GROUPS, "issuers": issuers()})


@require_POST
def add_papers(request):
    if request.POST.get("kind") not in SupportingFile.KINDS or not request.FILES:
        messages.error(request, "Choose the type of document and at least one file.")
    else:
        keys, _ = keep_files(request)
        if keys:
            messages.success(request, "Saved. Quick apply attaches it when an advert asks for it.")
    return redirect(reverse("profile") + "#papers")


def paper(request, pk):
    item = get_object_or_404(SupportingFile, pk=pk)
    if request.method != "POST":
        return open_file(Path(item.file.path))
    item.file.delete(save=False)
    item.delete()
    messages.success(request, "Deleted. Applications already sent keep their copy.")
    return redirect(reverse("profile") + "#papers")


def add_profile_link(request, url):
    """Queues the user's page for reading. Returns whether it was queued."""
    if "://" not in url:
        url = "https://" + url
    p, name = Profile.load(), blocked_site(url)
    if name == "LinkedIn":
        if not p.linkedin_url and len(url) <= 300:
            p.linkedin_url = url
            p.save(update_fields=["linkedin_url"])
        messages.error(request, "LinkedIn doesn't allow automated reading, so nothing was fetched. Your LinkedIn link is on your profile. "
                                "To fill in the details, open your LinkedIn profile, choose Save to PDF, and add that file here.")
        return False
    if name:
        messages.error(request, f"{name} doesn't allow automated reading. Open your profile there, save the page as a PDF, and add that file here.")
        return False
    if len(url) > 1000:
        messages.error(request, "That link is too long.")
        return False
    try:
        check_public(url)
    except FetchError as exc:
        messages.error(request, str(exc))
        return False
    doc = ProfileDocument.objects.filter(url=url).first() or ProfileDocument(url=url, name=url[:300])
    doc.status, doc.message = "reading", ""
    doc.save()
    enqueue("document", doc.pk, f"Read {url}", "Profile")
    return True


@require_POST
def profile_documents(request):
    link = request.POST.get("link", "").strip()
    linked = bool(link) and add_profile_link(request, link)
    added = 0
    for f in request.FILES.getlist("files"):
        try:
            check_upload(f.name, f.size)
        except DocumentError as exc:
            messages.error(request, str(exc))
            continue
        doc = ProfileDocument.objects.create(name=f.name[:300], file=f)
        enqueue("document", doc.pk, f"Read {f.name}", "Profile")
        added += 1
    if added or linked:
        messages.success(request, "Reading your details. They appear below when it finishes.")
    elif not request.FILES and not link:
        messages.error(request, "Enter a link or choose at least one file.")
    return redirect("profile")


@require_POST
def profile_document(request, pk, action):
    doc = get_object_or_404(ProfileDocument, pk=pk)
    if action == "delete":
        doc.file.delete(save=False)
        doc.delete()
        messages.success(request, "Removed. Details already added to your profile stay there.")
    elif action == "retry":
        llm.reset()
        ProfileDocument.objects.filter(pk=pk).update(status="reading", message="")
        enqueue("document", pk, f"Read {doc.name}", "Profile")
    return redirect("profile")


# Settings -----------------------------------------------------------------
def settings_page(request):
    prefs = Preferences.load()
    pending = dict(prefs.ai_pending, name=services.label(prefs.ai_pending["service"], prefs.ai_pending["url"])) if prefs.ai_pending else None
    if pending:
        same = pending["service"] == prefs.ai_service and pending["url"] == prefs.ai_url
        pending |= {"model": prefs.ai_model if same else "", "light": prefs.ai_light if same else ""}
    return render(request, "jobs/settings.html", {
        "ai": services.SERVICES[prefs.ai_service], "ai_name": llm.service_name(), "ai_services": [(k, s) for k, s in services.SERVICES.items()], "ai_pending": pending, "ai_examples": services.EXAMPLES, "ai_ready": llm.ready(),
        "skill_sets": SkillSet.objects.annotate(n=Count("vacancy")), "sources": Source.objects.annotate(n=Count("vacancy")).order_by("name"),
        "prefs": prefs, "work": SkillSet.WORK, "place": SkillSet.PLACE, "currency": Profile.load().currency, "blank": SkillSet(), **showing_form(prefs)})


def showing_form(prefs):
    """The ratings with their settings, the best rating among new finds, and how many show now."""
    new = Vacancy.objects.current().filter(status="new", advert=None)
    best = new.aggregate(**{key: Max(key) for key, _ in showing.RATINGS})
    total = new.count()
    return {"ratings": [(key, label, getattr(prefs, f"show_{key}"), best[key]) for key, label in showing.RATINGS], "shares": showing.SHARES,
            "new_total": total, "new_shown": total - len(showing.left_out(prefs, Profile.load().currency))}


@require_POST
def save_showing(request):
    p, d, clear = Preferences.load(), request.POST, "clear" in request.POST
    for key, _ in showing.RATINGS:
        setattr(p, f"show_{key}", 0 if clear else int(min(100, amount(d.get(key)) or 0)))
    share = d.get("requirements", "")
    p.show_requirements = int(share) if not clear and share in {str(n) for n, _ in showing.SHARES} else 0
    p.show_pay, p.show_fee = (None, None) if clear else (amount(d.get("pay")) or None, amount(d.get("fee")) or None)
    for name in ("no_barrier", "scored_only", "open_only"):
        setattr(p, f"show_{name}", not clear and name in d)
    p.save(update_fields=[f.name for f in Preferences._meta.fields if f.name.startswith("show_")])
    now = showing_form(p)
    shown, total = now["new_shown"], now["new_total"]
    text = "Every new vacancy shows again." if clear else f"Saved. {shown} of {total} new vacancies found online now show on your dashboard."
    if total and not shown:
        messages.warning(request, text + " Lower a requirement to see more.", extra_tags="warn")
    else:
        messages.success(request, text)
    return redirect(reverse("settings") + "#showing")


@require_POST
def save_skill_set(request):
    d = request.POST
    item = get_object_or_404(SkillSet, pk=d["id"]) if d.get("id", "").isdigit() else SkillSet()
    if "delete" in d and item.pk:
        item.delete()
        messages.success(request, "Skill set deleted. Its vacancies stay on your dashboard.")
        return redirect("settings")
    item.name, item.keywords, item.exclude = d.get("name", "").strip()[:120], d.get("keywords", "").strip(), d.get("exclude", "").strip()
    item.work = d.get("work") if d.get("work") in dict(SkillSet.WORK) else "both"
    item.place = d.get("place") if d.get("place") in dict(SkillSet.PLACE) else "any"
    item.locations, item.min_monthly_pay = d.get("locations", "").strip()[:300], amount(d.get("min_monthly_pay"))
    item.active = "active" in d
    if not item.name or not item.keyword_list:
        messages.error(request, "A skill set needs a name and at least one keyword.")
    else:
        item.save()
        messages.success(request, f"Saved “{item.name}”. It's used from the next search.")
    return redirect("settings")


@require_POST
def save_source(request):
    d = request.POST
    if d.get("id", "").isdigit():
        item = get_object_or_404(Source, pk=d["id"])
        if "delete" in d:
            item.delete()
            messages.success(request, "Job link deleted.")
        elif "check" in d:
            enqueue("search", item.pk, f"Check {item.name}", "Scout")
            messages.success(request, f"Checking {item.name}.")
        else:
            item.enabled = not item.enabled
            item.save(update_fields=["enabled"])
        return redirect("settings")
    url = d.get("url", "").strip()
    if url and "://" not in url:
        url = "https://" + url
    host = urlsplit(url).hostname
    if not host:
        messages.error(request, "Enter the address of a jobs page, such as https://example.com/careers.")
    elif blocked_site(url):
        messages.error(request, blocked_message(blocked_site(url)))
    elif Source.objects.filter(url=url).exists():
        messages.info(request, "That link is already on your list.")
    else:
        item = Source.objects.create(url=url[:500], name=(d.get("name", "").strip() or host.removeprefix("www."))[:120])
        enqueue("search", item.pk, f"Check {item.name}", "Scout")
        messages.success(request, f"Added {item.name}. Checking whether it can be read now.")
    return redirect("settings")


@require_POST
def save_preferences(request):
    p, d = Preferences.load(), request.POST

    def whole(name, low, high):
        n = amount(d.get(name))
        return getattr(p, name) if n is None else max(low, min(high, int(n)))

    p.auto_refresh = "auto_refresh" in d
    p.refresh_hours, p.min_quick_match = whole("refresh_hours", 1, 24), whole("min_quick_match", 1, 100)
    p.daily_ai_scores, p.max_age_days = whole("daily_ai_scores", 0, 200), whole("max_age_days", 1, 365)
    p.work_from = d.get("work_from", "").strip()[:300]
    p.save(update_fields=["work_from", "auto_refresh", "refresh_hours", "min_quick_match", "daily_ai_scores", "max_age_days"])
    messages.success(request, "Search settings saved.")
    return redirect("settings")


def _connect_ai(prefs, service, url, key):
    """Checks a key by listing the service's models. The service in use stays until a model is chosen and answers."""
    if not key.isascii() or re.search(r"\s", key):
        raise services.ServiceError("That doesn't look like a key. Copy it again from the service's website.")
    if services.SERVICES[service].key_page and not key:
        raise services.ServiceError("Enter your key. The link below the box shows where to get one.")
    models = services.models(services.Choice(service, url, "", key, False))
    if not models:
        raise services.ServiceError("Ollama has no models yet. Download one in Ollama first." if service == "ollama" else "This service didn't list any models your account can use.")
    if key:
        llm.save_key(service, url, key)
    prefs.ai_pending = {"service": service, "url": url, "models": models[:600]}
    prefs.save(update_fields=["ai_pending"])


@require_POST
def save_ai(request):
    p, d = Preferences.load(), request.POST
    everything = ["ai_service", "ai_url", "ai_model", "ai_light", "ai_pending"]
    try:
        if "cancel" in d:
            p.ai_pending = {}
            p.save(update_fields=["ai_pending"])
        elif "disconnect" in d and p.ai_service != "claude":
            llm.forget_key(p.ai_service, p.ai_url)
            messages.success(request, f"{llm.service_name()} disconnected and its key deleted from this laptop. The agents now use your Claude plan, if you have one.")
            p.ai_service, p.ai_url, p.ai_model, p.ai_light, p.ai_pending = "claude", "", "", "", {}
            p.save(update_fields=everything)
            llm.reset()
        elif "change" in d and p.ai_service != "claude":
            _connect_ai(p, p.ai_service, p.ai_url, llm.saved_key(p.ai_service, p.ai_url))
        elif "use" in d and p.ai_pending:
            url, service, models = p.ai_pending["url"], p.ai_pending["service"], p.ai_pending["models"]
            model, light = d.get("model", ""), d.get("light", "")
            if model not in models:
                raise services.ServiceError("Choose a model.")
            light = light if light in models and light != model else ""
            for name in filter(None, (model, light)):
                llm.test(services.Choice(service, url, name, llm.saved_key(service, url), False))
            p.ai_service, p.ai_url, p.ai_model, p.ai_light, p.ai_pending = service, url, model, light, {}
            p.save(update_fields=everything)
            llm.reset()
            messages.success(request, f"The agents now use {llm.service_name()} with {model}.")
        elif d.get("service") == "claude":
            llm.test(services.Choice("claude", "", "haiku", "", False))
            p.ai_service, p.ai_url, p.ai_model, p.ai_light, p.ai_pending = "claude", "", "", "", {}
            p.save(update_fields=everything)
            llm.reset()
            messages.success(request, "The agents now use your Claude plan.")
        elif d.get("service") in services.SERVICES:
            service = d["service"]
            typed = d.get("url", "").strip() if service in ("ollama", "other") else ""
            url = services.clean_url(typed or services.SERVICES[service].url)
            _connect_ai(p, service, url, d.get("key", "").strip() or llm.saved_key(service, url))
    except (services.ServiceError, llm.AIError) as exc:
        messages.error(request, str(exc))
    return redirect(reverse("settings") + "#ai")


@require_POST
def save_mailbox(request):
    p, d = Preferences.load(), request.POST
    if "disconnect" in d:
        mailbox.forget(p.mail_address)
        p.mail_address = ""
        p.save(update_fields=["mail_address"])
        messages.success(request, "Mailbox disconnected and its password deleted from this laptop. Replies already found stay here.")
    elif "connect" in d:
        p.mail_address = d.get("mail_address", "").strip()
        p.imap_host, p.smtp_host = d.get("imap_host", "").strip() or "imap.gmail.com", d.get("smtp_host", "").strip() or "smtp.gmail.com"
        password = re.sub(r"\s+", "", d.get("password", "")) if "gmail" in p.imap_host else d.get("password", "")
        if "@" not in p.mail_address or not password:
            messages.error(request, "Enter your email address and its app password.")
            return redirect("settings")
        try:
            mailbox.test_sign_in(p, password)
        except mailbox.MailError as exc:
            messages.error(request, str(exc))
            return redirect("settings")
        mailbox.save_password(p.mail_address, password)
        p.save(update_fields=["mail_address", "imap_host", "smtp_host"])
        messages.success(request, "Mailbox connected.")
    elif "test" in d and p.mail_address:
        try:
            mailbox.send_to_self(p, "Test from AI Job Search", "Email alerts are working. You'll hear from me when a strong, well-paid match turns up.")
            messages.success(request, f"Test email sent to {p.mail_address}.")
        except mailbox.MailError as exc:
            messages.error(request, str(exc))
    elif "check" in d and p.mail_address:
        enqueue("replies", label="Check your mailbox for replies", agent="Mailbox")
        messages.success(request, "Checking your mailbox for replies.")
    elif "rules" in d:
        for name in ("alert_overall", "alert_financial"):
            n = amount(d.get(name))
            if n is not None:
                setattr(p, name, max(1, min(100, int(n))))
        p.alerts, p.track_replies = "alerts" in d, "track_replies" in d
        p.save(update_fields=["alert_overall", "alert_financial", "alerts", "track_replies"])
        messages.success(request, "Email settings saved.")
    return redirect("settings")


# Activity -----------------------------------------------------------------
AGENTS = [("Profile", "Reads your CV, LinkedIn PDF and certificates"), ("Scout", "Finds vacancies and reads adverts you add"),
          ("Matcher", "Scores relevance and your chance of being considered"), ("Impact", "Works out the effect on money and daily life"),
          ("Recruiter research", "Looks up the employer"), ("Writer", "Tailors the CV, cover letter and email"),
          ("Checker", "Finds claims your profile doesn't support")]


def activity(request):
    month = timezone.localtime().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    counts = {r["agent"]: r for r in AICall.objects.filter(at__gte=month).values("agent").annotate(n=Count("pk"), failed=Count("pk", filter=Q(ok=False)))}
    return render(request, "jobs/activity.html", {"tasks": Task.objects.order_by("-pk")[:60],
                                                 "agents": [(n, d, counts.get(n, {})) for n, d in AGENTS], "last_call": AICall.objects.order_by("-pk").first(), "ai_name": llm.service_name()})


@require_POST
def check_ai(request):
    llm.reset()
    try:
        llm.ask("Status check", "Reply as asked.", "Set ok to true.", {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}, model="haiku")
        messages.success(request, "The AI is working.")
    except llm.AIError as exc:
        messages.error(request, str(exc))
    return back(request, "activity")


@require_POST
def incident_seen(request, pk):
    ServerIncident.objects.filter(pk=pk).update(seen=True)
    return back(request, "activity")


# Server control (tools/control.py) ----------------------------------------
def health(request):
    return JsonResponse({"ok": True})


@csrf_exempt  # Web pages can't send this header to another site, and the root password is needed anyway.
@require_POST
def stop_server(request):
    if request.headers.get("X-Job-Search") != "1":
        return JsonResponse({"error": "Use the server control window."}, status=403)
    try:
        return JsonResponse({"message": server.try_stop(json.loads(request.body).get("password"))})
    except Refused as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)
    except (ValueError, AttributeError):
        return JsonResponse({"error": "The request couldn't be read."}, status=400)


def pulse(request):
    last = Task.objects.filter(status__in=["done", "failed"]).order_by("-finished").first()
    return JsonResponse({"working": Task.objects.filter(status__in=["queued", "running"]).count(),
                         "mark": f"{last.pk}-{last.finished.timestamp()}" if last else ""})
