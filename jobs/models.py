from django.db import models


class Singleton(models.Model):
    class Meta:
        abstract = True

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]


def empty_background():
    return {"skills": [], "experience": [], "education": [], "certifications": [], "projects": [], "languages": []}


class Profile(Singleton):
    full_name = models.CharField(max_length=200, blank=True)
    headline = models.CharField(max_length=300, blank=True)
    email = models.CharField(max_length=200, blank=True)
    phone = models.CharField(max_length=100, blank=True)
    location = models.CharField(max_length=200, blank=True)
    linkedin_url = models.CharField(max_length=300, blank=True)
    portfolio_url = models.CharField(max_length=300, blank=True)
    summary = models.TextField(blank=True)
    background = models.JSONField(default=empty_background)
    currency = models.CharField(max_length=3, default="MWK")
    current_income = models.FloatField(null=True, blank=True)
    monthly_costs = models.FloatField(null=True, blank=True)
    can_relocate = models.BooleanField(default=False)
    living_notes = models.TextField(blank=True)

    @property
    def ready(self):
        b = self.background
        return bool(self.full_name and b.get("skills") and (b.get("experience") or b.get("education")))


class ProfileDocument(models.Model):
    """A file, or a link to the user's own page, that the Profile agent reads."""
    file = models.FileField(upload_to="profile/", blank=True)
    url = models.CharField(max_length=1000, blank=True)
    name = models.CharField(max_length=300)
    status = models.CharField(max_length=20, default="reading")  # reading, read, failed
    message = models.TextField(blank=True)
    added = models.DateTimeField(auto_now_add=True)


class SkillSet(models.Model):
    WORK = [("both", "Jobs and freelance tasks"), ("job", "Jobs only"), ("task", "Freelance tasks only")]
    PLACE = [("any", "Remote or onsite"), ("remote", "Remote only"), ("onsite", "Onsite or hybrid only")]

    name = models.CharField(max_length=120)
    keywords = models.TextField(help_text="One per line or separated by commas")
    exclude = models.TextField(blank=True)
    work = models.CharField(max_length=10, choices=WORK, default="both")
    place = models.CharField(max_length=10, choices=PLACE, default="any")
    locations = models.CharField(max_length=300, blank=True)
    min_monthly_pay = models.FloatField(null=True, blank=True)
    active = models.BooleanField(default=True)

    @staticmethod
    def split(text):
        return [w.strip().lower() for w in text.replace("\n", ",").split(",") if w.strip()]

    @property
    def keyword_list(self):
        return self.split(self.keywords)

    @property
    def exclude_list(self):
        return self.split(self.exclude)

    @property
    def location_list(self):
        return self.split(self.locations)


class Source(models.Model):
    name = models.CharField(max_length=120)
    url = models.CharField(max_length=500, unique=True)
    enabled = models.BooleanField(default=True)
    last_checked = models.DateTimeField(null=True, blank=True)
    ok = models.BooleanField(null=True)
    message = models.CharField(max_length=400, blank=True)


class Advert(models.Model):
    """Something the user added by hand: a file, pasted text or a link."""
    name = models.CharField(max_length=300)
    file = models.FileField(upload_to="adverts/", blank=True)
    text = models.TextField(blank=True)
    url = models.CharField(max_length=1000, blank=True)
    status = models.CharField(max_length=20, default="reading")  # reading, read, failed
    message = models.TextField(blank=True)
    added = models.DateTimeField(auto_now_add=True)


class VacancyQuerySet(models.QuerySet):
    """Leftovers are results nobody acted on, from job links since deleted or turned off."""
    LEFTOVER = models.Q(status="new", advert=None) & (models.Q(source=None) | models.Q(source__enabled=False))

    def current(self):
        return self.exclude(self.LEFTOVER)

    def leftover(self):
        return self.filter(self.LEFTOVER)

    def applied(self):
        """Everything the user has applied for, including jobs they moved elsewhere after sending."""
        sent = SentEmail.objects.filter(vacancy=models.OuterRef("pk"), status__in=["sent", "unsure"])
        return self.filter(models.Q(status__in=Vacancy.APPLIED) | models.Exists(sent))


class Vacancy(models.Model):
    objects = VacancyQuerySet.as_manager()

    STATUS = [("new", "New"), ("saved", "Saved"), ("preparing", "Preparing"), ("applied", "Applied"),
              ("interview", "Interview"), ("offer", "Offer"), ("rejected", "Not successful"), ("dismissed", "Dismissed")]
    APPLIED = ("applied", "interview", "offer", "rejected")
    PERIODS = [("hour", "hour"), ("day", "day"), ("week", "week"), ("month", "month"), ("year", "year"), ("fixed", "whole project")]

    source = models.ForeignKey(Source, null=True, blank=True, on_delete=models.SET_NULL)
    advert = models.ForeignKey(Advert, null=True, blank=True, on_delete=models.SET_NULL, related_name="vacancies")
    skill_set = models.ForeignKey(SkillSet, null=True, blank=True, on_delete=models.SET_NULL)
    title = models.CharField(max_length=300)
    company = models.CharField(max_length=200, blank=True)
    url = models.CharField(max_length=1000, blank=True)
    apply_email = models.CharField(max_length=200, blank=True)
    contact_name = models.CharField(max_length=200, blank=True)
    location = models.CharField(max_length=300, blank=True)
    remote = models.BooleanField(null=True)
    kind = models.CharField(max_length=10, default="job")  # job, task
    description = models.TextField(blank=True)
    pay_min = models.FloatField(null=True, blank=True)
    pay_max = models.FloatField(null=True, blank=True)
    pay_currency = models.CharField(max_length=3, blank=True)
    pay_period = models.CharField(max_length=10, blank=True, choices=PERIODS)
    pay_estimated = models.BooleanField(default=False)
    deadline = models.DateField(null=True, blank=True)
    posted = models.DateTimeField(null=True, blank=True)
    found = models.DateTimeField(auto_now_add=True)
    fingerprint = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=20, choices=STATUS, default="new", db_index=True)
    notes = models.TextField(blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    alerted_at = models.DateTimeField(null=True, blank=True)

    quick_match = models.IntegerField(default=0)
    relevance = models.IntegerField(null=True, blank=True)
    chance = models.IntegerField(null=True, blank=True)
    financial = models.IntegerField(null=True, blank=True)
    living = models.IntegerField(null=True, blank=True)
    overall = models.IntegerField(null=True, blank=True, db_index=True)
    match_detail = models.JSONField(default=dict, blank=True)
    impact_detail = models.JSONField(default=dict, blank=True)
    employer_brief = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name_plural = "vacancies"

    @property
    def pay_text(self):
        if self.pay_min is None and self.pay_max is None:
            return ""
        lo, hi = self.pay_min, self.pay_max
        amount = f"{lo:,.0f} to {hi:,.0f}" if lo and hi and lo != hi else f"{(hi or lo or 0):,.0f}"
        period = {"fixed": "for the project", "": ""}.get(self.pay_period, f"{'an' if self.pay_period == 'hour' else 'a'} {self.pay_period}")
        return f"{self.pay_currency} {amount} {period}".strip()


class Application(models.Model):
    vacancy = models.OneToOneField(Vacancy, on_delete=models.CASCADE, related_name="application")
    cv = models.JSONField(default=dict, blank=True)
    cover_letter = models.TextField(blank=True)
    email_subject = models.CharField(max_length=300, blank=True)
    email_body = models.TextField(blank=True)
    concerns = models.JSONField(default=list, blank=True)
    checked = models.BooleanField(default=False)
    strategy = models.TextField(blank=True)
    updated = models.DateTimeField(auto_now=True)


class SupportingFile(models.Model):
    """A certificate, ID or reference kept for attaching to applications. The agents see the type and issuer, never the file."""
    GROUPS = [
        ("Identity", [("id", "National ID"), ("passport", "Passport"), ("birth", "Birth certificate"), ("driving", "Driving licence"), ("photo", "Passport-size photo")]),
        ("Education", [("msce", "MSCE / O-Level"), ("alevel", "A-Level"), ("certificate", "College or trade certificate"), ("diploma", "Diploma"), ("degree", "Degree"),
                       ("masters", "Master's or higher"), ("transcript", "Academic transcript")]),
        ("Professional", [("professional", "Professional or training certificate"), ("licence", "Professional licence or membership"), ("reference", "Reference letter"),
                          ("police", "Police clearance"), ("portfolio", "Portfolio or work samples")]),
        ("Anything else", [("other", "Other document")]),
    ]
    KINDS = {key: label for _, items in GROUPS for key, label in items}

    kind = models.CharField(max_length=20, blank=True)
    issuer = models.CharField(max_length=200, blank=True)
    file = models.FileField(upload_to="supporting/")
    name = models.CharField(max_length=300)
    added = models.DateTimeField(auto_now_add=True)

    @property
    def title(self):
        """What it is, with who issued it when that tells two apart. Untyped files keep their own name."""
        if self.kind not in self.KINDS or self.kind == "other":
            return self.name
        identity = self.kind in dict(self.GROUPS[0][1])
        return self.KINDS[self.kind] + (f", {self.issuer}" if self.issuer and not identity else "")


class SentEmail(models.Model):
    """An application email: a draft to review, then the record of what was sent. Its files are in data/files/sent/<id>."""
    vacancy = models.ForeignKey(Vacancy, on_delete=models.CASCADE, related_name="emails")
    to = models.CharField(max_length=1000)
    subject = models.CharField(max_length=300)
    body = models.TextField()
    choice = models.JSONField(default=dict)
    files = models.JSONField(default=list)
    notes = models.JSONField(default=list)
    status = models.CharField(max_length=10, default="draft")  # draft, sending, sent, test (only to yourself), failed, unsure
    message = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)


class Reply(models.Model):
    """An email from an employer the user applied to."""
    vacancy = models.ForeignKey(Vacancy, on_delete=models.CASCADE, related_name="replies")
    key = models.CharField(max_length=300, unique=True)
    sender = models.CharField(max_length=200)
    sender_name = models.CharField(max_length=200, blank=True)
    subject = models.CharField(max_length=300)
    body = models.TextField(blank=True)
    at = models.DateTimeField()
    spam = models.BooleanField(default=False)
    seen = models.BooleanField(default=False)


class Task(models.Model):
    """Work queue. Also the history shown on the Activity page."""
    kind = models.CharField(max_length=30)
    ref = models.IntegerField(null=True, blank=True)
    label = models.CharField(max_length=300)
    agent = models.CharField(max_length=40, blank=True)
    status = models.CharField(max_length=10, default="queued", db_index=True)  # queued, running, done, failed
    message = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)
    started = models.DateTimeField(null=True, blank=True)
    finished = models.DateTimeField(null=True, blank=True)


class ServerIncident(models.Model):
    """A run that ended without the root password, shown until the user acknowledges it."""
    at = models.DateTimeField()
    text = models.TextField()
    seen = models.BooleanField(default=False)


class AICall(models.Model):
    agent = models.CharField(max_length=40)
    model = models.CharField(max_length=60)
    service = models.CharField(max_length=20, default="claude")
    ok = models.BooleanField()
    blocked = models.BooleanField(default=False)  # Nothing works until the user changes something.
    cost_usd = models.FloatField(default=0)
    message = models.CharField(max_length=500, blank=True)
    at = models.DateTimeField(auto_now_add=True)


class Preferences(Singleton):
    auto_refresh = models.BooleanField(default=True)
    refresh_hours = models.IntegerField(default=3)
    last_search = models.DateTimeField(null=True, blank=True)
    min_quick_match = models.IntegerField(default=45)
    daily_ai_scores = models.IntegerField(default=15)
    max_age_days = models.IntegerField(default=30)
    work_from = models.CharField(max_length=300, blank=True, default="Africa, EMEA")
    # What a new find must meet to show on the dashboard (services.showing). 0, empty or off leaves nothing out.
    show_overall = models.IntegerField(default=0)
    show_relevance = models.IntegerField(default=0)
    show_chance = models.IntegerField(default=0)
    show_financial = models.IntegerField(default=0)
    show_living = models.IntegerField(default=0)
    show_requirements = models.IntegerField(default=0)
    show_pay = models.FloatField(null=True, blank=True)
    show_fee = models.FloatField(null=True, blank=True)
    show_no_barrier = models.BooleanField(default=False)
    show_scored_only = models.BooleanField(default=False)
    show_open_only = models.BooleanField(default=False)
    mail_address = models.CharField(max_length=200, blank=True)
    imap_host = models.CharField(max_length=200, default="imap.gmail.com")
    smtp_host = models.CharField(max_length=200, default="smtp.gmail.com")
    alerts = models.BooleanField(default=True)
    alert_overall = models.IntegerField(default=70)
    alert_financial = models.IntegerField(default=60)
    track_replies = models.BooleanField(default=True)
    replies_checked = models.DateTimeField(null=True, blank=True)
    rates = models.JSONField(default=dict, blank=True)
    rates_at = models.DateTimeField(null=True, blank=True)
    ai_service = models.CharField(max_length=20, default="claude")  # A key of agents.services.SERVICES. API keys are in Windows Credential Manager.
    ai_url = models.CharField(max_length=300, blank=True)
    ai_model = models.CharField(max_length=200, blank=True)
    ai_light = models.CharField(max_length=200, blank=True)
    ai_pending = models.JSONField(default=dict, blank=True)  # A service that answered, waiting for a model to be chosen.
