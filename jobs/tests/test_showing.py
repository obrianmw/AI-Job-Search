"""What the user asks for in Settings decides which new finds show on the dashboard."""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from jobs.agents import pipeline
from jobs.models import AICall, Advert, Preferences, Profile, SkillSet, Source, Task, Vacancy


class Showing(TestCase):
    def setUp(self):
        self.source = Source.objects.create(name="On", url="https://on.com/feed")
        SkillSet.objects.create(name="Design", keywords="designer")
        Profile.objects.create(pk=1, full_name="Ada Banda", currency="MWK", background={"skills": ["Figma"], "education": [{"qualification": "Diploma"}]})
        self.n = 0

    def job(self, title, **k):
        self.n += 1
        scores = dict(overall=60, relevance=70, chance=50, financial=80, living=55)
        return Vacancy.objects.create(**(dict(title=title, fingerprint=str(self.n), source=self.source, quick_match=60) | scores | k))

    def ask(self, **k):
        return self.client.post("/settings/showing", k, follow=True)

    def shown(self, query=""):
        page = self.client.get("/" + query)
        return {v.title for _, rows, _ in page.context["sections"] for v in rows}

    def test_nothing_is_left_out_until_asked(self):
        self.job("Low", overall=5, chance=1, match_detail={"blocker": "No"}, deadline=timezone.localdate() - timedelta(days=3))
        self.job("Unscored", overall=None)
        self.assertEqual(self.shown(), {"Low", "Unscored"})
        self.assertNotContains(self.client.get("/"), "left out")

    def test_each_requirement(self):
        yesterday = timezone.localdate() - timedelta(days=1)
        need = lambda *met: {"requirements": [{"need": str(i), "met": m} for i, m in enumerate(met)]}
        self.job("Good", match_detail=need("yes", "yes"), impact_detail={"money": {"monthly": 900000}})
        cases = [
            ({"overall": "50"}, dict(overall=49), "Overall is 49, you asked for 50"),
            ({"relevance": "50"}, dict(relevance=49), "Relevance is 49"),
            ({"chance": "50"}, dict(chance=49), "Chance is 49"),
            ({"financial": "50"}, dict(financial=49), "Money is 49"),
            ({"living": "50"}, dict(living=49), "Living is 49"),
            ({"requirements": "75"}, dict(match_detail=need("yes", "partly", "no")), "You fully meet 1 of its 3 minimum requirements"),
            ({"pay": "700,000"}, dict(impact_detail={"money": {"monthly": 650000}}), "Pays about MWK 650,000 a month, you asked for 700,000"),
            ({"fee": "50000"}, dict(impact_detail={"money": {"project_value": 12000}}), "Pays about MWK 12,000 for the project"),
            ({"no_barrier": "on"}, dict(match_detail={"blocker": "Needs a visa"}), "Something stands in your way"),
            ({"scored_only": "on"}, dict(overall=None), "Not scored yet"),
            ({"open_only": "on"}, dict(deadline=yesterday), "Closed on"),
        ]
        for asked, short, reason in cases:
            with self.subTest(asked):
                v = self.job("Short", **short)
                self.assertContains(self.ask(**asked), "1 of 2 new vacancies found online now show")
                self.assertEqual(self.shown(), {"Good"})
                self.assertEqual(self.shown("?below=1"), {"Short"})
                self.assertContains(self.client.get("/?below=1"), reason)
                self.assertContains(self.client.get(f"/vacancy/{v.pk}"), "Left out of your dashboard")
                v.delete()

    def test_what_is_not_known_never_counts_against_a_job(self):
        self.job("Unknown", financial=None, match_detail={"verdict": "Fine"}, impact_detail={"money": {"score": None}})
        self.job("None stated", financial=95, match_detail={"requirements": []})
        self.ask(financial="90", pay="999999", fee="999999", requirements="100", no_barrier="on", open_only="on")
        self.assertEqual(self.shown(), {"Unknown", "None stated"})

    def test_the_users_own_always_show(self):
        self.job("Saved", overall=1, status="saved")
        self.job("Applied", overall=1, status="applied")
        self.job("Upload", overall=1, source=None, advert=Advert.objects.create(name="a.pdf", status="read"))
        found = self.job("Found", overall=1)
        self.ask(overall="50")
        self.assertEqual(self.shown("?status=all"), {"Saved", "Applied", "Upload"})
        self.client.post(f"/vacancy/{found.pk}/status", {"status": "saved"})
        self.assertIn("Found", self.shown())

    def test_counts_and_messages(self):
        self.job("Low", overall=10)
        self.assertContains(self.ask(overall="50"), "0 of 1 new vacancies found online now show on your dashboard. Lower a requirement")
        page = self.client.get("/")
        self.assertContains(page, "1 new vacancy left out")
        self.assertContains(page, "No new vacancy meets your requirements yet")
        self.assertContains(page, "To review (0)")
        self.assertContains(self.ask(clear="1", overall="50"), "Every new vacancy shows again")
        self.assertEqual(self.shown(), {"Low"})

    def test_odd_input_is_made_safe(self):
        self.ask(overall="900", chance="-4", living="abc", requirements="33", pay="0", fee="lots")
        p = Preferences.load()
        self.assertEqual((p.show_overall, p.show_chance, p.show_living, p.show_requirements, p.show_pay, p.show_fee), (100, 0, 0, 0, None, None))

    def test_alerts_follow_them(self):
        self.job("Low chance", overall=90, financial=90, chance=20)
        self.assertEqual(len(pipeline.alert_matches(Preferences.load())), 1)
        self.ask(chance="40")
        self.assertEqual(pipeline.alert_matches(Preferences.load()), [])

    def test_older_scores_are_judged_again_only_when_needed_and_within_the_limit(self):
        for i in range(4):
            self.job(f"Old {i}", overall=60 + i, match_detail={"verdict": "Fine"})
        self.job("Judged", match_detail={"requirements": []})
        self.job("Too low", overall=10, match_detail={})
        Preferences.objects.update_or_create(pk=1, defaults={"daily_ai_scores": 4})
        self.assertEqual(pipeline.queue_scores(), 0)
        self.ask(requirements="50", overall="30")
        self.job("Unscored", overall=None)
        AICall.objects.create(agent="Matcher", ok=True)
        self.assertEqual(pipeline.queue_scores(), 3)
        self.assertEqual(list(Task.objects.order_by("pk").values_list("label", flat=True)), ["Score Unscored", "Score Old 3", "Score Old 2"])

    def test_requirements_are_kept_and_shown(self):
        v = self.job("Designer", overall=None)
        answer = {"relevance": 80, "chance": 60, "verdict": "Good", "blocker": "", "reasons": [], "gaps": [], "remote": "yes", "kind": "job", "pay_min": None, "pay_max": None, "pay_currency": "",
                  "pay_period": "", "deadline": "", "apply_email": "", "requirements": [{"need": "Figma", "met": "yes"}, {"need": "Five years", "met": "no"}]}
        impact = {"living": 50, "summary": "", "positives": [], "costs": [], "assumptions": [], "estimate_min": None, "estimate_max": None, "estimate_currency": "", "estimate_period": "", "estimate_basis": ""}
        with patch("jobs.agents.roles.match", return_value=answer), patch("jobs.agents.roles.impact", return_value=impact), patch("jobs.services.money.rates", return_value={}):
            pipeline.score(v, Profile.load())
        page = self.client.get(f"/vacancy/{v.pk}")
        self.assertContains(page, "you fully meet 1 of 2")
        self.assertContains(page, "Not met")
