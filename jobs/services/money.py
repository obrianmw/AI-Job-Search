"""Pay comparison, worked out by code so the figures are never invented."""
import json
from datetime import timedelta

from django.utils import timezone

from .net import FetchError, safe_get

PER_MONTH = {"hour": 160, "day": 21.67, "week": 4.33, "month": 1, "year": 1 / 12}


def rates():
    """Units of each currency per US dollar, refreshed daily. Older rates are kept if the refresh fails."""
    from jobs.models import Preferences
    prefs = Preferences.load()
    if not prefs.rates or not prefs.rates_at or timezone.now() - prefs.rates_at > timedelta(days=1):
        try:
            data = json.loads(safe_get("https://open.er-api.com/v6/latest/USD", api=True)[1])
            if data.get("result") == "success":
                Preferences.objects.filter(pk=1).update(rates=data["rates"], rates_at=timezone.now())
                return data["rates"]
        except (FetchError, ValueError):
            pass
    return prefs.rates


def to_monthly(amount, currency, period, target, table):
    """Monthly amount in the target currency, or None for project fees and unknown currencies."""
    if amount is None or period not in PER_MONTH:
        return None
    if currency == target:
        return amount * PER_MONTH[period]
    if not table.get(currency) or not table.get(target):
        return None
    return amount * PER_MONTH[period] / table[currency] * table[target]


def convert(amount, currency, target, table):
    return to_monthly(amount, currency, "month", target, table)


def financial_impact(vacancy, profile, table):
    """Returns {score, monthly, change, percent, left_after_costs, project_value, basis, lines}."""
    ends = [x for x in (vacancy.pay_min, vacancy.pay_max) if x is not None]
    basis = "estimated" if vacancy.pay_estimated else "advert"
    if not ends:
        return {"score": None, "basis": "unknown", "lines": ["The advert doesn't state the pay."]}
    middle = sum(ends) / len(ends)
    cur = profile.currency
    fmt = lambda n: f"{cur} {n:,.0f}"
    if vacancy.pay_period == "fixed":
        value = convert(middle, vacancy.pay_currency, cur, table)
        if value is None:
            return {"score": None, "basis": basis, "lines": ["The project fee couldn't be converted."]}
        lines = [f"One-off project fee of about {fmt(value)}."]
        score = None
        if profile.monthly_costs:
            share = value / profile.monthly_costs
            lines.append(f"Covers about {share:.0%} of one month of your living costs.")
            score = round(min(95, 20 + 60 * min(share, 1.25)))
        return {"score": score, "basis": basis, "project_value": value, "lines": lines}
    monthly = to_monthly(middle, vacancy.pay_currency, vacancy.pay_period, cur, table)
    if monthly is None:
        return {"score": None, "basis": basis, "lines": ["The pay couldn't be converted to your currency."]}
    result = {"basis": basis, "monthly": monthly, "score": None, "lines": [f"About {fmt(monthly)} a month before tax."]}
    parts = []
    if profile.current_income:
        change = monthly - profile.current_income
        result.update(change=change, percent=round(100 * change / profile.current_income))
        lines_word = "more" if change >= 0 else "less"
        result["lines"].append(f"{fmt(abs(change))} a month {lines_word} than your current income.")
        parts.append(max(5, min(100, 50 + 50 * change / profile.current_income)))
    if profile.monthly_costs:
        left = monthly - profile.monthly_costs
        result["left_after_costs"] = left
        result["lines"].append(f"{fmt(left)} left after your usual living costs." if left >= 0
                               else f"{fmt(-left)} short of your usual living costs.")
        parts.append(max(5, min(100, 40 + 40 * left / profile.monthly_costs)))
    if parts:
        result["score"] = round(sum(parts) / len(parts))
    else:
        result["lines"].append("Add your income and living costs to your profile to see the effect on you.")
    return result
