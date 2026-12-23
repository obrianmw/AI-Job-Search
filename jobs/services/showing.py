"""Which new vacancies are good enough for the dashboard, by the user's own requirements in Settings."""
from django.utils import timezone

RATINGS = [("overall", "Overall"), ("relevance", "Relevance"), ("chance", "Chance"), ("financial", "Money"), ("living", "Living")]
MET = {"yes": 1, "partly": 0.5, "unclear": 0.5, "no": 0}
SHARES = [(0, "Any"), (50, "At least half"), (75, "Most (three in four)"), (100, "All of them")]


def requirements(v):
    """How many of the advert's minimum requirements the user meets. None when it hasn't been judged or none are stated."""
    rows = (v.match_detail or {}).get("requirements")
    if not rows:
        return None
    points = sum(MET.get(r.get("met"), 0.5) for r in rows)
    return {"rows": rows, "met": sum(r.get("met") == "yes" for r in rows), "total": len(rows), "share": 100 * points / len(rows)}


def reasons(v, prefs, currency, today=None):
    """Why a new vacancy is left off the dashboard, in the user's words. Empty when it shows. What isn't known never counts against it."""
    out = []
    if prefs.show_open_only and v.deadline and v.deadline < (today or timezone.localdate()):
        out.append(f"Closed on {v.deadline.day} {v.deadline:%B}")
    if v.overall is None:
        return out + ["Not scored yet"] * prefs.show_scored_only
    for key, label in RATINGS:
        least, value = getattr(prefs, f"show_{key}"), getattr(v, key)
        if least and value is not None and value < least:
            out.append(f"{label} is {value}, you asked for {least}")
    money = (v.impact_detail or {}).get("money") or {}
    for key, least, what in (("monthly", prefs.show_pay, "a month"), ("project_value", prefs.show_fee, "for the project")):
        if least and money.get(key) is not None and money[key] < least:
            out.append(f"Pays about {currency} {money[key]:,.0f} {what}, you asked for {least:,.0f}")
    if prefs.show_no_barrier and (v.match_detail or {}).get("blocker"):
        out.append("Something stands in your way")
    need = requirements(v)
    if prefs.show_requirements and need and need["share"] < prefs.show_requirements:
        out.append(f"You fully meet {need['met']} of its {need['total']} minimum requirements")
    return out


def left_out(prefs, currency):
    """{vacancy id: reasons} for new finds that fall short. What the user uploaded, saved or applied for always shows."""
    from jobs.models import Vacancy
    today = timezone.localdate()
    found = Vacancy.objects.current().filter(status="new", advert=None).defer("description", "employer_brief")
    return {v.pk: why for v in found if (why := reasons(v, prefs, currency, today))}
