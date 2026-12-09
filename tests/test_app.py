"""Tests that need no model and touch no real data. Run from the project folder:

  .venv/bin/python -m unittest discover -s tests
"""
import base64
import datetime as dt
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

TEMP = tempfile.mkdtemp()
os.environ["JOB_DECIDER_DATA"] = TEMP
sys.path.insert(0, str(Path(__file__).parent.parent))

import app  # noqa: E402
import jobs  # noqa: E402
import profiles  # noqa: E402
from decider import DeciderError  # noqa: E402

TODAY = dt.date(2026, 11, 2)
RESUME = "Jane Example. Registered nurse with six years of pediatric care experience in Lyon hospitals."
POST = "Pediatric nurse wanted in Lyon. " * 10
ON_THE_MAC = True


def fake_decide(state, questions, backend, model):
    answers = {}
    for name, question in questions.items():
        kind = question["type"]
        if kind == "choice":
            answers[name] = next(iter(question["options"]))
        elif kind == "score":
            answers[name] = 4
        elif kind == "bool":
            answers[name] = False
        elif kind == "list":
            answers[name] = ["A point"]
        elif kind == "rows":
            answers[name] = [{"requirement": "Pediatric care", "importance": "must", "shown_by": "six years", "met": "yes"}]
        else:
            answers[name] = "Jane Example" if name == "name" else "Some text"
    return answers


profiles.decide = fake_decide
jobs.decide = fake_decide
CONFIG_FOR_TESTS = profiles.load_config()
CONFIG_FOR_TESTS["decider"] = {"backend": "ollama", "model": "gemma4:latest"}
profiles.load_config = lambda: CONFIG_FOR_TESTS
app.Handler.is_local = lambda self: ON_THE_MAC


def job_fixture(**changes):
    return {
        "id": "abc", "title": "Nurse", "skill_fit": 4, "domain_fit": 4, "seniority": "senior",
        "applicants": "unknown", "posted_on": TODAY.isoformat(), "added_on": TODAY.isoformat(),
        "top_applicant": False, "url": None, "best_resume": "r.txt", "industry": "healthcare", **changes,
    }


def person_fixture(**changes):
    return {
        "name": "Jane", "summary": "", "skills": "", "roles": "Nursing", "languages": "French",
        "level": "senior", "preferred_location": "Switzerland", "notes": [], "dismissed": [],
        "resume_paths": [], "tokens": [], "version": 1, **changes,
    }


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        global ON_THE_MAC
        ON_THE_MAC = True
        app.failed_pins.clear()

    def call(self, path, body=None, token=None, host=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data)
        request.add_header("Host", host or f"127.0.0.1:{app.PORT}")
        if body is not None:
            request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def upload(self, name="resume.txt", text=RESUME):
        return {"filename": name, "content_base64": base64.b64encode(text.encode()).decode()}

    def test_a_resume_is_all_it_takes_to_sign_up(self):
        status, result = self.call("/api/signup", {"files": [self.upload()]})
        self.assertEqual(status, 200)
        status, me = self.call(f"/api/me?profile={result['id']}")
        self.assertEqual(me["name"], "Jane Example")
        self.assertEqual(me["preferred_location"], "Switzerland")
        self.assertEqual(me["resumes"], ["resume.txt"])

    def test_signing_up_from_a_phone_needs_a_pin_and_leaves_nothing_behind_if_not(self):
        global ON_THE_MAC
        ON_THE_MAC = False
        before = len(profiles.list_all())
        status, _ = self.call("/api/signup", {"files": [self.upload()]})
        self.assertEqual(status, 400)
        self.assertEqual(len(profiles.list_all()), before)
        status, result = self.call("/api/signup", {"files": [self.upload()], "pin": "4821"})
        self.assertEqual(status, 200)
        status, _ = self.call(f"/api/me?profile={result['id']}", token=result["token"])
        self.assertEqual(status, 200)

    def test_a_failed_signup_leaves_nothing_behind(self):
        before = len(profiles.list_all())
        def down(*args):
            raise DeciderError("down")
        profiles.decide = down
        try:
            status, _ = self.call("/api/signup", {"files": [self.upload()]})
        finally:
            profiles.decide = fake_decide
        self.assertEqual(status, 503)
        self.assertEqual(len(profiles.list_all()), before)

    def test_wrong_file_types_and_unreadable_files_are_explained(self):
        status, result = self.call("/api/signup", {"files": [self.upload("resume.exe")]})
        self.assertEqual((status, "must be" in result["error"]), (400, True))
        status, result = self.call("/api/signup", {"files": [self.upload("resume.pdf", "not really a pdf")]})
        self.assertEqual((status, "Couldn't read" in result["error"]), (400, True))
        status, result = self.call("/api/signup", {"files": [{"filename": "a.txt", "content_base64": "!!"}]})
        self.assertEqual(status, 400)

    def test_uppercase_file_names_work(self):
        status, _ = self.call("/api/signup", {"files": [self.upload("RESUME.TXT")]})
        self.assertEqual(status, 200)

    def test_pin_and_lockout_from_another_device(self):
        global ON_THE_MAC
        _, created = self.call("/api/signup", {"files": [self.upload()], "pin": "1234"})
        slug = created["id"]
        ON_THE_MAC = False
        self.assertEqual(self.call(f"/api/me?profile={slug}")[0], 401)
        self.assertEqual(self.call(f"/api/me?profile={slug}", token="made-up")[0], 401)
        status, login = self.call("/api/login", {"profile": slug, "pin": "1234"})
        self.assertEqual(status, 200)
        self.assertEqual(self.call(f"/api/me?profile={slug}", token=login["token"])[0], 200)
        for _ in range(5):
            self.assertEqual(self.call("/api/login", {"profile": slug, "pin": "0000"})[0], 403)
        self.assertEqual(self.call("/api/login", {"profile": slug, "pin": "1234"})[0], 429)

    def test_a_profile_without_a_pin_stays_on_the_mac(self):
        global ON_THE_MAC
        _, created = self.call("/api/signup", {"files": [self.upload()]})
        ON_THE_MAC = False
        self.assertEqual(self.call(f"/api/me?profile={created['id']}")[0], 401)
        self.assertEqual(self.call("/api/login", {"profile": created["id"], "pin": ""})[0], 403)

    def test_the_pin_is_never_stored_or_sent_in_plain_text(self):
        _, created = self.call("/api/signup", {"files": [self.upload()], "pin": "7391"})
        stored = (profiles.profile_dir(created["id"]) / "profile.json").read_text()
        self.assertNotIn("7391", stored)
        _, me = self.call(f"/api/me?profile={created['id']}")
        self.assertNotIn("pin_hash", me)
        self.assertNotIn("tokens", me)

    def test_profile_ids_cant_escape_the_data_folder(self):
        for slug in ["../../..", "..%2F..", "a/b", ""]:
            self.assertEqual(self.call(f"/api/me?profile={slug}")[0], 404, slug)
        self.assertEqual(self.call("/api/jobs", {"profile": "../x", "text": POST})[0], 404)

    def test_a_page_left_open_from_the_previous_version_is_told_to_reload(self):
        status, result = self.call("/api/jobs?profile=anyone&pin=")
        self.assertEqual(status, 401)
        self.assertIn("reload", result["error"])
        self.assertNotIn("PIN", result["error"])

    def test_other_websites_are_blocked(self):
        self.assertEqual(self.call("/api/profiles", host="evil.example:8765")[0], 403)
        self.assertEqual(self.call("/api/profiles", host=f"192.168.1.5:{app.PORT}")[0], 200)
        self.assertEqual(self.call("/api/profiles", host=f"my-mac.local:{app.PORT}")[0], 200)

    def test_bad_requests_get_clear_errors(self):
        _, created = self.call("/api/signup", {"files": [self.upload()]})
        slug = created["id"]
        self.assertEqual(self.call("/api/jobs", {"profile": slug, "text": "short"})[0], 400)
        self.assertEqual(self.call("/api/jobs", {"profile": slug, "text": POST, "days_ago": "x"})[0], 400)
        self.assertEqual(self.call("/api/status", {"profile": slug, "id": "none", "status": "applied"})[0], 400)
        self.assertEqual(self.call("/api/nothing", {})[0], 404)

    def test_the_whole_journey(self):
        _, created = self.call("/api/signup", {"files": [self.upload()]})
        slug = created["id"]
        status, job = self.call("/api/jobs", {"profile": slug, "text": POST, "days_ago": 2, "applicants": 12, "url": "https://www.linkedin.com/jobs/view/123/?trk=x"})
        self.assertEqual(status, 200)
        self.assertEqual(job["url"], "https://www.linkedin.com/jobs/view/123/")
        self.assertEqual(job["applicants"], "under_25")
        self.assertNotIn("text", job)
        self.assertTrue(job["factors"])
        self.assertTrue(self.call("/api/jobs", {"profile": slug, "text": POST})[1]["already_added"])

        _, groups = self.call(f"/api/jobs?profile={slug}")
        self.assertEqual(sum(len(rows) for rows in groups.values()), 1)
        self.call("/api/status", {"profile": slug, "id": job["id"], "status": "applied"})
        _, groups = self.call(f"/api/jobs?profile={slug}")
        self.assertEqual(sum(len(rows) for rows in groups.values()), 0)
        _, tracked = self.call(f"/api/applications?profile={slug}")
        self.assertEqual((tracked["total"], tracked["this_week"]), (1, 1))

        self.call("/api/status", {"profile": slug, "id": job["id"], "status": "interview"})
        _, tracked = self.call(f"/api/applications?profile={slug}")
        self.assertEqual(tracked["interviews"], 1)
        self.assertEqual(tracked["rows"][0]["status"], "interview")
        self.assertEqual(tracked["rows"][0]["applied_on"], dt.date.today().isoformat())

        self.call("/api/status", {"profile": slug, "id": job["id"], "status": "active"})
        _, groups = self.call(f"/api/jobs?profile={slug}")
        self.assertEqual(sum(len(rows) for rows in groups.values()), 1)

    def test_a_comment_becomes_part_of_the_profile_and_marks_grades_stale(self):
        _, created = self.call("/api/signup", {"files": [self.upload()]})
        slug = created["id"]
        _, job = self.call("/api/jobs", {"profile": slug, "text": POST + " comment"})
        self.assertFalse(job["stale"])
        _, result = self.call("/api/feedback", {"profile": slug, "id": job["id"], "direction": "too_high", "comment": "No night shifts"})
        self.assertEqual(len(result["learned"]), 1)
        _, me = self.call(f"/api/me?profile={slug}")
        self.assertEqual(len(me["notes"]), 1)
        _, groups = self.call(f"/api/jobs?profile={slug}")
        stale = [j for rows in groups.values() for j in rows if j["id"] == job["id"]][0]
        self.assertTrue(stale["stale"])
        status, fresh = self.call("/api/regrade", {"profile": slug, "id": job["id"]})
        self.assertEqual(status, 200)
        self.assertFalse(fresh["stale"])

    def test_keeping_at_least_one_resume(self):
        _, created = self.call("/api/signup", {"files": [self.upload()]})
        slug = created["id"]
        self.assertEqual(self.call("/api/resumes/remove", {"profile": slug, "name": "resume.txt"})[0], 400)
        self.call("/api/resumes", {"profile": slug, "files": [self.upload("second.txt")]})
        status, me = self.call("/api/resumes/remove", {"profile": slug, "name": "resume.txt"})
        self.assertEqual((status, me["resumes"]), (200, ["second.txt"]))

    def test_changing_resumes_marks_grades_out_of_date(self):
        _, created = self.call("/api/signup", {"files": [self.upload()]})
        slug = created["id"]
        self.call("/api/jobs", {"profile": slug, "text": POST + " resumes"})
        stale = lambda: [j["stale"] for rows in self.call(f"/api/jobs?profile={slug}")[1].values() for j in rows]
        self.assertEqual(stale(), [False])
        self.call("/api/resumes", {"profile": slug, "files": [self.upload("second.txt")]})
        self.assertEqual(stale(), [True])

    def test_rereading_resumes_keeps_confirmed_skills_and_never_empties_a_field(self):
        person = person_fixture(skills="SQL, Jira, Looker", level="senior")
        profiles.refresh(person, {"summary": "", "skills": "sql, Python", "roles": "", "languages": "", "level": "unclear"})
        self.assertEqual(person["skills"], "SQL, Jira, Looker, Python")
        self.assertEqual((person["languages"], person["roles"], person["level"]), ("French", "Nursing", "senior"))

    def test_a_new_version_replaces_a_resume_with_the_same_name(self):
        slug, person = profiles.create({"name": "Same Name"})
        original = Path(tempfile.mkdtemp()) / "cv.txt"
        original.write_text("The old version of this resume.")
        person["resume_paths"] = [str(original)]
        profiles.save_resume(slug, "cv.txt", b"The new version of this resume.")
        self.assertEqual(profiles.resume_names(person, slug), ["cv.txt"])
        self.assertIn("new version", profiles.read_resume(profiles.resume_paths(person, slug)[0]))
        self.assertTrue(profiles.remove_resume(person, slug, "cv.txt"))
        self.assertEqual(profiles.resume_names(person, slug), [])
        self.assertTrue(original.exists(), "the person's own file must stay")

    def test_nothing_is_cut_off_when_there_are_many_resumes(self):
        resumes = {f"r{n}": {"text": "\n".join(f"Resume {n} line {i} " + "x" * 80 for i in range(42)) + f"\nLast skill {n}"} for n in range(8)}
        background = profiles.background(resumes, ["r3"])
        self.assertTrue(all(f"Last skill {n}" in background for n in range(8)))
        self.assertTrue(background.startswith("[r3]"))

    def test_a_moved_resume_is_reported(self):
        slug, person = profiles.create({"name": "Moved File"})
        person["resume_paths"] = ["/nowhere/gone.docx"]
        self.assertEqual(profiles.public(person, slug)["missing_resumes"], ["gone.docx"])

    def test_changes_made_while_claude_is_working_are_kept(self):
        _, created = self.call("/api/signup", {"files": [self.upload()]})
        slug = created["id"]
        _, job = self.call("/api/jobs", {"profile": slug, "text": POST + " meanwhile"})

        def slow(saved_job, *args):
            self.call("/api/rename", {"profile": slug, "id": job["id"], "title": "Head Nurse", "company": "Clinic"})
            return {"name": "x.docx"}

        original, app.tailor.generate = app.tailor.generate, slow
        try:
            self.call("/api/resume", {"profile": slug, "id": job["id"]})
        finally:
            app.tailor.generate = original
        saved = jobs.load_decisions(slug)[job["id"]]
        self.assertEqual((saved["title"], saved["generated"]["name"]), ("Head Nurse", "x.docx"))

    def test_a_request_that_cant_be_read_doesnt_crash(self):
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as connection:
            connection.sendall(b"GET / NOTHTTP\r\n\r\n")
            self.assertIn(b"400", connection.recv(1000))

    def test_deleting_moves_the_profile_aside(self):
        _, created = self.call("/api/signup", {"files": [self.upload()]})
        self.assertEqual(self.call("/api/profile/delete", {"profile": created["id"]})[0], 200)
        self.assertIsNone(profiles.load(created["id"]))
        self.assertTrue(list((Path(TEMP) / "deleted").glob(f"{created['id']}-*")))


class Grading(unittest.TestCase):
    config = profiles.load_config()

    def score(self, job=None, person=None):
        return jobs.rank(jobs._normalize(job or job_fixture()), self.config, TODAY, person or person_fixture())

    def test_a_job_elsewhere_is_graded_lower_but_not_ruled_out(self):
        here, _ = self.score(job_fixture(location_match="matches"))
        away, reason = self.score(job_fixture(location_match="doesnt_match"))
        self.assertIsNone(reason)
        self.assertLess(away, here)
        self.assertGreater(away, 0)

    def test_seniority_is_relative_to_the_person(self):
        junior = person_fixture(level="junior")
        self.assertLess(self.score(person=junior)[0], self.score(job_fixture(seniority="junior"), junior)[0])
        self.assertLess(self.score(job_fixture(seniority="junior"))[0], self.score()[0])

    def test_hard_rules(self):
        self.assertIn("different kind", self.score(job_fixture(role_match=False))[1])
        self.assertIn("fluent German", self.score(job_fixture(missing_language=True, language_gap="fluent German"))[1])
        self.assertIn("days ago", self.score(job_fixture(posted_on="2026-09-01"))[1])

    def test_the_fit_is_the_share_of_requirements_met(self):
        row = lambda importance, met: {"importance": importance, "met": met}
        self.assertEqual(jobs.skill_fit([row("must", "yes")] * 3), 5)
        self.assertEqual(jobs.skill_fit([row("must", "no")] * 3), 1)
        self.assertEqual(jobs.skill_fit([row("must", "yes"), row("must", "partly"), row("must", "no")]), 3)
        self.assertGreater(jobs.skill_fit([row("must", "yes"), row("nice", "no")]), jobs.skill_fit([row("must", "no"), row("nice", "yes")]))
        self.assertEqual(jobs.skill_fit([]), 3)

    def test_the_grader_sees_every_resume_in_every_language(self):
        seen = []
        original = jobs.decide
        jobs.decide = lambda state, *rest: seen.append(state) or fake_decide(state, *rest)
        resumes = {
            "en.docx": {"text": "The English resume. Managed the team and the budget for the region.", "lang": "en"},
            "fr.pdf": {"text": "Le CV. Conçu des workflows d'agents IA pour les équipes.", "lang": "fr"},
        }
        try:
            job = jobs.evaluate("The role is for you and the team. " * 10, self.config, person_fixture(), resumes, TODAY, title="Senior Nurse")
        finally:
            jobs.decide = original
        self.assertIn("workflows d'agents IA", seen[-1])
        self.assertTrue(all("Job title: Senior Nurse" in seen[position] for position in (0, -1)))
        self.assertEqual((job["skill_fit"], job["role_match"]), (5, True))

    def test_only_clearly_different_work_is_ruled_out(self):
        original = jobs.decide
        try:
            for answer, kept in [("same", True), ("overlaps", True), ("different", False)]:
                jobs.decide = lambda state, questions, *rest: {
                    **fake_decide(state, questions, *rest), **({"role_fit": answer} if "role_fit" in questions else {})
                }
                job = jobs.evaluate(POST, self.config, person_fixture(), {"r": {"text": RESUME, "lang": "en"}}, TODAY)
                self.assertEqual(job["role_match"], kept)
        finally:
            jobs.decide = original

    def test_a_job_without_a_date_still_ages(self):
        fresh = self.score(job_fixture(posted_on=None))[0]
        older = self.score(job_fixture(posted_on=None, added_on="2026-10-20"))[0]
        self.assertLess(older, fresh)
        self.assertIn("Added", self.score(job_fixture(posted_on=None, added_on="2026-09-01"))[1])

    def test_old_grades_are_offered_again_unless_the_job_has_expired(self):
        shown = lambda **changes: jobs.present(job_fixture(text="post", profile_version=1, **changes), self.config, TODAY, person_fixture())
        self.assertTrue(shown()["stale"])
        self.assertFalse(shown(grader_version=jobs.GRADER_VERSION)["stale"])
        self.assertTrue(shown(grader_version=jobs.GRADER_VERSION, local_model=True)["stale"])
        self.assertFalse(shown(posted_on="2026-09-01")["stale"])

    def test_every_job_worth_applying_to_says_apply(self):
        slug, person = profiles.create({"name": "Many Jobs", "level": "senior"})
        for number in range(8):
            jobs.save_decision(slug, job_fixture(id=f"j{number}", skill_fit=5, domain_fit=5))
        groups = jobs.todays_list(self.config, slug, TODAY, person)
        self.assertEqual([len(groups[name]) for name in ("apply", "maybe", "no")], [8, 0, 0])

    def test_dates_in_the_description_arent_the_posting_date(self):
        header = jobs.header("Analyst\nGeneva · 2 days ago · 45 applicants\nAbout the job\nFounded 8 months ago. Join 250 candidates.")
        self.assertEqual(jobs.posted_on(header, TODAY), "2026-10-31")
        self.assertEqual(jobs.applicant_band(header), "under_100")
        self.assertEqual(jobs.header("About the job\nWe raised money 6 months ago."), "")

    def test_preferences_move_the_score(self):
        self.assertLess(self.score(job_fixture(preference_fit=1))[0], self.score(job_fixture(preference_fit=3))[0])
        self.assertGreater(self.score(job_fixture(preference_fit=5))[0], self.score(job_fixture(preference_fit=3))[0])

    def test_older_saved_jobs_still_work(self):
        old = {
            "id": "old", "role_match": True, "location_match": "matches", "missing_language": False,
            "seniority": "senior", "skill_fit": 3, "domain_fit": 4, "best_resume": "x.docx",
            "label": "About the job · A role", "added_on": "2026-11-01", "posted_on": "2026-10-26",
            "applicants": "unknown", "top_applicant": False, "url": None, "post_language": "fr", "why": "",
        }
        shown = jobs.present(old, self.config, TODAY, person_fixture())
        self.assertEqual(shown["fallback_label"], "A role")
        self.assertFalse(shown["can_regrade"])
        self.assertFalse(shown["stale"])

    def test_factors_explain_the_grade(self):
        texts = [f["text"] for f in jobs.factors(jobs._normalize(job_fixture(location_match="doesnt_match", seniority="lead_or_manager")), TODAY, person_fixture(level="junior"))]
        self.assertIn("Outside Switzerland", texts)
        self.assertIn("Above your level", texts)


class Reading(unittest.TestCase):
    def test_applicant_wording(self):
        for text, band in [
            ("Over 100 people clicked apply", "over_100"), ("25 people clicked apply", "under_100"),
            ("100+ applicants", "over_100"), ("Plus de 100 candidatures", "over_100"),
            ("12 applicants", "under_25"), ("Über 100 Bewerbungen", "over_100"), ("no count", "unknown"),
        ]:
            self.assertEqual(jobs.applicant_band(text), band, text)

    def test_dates(self):
        for text, days in [
            ("45 minutes ago", 0), ("3 days ago", 3), ("Reposted 2 weeks ago", 14),
            ("il y a 3 jours", 3), ("vor 3 Tagen", 3), ("vor 2 Wochen", 14),
        ]:
            self.assertEqual(jobs.posted_on(text, TODAY), (TODAY - dt.timedelta(days=days)).isoformat(), text)
        self.assertIsNone(jobs.posted_on("Apply today!", TODAY))

    def test_links(self):
        self.assertEqual(jobs.clean_url("https://www.linkedin.com/jobs/view/42/?x=1"), "https://www.linkedin.com/jobs/view/42/")
        self.assertEqual(jobs.clean_url("https://www.linkedin.com/jobs/search/?currentJobId=42"), "https://www.linkedin.com/jobs/view/42/")
        self.assertIsNone(jobs.clean_url("javascript:alert(1)"))
        self.assertIsNone(jobs.clean_url(None, "Visit https://company.example to learn more"))

    def test_a_post_cant_plant_a_spreadsheet_formula(self):
        self.assertEqual(jobs._safe_cell("=HYPERLINK(1)"), "'=HYPERLINK(1)")
        self.assertEqual(jobs._safe_cell("Nurse"), "Nurse")


class Learning(unittest.TestCase):
    config = profiles.load_config()

    def test_one_choice_isnt_a_habit_but_three_are(self):
        person = person_fixture()
        self.assertEqual(profiles.learn_patterns(person, [("healthcare", "yes")] * 2, self.config), [])
        learned = profiles.learn_patterns(person, [("healthcare", "yes")] * 3, self.config)
        self.assertEqual(learned[0]["text"], "Tends to go for healthcare roles")

    def test_one_interview_is_worth_remembering(self):
        learned = profiles.learn_patterns(person_fixture(), [("healthcare", "interview")], self.config)
        self.assertEqual(learned[0]["text"], "Gets interviews for healthcare roles")

    def test_mixed_signals_teach_nothing(self):
        person = person_fixture()
        signals = [("healthcare", "yes")] * 3 + [("healthcare", "no")]
        self.assertEqual(profiles.learn_patterns(person, signals, self.config), [])

    def test_something_removed_never_comes_back(self):
        person = person_fixture()
        signals = [("healthcare", "yes")] * 3
        note = profiles.learn_patterns(person, signals, self.config)[0]
        self.assertTrue(profiles.remove_note(person, note["id"]))
        self.assertEqual(profiles.learn_patterns(person, signals, self.config), [])
        self.assertEqual(person["notes"], [])

    def test_no_repeats_and_the_count_stays_current(self):
        person = person_fixture()
        profiles.learn_patterns(person, [("healthcare", "no")] * 3, self.config)
        self.assertEqual(profiles.learn_patterns(person, [("healthcare", "no")] * 4, self.config), [])
        self.assertEqual(len(person["notes"]), 1)
        self.assertIn("4", person["notes"][0]["why"])

    def test_passing_on_a_job_the_app_advised_against_isnt_a_signal(self):
        slug, _ = profiles.create({"name": "Signal Test"})
        job = job_fixture(id="s1")
        jobs.save_decision(slug, job)
        jobs.save_outcome(slug, "s1", "skip", TODAY, "no")
        self.assertEqual(jobs.signals(slug), [])
        jobs.save_outcome(slug, "s1", "skip", TODAY, "apply")
        self.assertEqual(jobs.signals(slug), [("healthcare", "no")])


class Upgrading(unittest.TestCase):
    def test_an_older_profile_is_backed_up_and_carried_over(self):
        slug = "older-person"
        folder = profiles.profile_dir(slug)
        (folder / "data").mkdir(parents=True)
        (folder / "resumes").mkdir()
        (folder / "resumes" / "cv.txt").write_text(RESUME)
        (folder / "profile.json").write_text(json.dumps({
            "name": "Older", "pin": "5150", "summary": "Kept", "target_role": "Nursing",
            "target_location": "Lyon", "languages": "French", "resume_paths": [], "created_on": "2026-11-01",
        }))
        job = {"id": "j1", "role_match": True, "location_match": "matches", "missing_language": False}
        (folder / "data" / "decisions.jsonl").write_text(json.dumps(job) + "\n")

        profiles.upgrade_all(profiles.load_config())

        person = profiles.load(slug)
        self.assertEqual((person["summary"], person["roles"], person["preferred_location"]), ("Kept", "Nursing", "Lyon"))
        self.assertNotIn("pin", person)
        self.assertTrue(profiles.check_pin(person, "5150"))
        self.assertEqual(jobs.load_decisions(slug)["j1"]["id"], "j1")
        backups = list((Path(TEMP) / "backups").glob(f"*/{slug}/profile.json"))
        self.assertEqual(len(backups), 1)
        self.assertNotIn("5150", backups[0].read_text())
        profiles.upgrade_all(profiles.load_config())  # a second run changes nothing
        self.assertEqual(len(list((Path(TEMP) / "backups").glob(f"*/{slug}/profile.json"))), 1)


if __name__ == "__main__":
    unittest.main()
