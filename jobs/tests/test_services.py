from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from jobs.agents import llm, pipeline, roles, services
from jobs.models import AICall, Preferences, Profile, SentEmail, Vacancy
from jobs.services import mailbox

from .standin import KEY, StandIn

SEARCHING = ("anthropic", "openai", "gemini", "openrouter")


class Vault:
    """Stands in for Windows Credential Manager, so tests never touch the real one."""
    def __init__(self):
        self.d = {}

    def patch(self, case):
        for name, to in {"set_password": lambda v, u, p: self.d.__setitem__((v, u), p), "get_password": lambda v, u: self.d.get((v, u)),
                         "delete_password": lambda v, u: self.d.pop((v, u), None)}.items():
            q = patch.object(llm.keyring, name, to)
            q.start()
            case.addCleanup(q.stop)


class Base(TestCase):
    def setUp(self):
        llm.reset()
        services._format.clear()
        self.addCleanup(llm.reset)
        self.vault = Vault()
        self.vault.patch(self)
        self.ai = StandIn()
        self.addCleanup(self.ai.close)
        here = {k: s._replace(url=self.ai.url) if s.url else s for k, s in services.SERVICES.items()}
        for target in (services.SERVICES, llm.SERVICES):
            q = patch.dict(target, here)
            q.start()
            self.addCleanup(q.stop)

    def use(self, service, model="big-model", light=""):
        p = Preferences.load()
        p.ai_service, p.ai_url, p.ai_model, p.ai_light = service, self.ai.url, model, light
        p.save()
        llm.save_key(service, self.ai.url, KEY)
        return p


class Services(Base):
    def test_every_service_answers_in_the_agents_format(self):
        v = Vacancy.objects.create(title="Designer", company="Acme", description="Needs Figma", fingerprint="1")
        for name in services.SERVICES:
            if name == "claude":
                continue
            with self.subTest(name):
                self.use(name)
                self.assertEqual(llm.ask("A", "s", "p", roles.obj(score=roles.SCORE, pay=roles.N, kind=roles.KIND)), {"score": 70, "pay": 5, "kind": "job"})
                brief = roles.research(v)
                self.assertEqual(brief["searched"], name in SEARCHING)
        self.assertEqual(AICall.objects.filter(ok=False).count(), 0)

    def test_a_search_that_never_happened_is_not_claimed(self):
        self.ai.searches = False
        for name in SEARCHING:
            with self.subTest(name):
                self.use(name)
                self.assertIs(roles.research(Vacancy(title="x", company="Acme"))["searched"], False)

    def test_pictures_are_sent(self):
        for name, mark in (("openai", "data:image/png;base64,cGlj"), ("ollama", "cGlj"), ("anthropic", "cGlj")):
            self.use(name)
            llm.ask("A", "s", "p", roles.obj(a=roles.S), images=[b"pic"])
            self.assertIn(mark, str(self.ai.seen[-1][1]))

    def test_number_limits_are_checked_here_not_sent(self):
        self.use("openai")
        self.ai.answers = ['```json\n{"score": "180", "ok": "true"}\n```']
        self.assertEqual(llm.ask("A", "s", "p", roles.obj(score=roles.SCORE, ok=roles.B)), {"score": 100, "ok": True})
        self.assertNotIn("maximum", str(self.ai.seen[-1][1]["response_format"]))

    def test_simpler_formats_are_tried_once_then_remembered(self):
        self.use("other")
        self.ai.formats = ()
        for _ in range(2):
            llm.ask("A", "s", "p", roles.obj(a=roles.S))
        self.assertEqual(len(self.ai.seen), 4)

    def test_a_bad_answer_is_asked_for_again_then_reported(self):
        self.use("other")
        self.ai.answers = ["I think so", '{"a": "yes"}']
        self.assertEqual(llm.ask("A", "s", "p", roles.obj(a=roles.S)), {"a": "yes"})
        self.ai.answers = ["no", "still no"]
        with self.assertRaisesMessage(llm.AIError, "needed format"):
            llm.ask("A", "s", "p", roles.obj(a=roles.S))

    def test_refusals_pause_the_agents_and_say_what_to_do(self):
        for name in ("openai", "gemini", "anthropic", "other"):
            for status, reason, said in ((401, "bad", "didn't accept the key"), (400, "API key not valid", "didn't accept the key"), (402, "Insufficient Balance", "no credit"), (404, "gone", "Choose another")):
                with self.subTest(name, status=status, reason=reason):
                    llm.reset()
                    self.use(name)
                    self.ai.fail = (status, reason)
                    for _ in range(2):
                        with self.assertRaisesMessage(llm.AIUnavailable, said):
                            llm.ask("A", "s", "p", roles.obj(a=roles.S))
                    llm._down.update(until=0, message="")
                    self.assertIn(said, llm.unavailable_message())

    def test_simple_work_goes_to_the_lighter_model(self):
        self.use("openai", light="small-model")
        roles.read_adverts("text")
        self.assertEqual(self.ai.seen[-1][1]["model"], "small-model")
        roles.read_adverts("text", images=[b"x"])
        self.assertEqual(self.ai.seen[-1][1]["model"], "big-model")

    def test_keys_only_travel_encrypted(self):
        for bad in ("http://api.example.com", "ftp://x.com", "https://me:pw@x.com", "", "http://127.0.0.1.evil.com"):
            with self.assertRaises(services.ServiceError, msg=bad):
                services.clean_url(bad)
        self.assertEqual(services.clean_url("api.deepseek.com/chat/completions"), "https://api.deepseek.com")
        self.assertEqual(services.clean_url("http://localhost:1234/v1/"), "http://localhost:1234/v1")


class Choosing(Base):
    def post(self, **data):
        return self.client.post("/settings/ai", data, follow=True)

    def test_connect_choose_and_disconnect(self):
        page = self.post(service="openai", key=KEY)
        self.assertContains(page, "is connected")
        self.assertNotContains(page, "text-embedding-3")
        self.assertNotContains(page, KEY)
        self.assertEqual(Preferences.load().ai_service, "claude")
        self.assertContains(self.post(use="1", model="big-model", light="small-model"), "The agents now use")
        p = Preferences.load()
        self.assertEqual((p.ai_service, p.ai_model, p.ai_light, p.ai_pending), ("openai", "big-model", "small-model", {}))
        self.assertTrue(llm.ready())
        self.assertNotIn(KEY, str(list(Preferences.objects.values())))
        self.assertContains(self.post(change="1"), "Test and use")
        self.post(disconnect="1")
        self.assertEqual((Preferences.load().ai_service, self.vault.d), ("claude", {}))

    def test_problems_leave_the_service_in_use_alone(self):
        self.assertContains(self.post(service="openai", key="wrong"), "accept the key")
        self.assertContains(self.post(service="openai", key=""), "Enter your key")
        self.assertContains(self.post(service="other", url="http://example.com", key="x"), "must start with https://")
        self.assertEqual((Preferences.load().ai_pending, self.vault.d), ({}, {}))
        self.post(service="openai", key=KEY)
        self.ai.fail = (402, "insufficient_quota")
        self.assertContains(self.post(use="1", model="big-model"), "no credit")
        self.assertContains(self.post(use="1", model="invented"), "Choose a model")
        self.assertEqual(Preferences.load().ai_service, "claude")

    def test_ollama_on_this_laptop(self):
        self.post(service="ollama", url=self.ai.url)
        self.assertContains(self.post(use="1", model="local-model:8b"), "search the web")


class Applied(Base):
    def setUp(self):
        super().setUp()
        p = Profile.load()
        p.full_name, p.email, p.background = "Ada Banda", "ada@x.com", {"skills": ["Figma"], "experience": [{"title": "Designer", "employer": "Studio"}]}
        p.save()
        prefs = Preferences.load()
        prefs.mail_address = "me@x.com"
        prefs.save()
        self.first = timezone.now() - timedelta(days=30)
        self.v = Vacancy.objects.create(title="UX Designer", company="Acme", fingerprint="1", apply_email="jobs@acme.com", status="rejected", applied_at=self.first,
                                        employer_brief={"found": True, "about": "", "cautions": [], "notes": []})
        SentEmail.objects.create(vacancy=self.v, to="jobs@acme.com", subject="S", body="B", status="sent", sent_at=self.first, choice={"pack": "separate", "format": "pdf"})

    def test_page_lists_only_what_was_applied_for(self):
        Vacancy.objects.create(title="Not yet", fingerprint="2")
        Vacancy.objects.create(title="By hand", fingerprint="3", status="applied")
        page = self.client.get("/applied")
        for text in ("UX Designer", "By hand", "jobs@acme.com", "Apply again", '<span class="count">2</span>'):
            self.assertContains(page, text)
        self.assertNotContains(page, "Not yet")
        self.assertNotContains(self.client.get("/applied?status=rejected"), "By hand")
        Vacancy.objects.filter(pk=self.v.pk).update(status="dismissed")
        self.assertContains(self.client.get("/applied"), "UX Designer")

    def test_apply_again_sends_a_new_email_and_keeps_the_old(self):
        self.assertContains(self.client.get(f"/vacancy/{self.v.pk}/apply"), "You already sent an application")
        r = self.client.post(f"/vacancy/{self.v.pk}/apply", {"to": "hr@acme.com", "subject": "Again", "body": "Hello", "cv": "on", "pack": "separate", "format": "pdf", "review": "1"})
        with patch.object(mailbox, "send_application", return_value={}) as send:
            self.client.post(r.url)
        self.assertEqual(send.call_count, 1)
        self.v.refresh_from_db()
        self.assertEqual((self.v.status, self.v.applied_at, self.v.emails.filter(status="sent").count()), ("applied", self.first, 2))
        page = self.client.get("/applied")
        self.assertContains(page, "Applied 2 times")
        self.assertContains(page, "sent to hr@acme.com")

    def test_sending_to_yourself_is_a_test_not_an_application(self):
        self.v.status, self.v.description = "preparing", "Write to jobs@acme.com"
        self.v.emails.all().delete()
        self.v.save()
        data = {"to": "Me@x.com", "subject": "Try", "body": "Hello", "cv": "on", "pack": "separate", "format": "pdf", "review": "1"}
        r = self.client.post(f"/vacancy/{self.v.pk}/apply", data)
        with patch.object(mailbox, "send_application", return_value={}):
            self.assertContains(self.client.post(r.url, follow=True), "Sent to your own address as a test")
        self.v.refresh_from_db()
        self.assertEqual((self.v.status, self.v.apply_email), ("preparing", "jobs@acme.com"))
        self.assertNotContains(self.client.get("/applied"), "UX Designer")
        # One recorded as applied before this rule existed is pointed out, and applying again offers the employer's address.
        self.v.emails.update(status="sent")
        Vacancy.objects.filter(pk=self.v.pk).update(status="applied", apply_email="me@x.com")
        self.assertContains(self.client.get("/applied"), "It only went to your own address")
        page = self.client.get(f"/vacancy/{self.v.pk}/apply")
        self.assertContains(page, 'value="jobs@acme.com"')
        self.assertContains(page, "only went to your own address")
        self.assertNotContains(page, "applying again and why")

    def test_an_employer_only_judged_by_the_advert_needs_a_tick(self):
        self.use("ollama")
        self.v.employer_brief = {}
        self.v.save()
        pipeline.check_employer(self.v)
        self.v.employer_brief |= {"cautions": []}
        self.v.save()
        page = self.client.get(f"/vacancy/{self.v.pk}/employer?send=1")
        self.assertContains(page, "Only the advert was checked")
        self.assertNotContains(page, "No warning signs found")
        self.assertContains(page, 'value="unsearched"')
        self.assertNotContains(page, "Look them up now")
        self.use("openai")
        self.assertContains(self.client.get(f"/vacancy/{self.v.pk}/employer"), "Look them up now")
        pipeline.check_employer(self.v)
        self.assertTrue(self.v.employer_brief["searched"])


class ErrorPages(TestCase):
    """Errors keep the system's design and say what to do next."""

    def test_pages(self):
        from unittest.mock import patch

        from django.test import Client

        from jobs.services.control import server
        page = self.client.get("/nothing-here")
        self.assertContains(page, "Page not found", status_code=404)
        self.assertContains(page, "jobs/app.css", status_code=404)
        self.assertContains(Client(enforce_csrf_checks=True).post("/settings"), "This page is out of date", status_code=403)
        with patch.object(server, "stopping", True):
            self.assertContains(self.client.post("/settings"), "nothing was changed", status_code=503)
        with patch("jobs.views.Preferences.load", side_effect=RuntimeError("broken")):
            self.assertContains(Client(raise_request_exception=False).get("/settings"), "Something went wrong", status_code=500)
