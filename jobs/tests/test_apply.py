import io
import smtplib
from tempfile import TemporaryDirectory
from unittest.mock import patch

import docx
import pymupdf
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from jobs.agents import pipeline, roles
from jobs.models import Application, Preferences, Profile, SentEmail, SupportingFile, Task, Vacancy
from jobs.services import apply, export, mailbox


def pdf(text, **save):
    d = pymupdf.open()
    d.new_page().insert_text((50, 80), text)
    return d.tobytes(**save)


def photo():
    return pymupdf.open(stream=pdf("photo"), filetype="pdf")[0].get_pixmap().tobytes("jpg")


def text_of(data):
    with pymupdf.open(stream=data, filetype="pdf") as d:
        return [p.get_text() for p in d]


class QuickApply(TestCase):
    def setUp(self):
        folder = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        from pathlib import Path
        settings = override_settings(MEDIA_ROOT=Path(folder.name))
        settings.enable()
        self.addCleanup(settings.disable)
        p = Profile.load()
        p.full_name, p.headline, p.email, p.phone = "Ada Banda", "Designer", "ada@x.com", "0999"
        p.background = {"skills": ["Figma", "Excel"], "experience": [{"title": "Designer", "employer": "Studio", "details": "Drew logos\nLed a team"}]}
        p.save()
        self.prefs = Preferences.load()
        self.prefs.mail_address = "me@gmail.com"
        self.prefs.save()
        q = patch.object(mailbox.keyring, "get_password", lambda *a: "secret")
        q.start()
        self.addCleanup(q.stop)
        self.v = Vacancy.objects.create(title="UX Designer", company="Acme", fingerprint="1", apply_email="jobs@acme.com", employer_brief={"found": True, "about": "Makers.", "cautions": [], "notes": []},
                                        description="Needs Figma. Write to jobs@acme.com or boss@acme.com.")
        self.url = f"/vacancy/{self.v.pk}/apply"

    def written(self):
        return Application.objects.create(vacancy=self.v, checked=True, cover_letter="Dear Acme\n\nMy letter", email_subject="Hello", email_body="CV and cover letter attached.",
                                          cv={"headline": "Tailored", "summary": "", "skills": ["Figma"], "experience": []})

    def review(self, follow=True, **data):
        return self.client.post(self.url, {"to": "jobs@acme.com", "subject": "S", "body": "B", "cv": "on", "pack": "separate", "format": "pdf", "review": "1"} | data, follow=follow)

    def names(self):
        return [f["name"] for f in SentEmail.objects.get().files]

    def data(self, n=0):
        r = self.client.get(f"/email/{SentEmail.objects.get().pk}/file/{n}")
        return b"".join(r.streaming_content)

    def test_cv_details_stay_tidy(self):
        p = Profile(linkedin_url="https://www.linkedin.com/in/ada/")
        self.assertEqual(export.contact(p), "linkedin.com/in/ada")
        self.assertEqual(export.dates({"start": "2018", "end": "2018"}), "2018")
        rows = export.cv_sections({"projects": [{"name": "X", "description": "One\r\nTwo", "link": ""}]})
        self.assertEqual(rows[0][1][0][2], ["One", "Two"])

    def test_page_offers_a_plain_email_and_the_general_cv(self):
        page = self.client.get(self.url)
        for text in ("Application for UX Designer", "position of UX Designer at Acme", "My skills include Figma, which your advert mentions", "Add boss@acme.com", "Not written yet", 'value="jobs@acme.com"'):
            self.assertContains(page, text)
        self.assertNotContains(page, "Excel")
        self.written()
        self.assertContains(self.client.get(self.url), 'value="Hello"')

    def test_address_is_asked_for_when_the_advert_has_none(self):
        Vacancy.objects.update(apply_email="", description="Apply now")
        self.assertContains(self.client.get(self.url), "give an email address")
        for bad, says in (("", "Enter the email address"), ("jobs@acme", "complete email address"), ("a@b.com\nBcc: c@d.com", "complete email address")):
            r = self.review(to=bad, body="My words")
            self.assertContains(r, says)
            self.assertContains(r, "My words")
        self.assertFalse(SentEmail.objects.exists())
        self.assertContains(self.review(to="hr@acme.com"), "Send to hr@acme.com")
        self.v.refresh_from_db()
        self.assertEqual((self.v.apply_email, self.v.status), ("hr@acme.com", "new"))

    def test_separate_files_in_both_types(self):
        self.written()
        self.review(letter="on")
        self.assertEqual(self.names(), ["Ada Banda CV.pdf", "Ada Banda Cover letter.pdf"])
        self.assertIn("Tailored", text_of(self.data(0))[0])
        self.review(letter="on", format="docx")
        self.assertEqual(self.names(), ["Ada Banda CV.docx", "Ada Banda Cover letter.docx"])
        self.assertIn("My letter", [p.text for p in docx.Document(io.BytesIO(self.data(1))).paragraphs])

    def test_one_document(self):
        self.written()
        for name, data in (("Degree.pdf", pdf("Degree page")), ("ID.jpg", photo()), ("Locked.pdf", pdf("x", encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="a", owner_pw="b")), ("Ref.docx", b"PK")):
            SupportingFile.objects.create(name=name, file=SimpleUploadedFile(name, data))
        keys = [d["key"] for d in apply.supporting()]
        r = self.review(letter="on", pack="one", files=keys)
        self.assertEqual(self.names(), ["Ada Banda Application UX Designer.pdf", "Locked.pdf", "Ref.docx"])
        self.assertContains(r, "Locked.pdf couldn&#x27;t be joined")
        pages = text_of(self.data())
        self.assertEqual(len(pages), 4)
        for page, text in zip(pages, ("My letter", "Tailored", "Degree page")):
            self.assertIn(text, page)
        self.review(letter="on", pack="one", format="docx", files=keys)
        d = docx.Document(io.BytesIO(self.data()))
        self.assertEqual((len(d.inline_shapes), sum(bool(p.paragraph_format.page_break_before) for p in d.paragraphs)), (2, 3))

    def test_files_are_kept_for_next_time_and_can_be_removed(self):
        r = self.client.post(self.url, {"to": "", "subject": "Keep me", "body": "B", "add": "1", "uploads": [SimpleUploadedFile("ID.jpg", photo()), SimpleUploadedFile("bad.exe", b"x")]})
        for text in ("Keep me", "ID.jpg", "isn&#x27;t supported"):
            self.assertContains(r, text)
        f = SupportingFile.objects.get()
        self.assertContains(r, f'value="s{f.pk}" checked')
        self.review(files=[f"s{f.pk}"])
        self.client.post(self.url, {"remove": f"s{f.pk}", "subject": "S", "body": "B"})
        self.assertFalse(SupportingFile.objects.exists())
        self.assertEqual(self.names(), ["Ada Banda CV.pdf", "ID.jpg"])  # The reviewed copy stays.
        self.assertTrue(self.data(1).startswith(b"\xff\xd8"))

    def test_too_large(self):
        SupportingFile.objects.create(name="big.pdf", file=SimpleUploadedFile("big.pdf", b"0" * (18 * 1024 * 1024)))
        self.assertContains(self.review(files=[apply.supporting()[0]["key"]]), "Leave some out")

    def test_warnings(self):
        self.assertContains(self.review(body="See my cover letter"), "none is attached")
        r = self.client.post(self.url, {"to": "a@b.com", "subject": "S", "body": "B", "review": "1"}, follow=True)
        self.assertContains(r, "Nothing is attached")

    def test_send_once(self):
        r = self.review(to="jobs@acme.com, boss@acme.com", subject="Hi\r\nBcc: x@y.com")
        url = r.redirect_chain[-1][0]
        with patch.object(mailbox.smtplib, "SMTP_SSL") as smtp:
            smtp.return_value.send_message.return_value = {"boss@acme.com": (550, b"no")}
            self.client.get(url)
            smtp.assert_not_called()  # Looking at the review never sends.
            r = self.client.post(url, follow=True)
            self.client.post(url)
            smtp.return_value.send_message.assert_called_once()
            sent = smtp.return_value.send_message.call_args.args[0]
        self.assertEqual((sent["To"], sent["From"], sent["Bcc"]), ("jobs@acme.com, boss@acme.com", "Ada Banda <me@gmail.com>", None))
        part = next(sent.iter_attachments())
        self.assertEqual((part.get_filename(), part.get_content_type()), ("Ada Banda CV.pdf", "application/pdf"))
        self.assertTrue(part.get_content().startswith(b"%PDF"))
        for text in ("were refused: boss@acme.com", "What you sent"):
            self.assertContains(r, text)
        self.v.refresh_from_db()
        self.assertEqual((self.v.status, self.v.apply_email, bool(self.v.applied_at)), ("applied", "jobs@acme.com", True))
        self.assertContains(self.client.get(self.url), "You already sent an application")

    def test_failures_are_told_apart(self):
        for problem, status, says in ((smtplib.SMTPRecipientsRefused({}), "failed", "address was refused"), (smtplib.SMTPDataError(552, b"Too big"), "failed", "552 Too big"),
                                      (TimeoutError(), "unsure", "May not have been sent")):
            url = self.review().redirect_chain[-1][0]
            with patch.object(mailbox.smtplib, "SMTP_SSL") as smtp:
                smtp.return_value.send_message.side_effect = problem
                self.assertContains(self.client.post(url, follow=True), says)
            self.assertEqual(SentEmail.objects.get().status, status)
            self.v.refresh_from_db()
            self.assertEqual((self.v.status, self.v.applied_at), ("new", None))

    def test_without_a_mailbox(self):
        Preferences.objects.update(mail_address="")
        r = self.review()
        self.assertContains(r, "Mark as applied")
        self.assertContains(r, "mailto:jobs@acme.com?subject=S")
        with patch.object(mailbox.smtplib, "SMTP_SSL") as smtp:
            self.client.post(r.redirect_chain[-1][0])
            smtp.assert_not_called()

    def paper(self, kind, name="scan.jpg", issuer="", data=None):
        return SupportingFile.objects.create(name=name, kind=kind, issuer=issuer, file=SimpleUploadedFile(name, data or photo()))

    def test_reads_what_an_advert_asks_for(self):
        for text, want in (
                ("Submit your application letters together with a Curriculum Vitae (CV), National ID, and copies of relevant certificates.", ["National ID", "Certificates"]),
                ("Applicants must submit the following:\n- CV\n- Certified copies of MSCE and Diploma\n- Academic transcripts\n- Two reference letters\n\nDuties\n- Issue ID cards", ["MSCE / O-Level", "Diploma", "Academic transcript", "Reference letter"]),
                ("Send your CV and a copy of your National ID or passport.", ["National ID or passport"]),
                ("Attach a certified copy of your degree and a passport-size photo.", ["Passport-size photo", "Degree"]),
                ("Share your portfolio.", ["Portfolio or work samples"]),
                ("Candidates with a degree in IT should send their CV quoting the job ID.", []),
                ("Integrate with the National ID system. A diploma and driving licence are an advantage. CCNA certificates help.", []),
                ("Do not attach certificates. Only shortlisted candidates will submit their National ID.", []),
                ("I already have the testimonials and pricing ready to provide. The website should include a Portfolio page.", []),
                ("", [])):
            self.assertEqual([a[0] for a in apply.asked_for(Vacancy(description=text))], want, text)

    def test_attaches_what_the_advert_asks_for(self):
        Vacancy.objects.update(description="Submit your CV, National ID or passport, certificates and police clearance.")
        ids = {k: self.paper(k, issuer=i).pk for k, i in (("id", "NRB"), ("passport", ""), ("diploma", "Lake University"), ("reference", ""))}
        r = self.client.get(self.url)
        self.assertEqual(r.context["choice"]["files"], [f"s{ids['id']}", f"s{ids['diploma']}"])
        self.assertEqual(r.context["missing"], ["Police clearance"])
        r = self.review(files=r.context["choice"]["files"])
        self.assertEqual(self.names(), ["Ada Banda CV.pdf", "Ada Banda National ID.jpg", "Ada Banda Diploma Lake University.jpg"])
        self.assertContains(r, "aren&#x27;t attached: Police clearance.")
        self.assertContains(self.review(files=[f"s{ids['id']}"]), "Police clearance, Certificates.")
        # Added after the draft was reviewed: ticked too. Nothing is ticked for a suspicious employer.
        new = self.paper("police")
        self.assertIn(f"s{new.pk}", self.client.get(self.url).context["choice"]["files"])
        SentEmail.objects.all().delete()
        Vacancy.objects.update(employer_brief={"found": True, "cautions": ["Asks for a fee."]})
        self.assertEqual(self.client.get(self.url).context["choice"]["files"], [])

    def test_a_transcript_stands_in_for_a_certificate(self):
        Vacancy.objects.update(description="Submit your CV and copies of certificates.")
        ticked = lambda: self.client.get(self.url).context
        waiting = self.paper("transcript", issuer="Lake University")
        self.assertEqual((ticked()["choice"]["files"], ticked()["missing"]), ([f"s{waiting.pk}"], []))
        self.paper("transcript", issuer="Hill College")
        other = self.paper("diploma", issuer="Hill College")
        self.assertEqual(set(ticked()["choice"]["files"]), {f"s{waiting.pk}", f"s{other.pk}"})

    def test_papers_on_the_profile(self):
        up = lambda **d: self.client.post("/profile/papers", {"uploads": SimpleUploadedFile("scan.jpg", photo())} | d, follow=True)
        self.assertContains(up(kind="nonsense"), "Choose the type")
        self.assertFalse(SupportingFile.objects.exists())
        r = up(kind="msce", issuer="  MANEB ")
        self.assertContains(r, "MSCE / O-Level, MANEB")
        f = SupportingFile.objects.get()
        text = roles.profile_text(Profile.load())
        self.assertIn("MANEB", text)
        self.assertNotIn("scan.jpg", text)
        r = self.client.get(f"/profile/papers/{f.pk}")
        self.assertTrue(b"".join(r.streaming_content).startswith(b"\xff\xd8"))
        r.close()
        self.client.post(f"/profile/papers/{f.pk}")
        self.assertFalse(SupportingFile.objects.exists())

    def test_employer_is_checked_once_when_quick_apply_opens(self):
        Vacancy.objects.update(employer_brief={})
        for _ in range(2):
            self.assertContains(self.client.get(self.url), "Checking the employer")
        task = Task.objects.get(kind="employer")
        with patch.object(roles, "research", return_value={"found": True, "about": "x", "cautions": ["Asks for a fee."], "notes": []}) as research:
            self.assertEqual(pipeline.run(task), (True, "1 warning sign"))
            pipeline.run(task)
            research.assert_called_once()
        Task.objects.update(status="done")
        self.assertContains(self.client.get(f"/vacancy/{self.v.pk}/employer"), "Asks for a fee.")
        # Changing who the employer is starts over; a failure waits for the button.
        self.client.post(f"/vacancy/{self.v.pk}/details", {"title": "UX Designer", "company": "Other"})
        self.v.refresh_from_db()
        self.assertEqual(self.v.employer_brief, {})
        Task.objects.update(status="failed", message="No internet.")
        self.assertContains(self.client.get(self.url), "No internet.")
        self.assertEqual(Task.objects.filter(status="queued").count(), 0)
        self.client.post(f"/vacancy/{self.v.pk}/employer", HTTP_X_IN_PLACE="1")
        self.assertEqual(Task.objects.filter(status="queued").count(), 1)

    def test_sending_past_a_warning_takes_a_tick(self):
        url = self.review().redirect_chain[-1][0]
        with patch.object(mailbox.smtplib, "SMTP_SSL") as smtp:
            smtp.return_value.send_message.return_value = {}
            for brief, sure in (({}, ""), ({}, "warning"), ({"found": True, "cautions": ["Fee."]}, ""), ({"found": True, "cautions": ["Fee."]}, "checking")):
                Vacancy.objects.update(employer_brief=brief)
                self.assertContains(self.client.post(url, {"sure": sure}, follow=True), "Nothing was sent")
            smtp.assert_not_called()
            self.client.post(url, {"sure": "warning"})
            smtp.return_value.send_message.assert_called_once()

    def test_free_mail_addresses_are_pointed_out(self):
        self.assertContains(self.review(to="acme.jobs@gmail.com"), "free email account")
        self.assertNotContains(self.review(), "free email account")
