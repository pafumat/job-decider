"""Tests for tailored resumes. They need no model and touch no real data."""
import datetime as dt
import hashlib
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

os.environ.setdefault("JOB_DECIDER_DATA", tempfile.mkdtemp())
sys.path.insert(0, str(Path(__file__).parent.parent))

import docx  # noqa: E402
from docx.shared import Pt, RGBColor  # noqa: E402

import jobs  # noqa: E402
import profiles  # noqa: E402
import tailor  # noqa: E402

CONFIG = profiles.load_config()
CONFIG["decider"] = {"backend": "ollama", "model": "gemma4:latest"}  # the tests fake the model
BULLET = "Built reporting models and improved data quality across multiple business systems."
TYPED_BULLET = "• Wrote SQL queries and automated reporting for the operations teams every week."
SUMMARY = "Data analyst with five years of experience in reporting, dashboards and SQL for business teams across several sectors."
SKILLS = "SQL • Tableau • Power BI • Python"


def make_resume(path):
    document = docx.Document()
    # Arial ships with macOS; the default Calibri only comes with Microsoft Word, which CI lacks
    document.styles["Normal"].font.name = "Arial"
    document.add_paragraph("Summary")
    document.add_paragraph(SUMMARY)
    document.add_paragraph("Work Experience")
    document.add_paragraph("Example Company | 2020 – 2024")
    bullet = document.add_paragraph(style="List Bullet")
    run = bullet.add_run(BULLET)
    run.font.size = Pt(9.5)
    run.font.color.rgb = RGBColor(0x12, 0x34, 0x56)
    document.add_paragraph(TYPED_BULLET)
    document.add_paragraph("Core Competencies")
    document.add_paragraph(SKILLS)
    document.add_paragraph("Education")
    document.add_paragraph("B.Sc. Economics, with a long description of the degree that must never change at all")
    document.save(path)


class FakeModel:
    def __init__(self, keywords, rewritten, covered=()):
        self.keywords, self.rewritten, self.covered = keywords, rewritten, covered

    def __call__(self, state, questions, backend, model):
        answers = {}
        for name, question in questions.items():
            if name == "keywords":
                answers[name] = self.keywords
            elif name == "duties":
                answers[name] = []
            elif name == "rewritten":
                answers[name] = [self.rewritten(state)]
            elif name.startswith("keyword_"):
                answers[name] = any(word in question["instructions"] for word in self.covered)
            elif name.startswith("item_"):
                answers[name] = next(key for key, text in question["options"].items() if text == BULLET[:220])
        return answers


class Tailoring(unittest.TestCase):
    def setUp(self):
        self.slug, self.profile = profiles.create({"name": "Tailor Test", "summary": "Knows data governance.", "skills": "SQL, Looker"})
        self.source = profiles.resumes_dir(self.slug) / "resume.docx"
        make_resume(self.source)
        self.job = {
            "id": "job1", "text": "A post asking for things. " * 20, "best_resume": "resume.docx",
            "title": "Analyst", "company": "Acme", "post_language": "en", "tips": [],
        }
        self.original_decide = tailor.decide

    def tearDown(self):
        tailor.decide = self.original_decide

    def run_with(self, keywords, rewritten=lambda state: BULLET, covered=()):
        tailor.decide = FakeModel(keywords, rewritten, covered)
        return tailor.generate(self.job, self.profile, self.slug, CONFIG)

    def output(self, result):
        return profiles.profile_dir(self.slug) / "generated" / "job1" / result["name"]

    def good_rewrite(self, state):
        return "Built reporting models and improved data governance across multiple business systems."

    def test_only_the_words_change(self):
        before = hashlib.sha1(self.source.read_bytes()).hexdigest()
        result = self.run_with(["data governance"], self.good_rewrite)
        self.assertEqual(hashlib.sha1(self.source.read_bytes()).hexdigest(), before, "the original must not change")
        self.assertEqual(tailor.format_differences(self.source, self.output(result)), [])
        with zipfile.ZipFile(self.source) as one, zipfile.ZipFile(self.output(result)) as two:
            for name in one.namelist():
                if name != tailor.DOCUMENT:
                    self.assertEqual(one.read(name), two.read(name), name)
        copy = docx.Document(self.output(result))
        run = copy.paragraphs[4].runs[0]
        self.assertEqual((run.font.size, run.font.color.rgb), (Pt(9.5), RGBColor(0x12, 0x34, 0x56)))
        self.assertIn("data governance", copy.paragraphs[4].text)
        self.assertEqual(result["added"], ["data governance"])

    def test_a_tool_the_person_doesnt_have_is_listed_not_added(self):
        result = self.run_with(["Snowflake"], lambda state: BULLET.replace("data quality", "Snowflake data quality"))
        self.assertEqual(result["not_on_file"], ["Snowflake"])
        self.assertEqual(result["changes"], [])
        self.assertNotIn("Snowflake", "\n".join(p.text for p in docx.Document(self.output(result)).paragraphs))

    def test_a_tool_they_have_goes_in_skills_not_a_bullet(self):
        result = self.run_with(["Looker"], lambda state: BULLET.replace("data quality", "Looker data quality"))
        paragraphs = [p.text for p in docx.Document(self.output(result)).paragraphs]
        self.assertEqual(paragraphs[4], BULLET)
        self.assertEqual(paragraphs[7], f"{SKILLS} • Looker")
        self.assertEqual(result["added"], ["Looker"])

    def test_what_the_resume_already_says_isnt_added_again(self):
        result = self.run_with(["Looker"], covered=["Looker"])
        self.assertEqual(result["added"], [])
        self.assertEqual(result["changes"], [])

    def test_locked_parts_never_change(self):
        result = self.run_with(["data governance"], self.good_rewrite)
        before = [p.text for p in docx.Document(self.source).paragraphs]
        after = [p.text for p in docx.Document(self.output(result)).paragraphs]
        for index in (0, 2, 3, 6, 8, 9):
            self.assertEqual(before[index], after[index])

    def test_rewrites_cant_drop_facts_or_slip_in_what_they_lack(self):
        self.assertEqual(tailor.dropped_actions("Built and maintained dashboards", "Built dashboards"), ["maintained"])
        unsafe = lambda old, new, lacking=(): not tailor.rewrite_is_safe(old, new, "bullet", "", [], list(lacking), "", [])
        self.assertTrue(unsafe("Structured data in BigQuery for teams.", "Structured data in BigQuery for a modern data platform.", ["Modern data platforms"]))
        self.assertTrue(unsafe("• Contribué à la structuration des données dans BigQuery.", "• Contribué à la structuration des données dans BigQuery pour une plateforme de données moderne.", ["Plateformes de données modernes"]))
        self.assertTrue(unsafe("Built reporting for analysts across teams.", "My work built reporting for analysts across teams."))
        self.assertTrue(unsafe("Reduced failures by 40% across sites.", "Reduced failures across sites."))
        self.assertTrue(tailor.only_appended("Developed reports.", "Developed reports, including data segmentation."))
        self.assertFalse(tailor.keeps_tense("• Automatisé des processus", "• Automatisation des processus", "fr"))
        self.assertFalse(tailor.keeps_tense("Built models", "Building models", "en"))
        self.assertTrue(tailor.keeps_tense("Built models", "Designed models", "en"))

    def test_named_tools_and_acronyms_stay(self):
        old = "Built ETL pipelines, analytical data models, and KPI reporting integrating multiple business data sources."
        new = "Developed KPI reporting and analytical data models for business needs."
        self.assertFalse(tailor.rewrite_is_safe(old, new, "bullet", "", [], [], "", []))
        self.assertFalse(tailor.is_skill("analytics team"))
        self.assertTrue(tailor.is_skill("data governance"))

    def test_phrases_must_match_what_the_bullet_says(self):
        bullet = "Performed SQL analyses to identify trends and define KPIs for an investment decision"
        self.assertNotIn("Analyze revenue performance and risk", tailor.phrases_for(bullet, "", ["Analyze revenue performance and risk"]))
        self.assertIn("define KPIs for growth", tailor.phrases_for(bullet, "", ["define KPIs for growth"]))

    def test_invented_numbers_and_rewording_are_rejected(self):
        safe = lambda new: tailor.rewrite_is_safe(BULLET, new, "bullet", "sql looker", [], [])
        self.assertFalse(safe("Built reporting models and improved data quality by 40% across multiple business systems."))
        self.assertFalse(safe("Built reporting models with Snowflake and improved data quality across multiple systems."))
        self.assertFalse(safe("Completely different sentence about something else entirely, not related."))
        self.assertFalse(tailor.adds_something(BULLET, "Created reporting models and improved data quality across many business systems.", ["data governance"]))
        self.assertTrue(tailor.adds_something(BULLET, "Built reporting models and improved data governance across systems.", ["data governance"]))

    def test_a_change_that_would_add_a_line_is_dropped(self):
        long = "Built reporting models and improved data governance " + "across multiple business systems " * 12
        result = self.run_with(["data governance"], lambda state: long)
        self.assertEqual(docx.Document(self.output(result)).paragraphs[4].text, BULLET)

    def test_a_typed_bullet_keeps_its_bullet(self):
        tailor.decide = FakeModel([], lambda state: "- Wrote SQL queries for operations")
        self.assertTrue(tailor.rewrite(TYPED_BULLET, "bullet", ["x"], "en", "Analyst", CONFIG)[0].startswith("• Wrote"))

    def test_a_pdf_resume_uses_the_closest_word_version(self):
        (profiles.resumes_dir(self.slug) / "other.pdf").write_bytes(b"%PDF-1.4")
        self.job["best_resume"] = "other.pdf"
        result = self.run_with([])
        self.assertEqual((result["based_on"], result["replaced"]), ("resume.docx", "other.pdf"))

    def test_without_a_word_resume_it_explains_why(self):
        self.source.unlink()
        (profiles.resumes_dir(self.slug) / "only.pdf").write_bytes(b"%PDF-1.4")
        self.job["best_resume"] = "only.pdf"
        with self.assertRaisesRegex(tailor.TailorError, "Word version"):
            self.run_with([])

    def test_the_copy_is_named_after_the_job(self):
        result = self.run_with([])
        self.assertEqual(result["name"], "Tailor Test - Analyst - Acme.docx")

    def test_one_request_with_a_strong_model_goes_through_the_same_checks(self):
        strong = {**CONFIG, "decider": {"backend": "claude", "model": "sonnet"}}
        rounds = []
        tailor.decide = lambda state, questions, backend, model: rounds.append(state) or {
            "keywords": [
                {"keyword": "data governance", "proof": "Knows data governance"},
                {"keyword": "Snowflake", "proof": "Expert in Snowflake"},  # words that are nowhere on file
            ],
            "problems": [], "unproven": [], "leave_out": [],
            "edits": [
                {"index": 4, "text": "Built reporting models and improved data governance across multiple business systems."},
                {"index": 1, "text": "Data analyst with Snowflake experience in reporting, dashboards and SQL for business teams."},
            ],
        }
        result = tailor.generate(self.job, self.profile, self.slug, strong)
        texts = [change["after"] for change in result["changes"]]
        self.assertTrue(any("data governance" in text for text in texts))
        self.assertFalse(any("Snowflake" in text for text in texts))
        self.assertEqual(result["not_on_file"], ["Snowflake"])
        self.assertEqual(result["proof"], {"data governance": "Knows data governance"})
        self.assertEqual((result["matched_before"], result["matched_after"], result["keywords"]), (0, 1, 2))
        self.assertTrue(any("Problem: it claims 'Snowflake'" in state for state in rounds), "it gets one chance to fix it")
        self.job["generated"] = result
        tailor.generate(self.job, self.profile, self.slug, strong)
        self.assertEqual(self.job["generated"]["keyword_list"]["words"], ["data governance", "Snowflake"])

    def test_making_it_again_keeps_the_same_keywords(self):
        tailor.decide = lambda *args: {"keywords": [{"keyword": "Tableau", "proof": "Tableau"}, {"keyword": "New one", "proof": ""}]}
        strong = {**CONFIG, "decider": {"backend": "claude", "model": "sonnet"}}
        found = tailor.match_keywords("post", "Uses Tableau and Jira", "en", strong, ["Tableau", "Jira", "Databricks"])
        self.assertEqual(found, {"Tableau": "Tableau", "Jira": "Jira", "Databricks": ""})

    def test_wording_the_fact_check_rejects_is_never_used(self):
        strong = {**CONFIG, "decider": {"backend": "claude", "model": "sonnet"}}
        bigger = "Led reporting models and improved data quality across every global business system."
        tailor.decide = lambda state, questions, backend, model: {
            "keywords": [], "leave_out": [], "edits": [{"index": 4, "text": bigger}],
            "unproven": [], "problems": [{"index": 4, "text": "'Led' and 'every global' go beyond 'Built' and 'multiple'"}],
        }
        self.assertEqual(tailor.generate(self.job, self.profile, self.slug, strong)["changes"], [])

    def test_a_keyword_the_fact_check_rejects_stays_off_the_whole_resume(self):
        strong = {**CONFIG, "decider": {"backend": "claude", "model": "sonnet"}}
        tailor.decide = lambda state, questions, backend, model: {
            "keywords": [{"keyword": "data strategy", "proof": "Knows data governance"}],
            "edits": [{"index": 4, "text": "Built reporting models and improved data strategy across multiple business systems."}],
            "problems": [], "unproven": ["data strategy"], "leave_out": [],
        }
        result = tailor.generate(self.job, self.profile, self.slug, strong)
        self.assertEqual((result["changes"], result["added"], result["not_on_file"]), ([], [], ["data strategy"]))

    def test_if_claude_stops_answering_the_local_steps_are_used_and_it_says_so(self):
        strong = {**CONFIG, "decider": {
            "backend": "claude", "model": "sonnet", "fallback_backend": "ollama", "fallback_model": "gemma4:latest",
        }}
        local = FakeModel(["data governance"], self.good_rewrite)

        def failing(state, questions, backend, model):
            if backend == "claude":
                tailor.model_status.fell_back = True
                return {"keywords": [], "edits": [], "problems": [], "unproven": [], "leave_out": []}
            return local(state, questions, backend, model)

        tailor.decide = failing
        result = tailor.generate(self.job, self.profile, self.slug, strong)
        self.assertTrue(result["local_model"])
        self.assertEqual(result["added"], ["data governance"])

    def test_facts_only_come_from_the_same_job(self):
        resumes = {"fr.pdf": {"text": (
            "Expérience\nExample Company | 2020 – 2024\nAnalyste | Lyon\n• Conçu des agents IA.\n"
            "Other Company\nAnalyste | 2018 – 2020\n• Géré Snowflake.\nFormation\nMaster"
        )}}
        self.assertEqual(
            tailor.same_job_elsewhere(["Example Company | 2020 – 2024"], resumes), ["• Conçu des agents IA."]
        )
        self.assertEqual(tailor.same_job_elsewhere(["Example Company | 2021 – 2024"], resumes), [])  # another period
        self.assertEqual(tailor.same_job_elsewhere(["Analyste"], resumes), [])  # no date to compare

    def test_a_job_the_person_wants_isnt_experience(self):
        self.profile["roles"] = "Quantum chemist"
        self.assertNotIn("quantum chemist", tailor.evidence_for(self.profile, self.slug))

    def test_numbers_must_come_from_the_same_job(self):
        new = "Built reporting models and improved data quality by 40 % across multiple business systems."
        self.assertIn("40", tailor.problem_with(BULLET, new, "", [], "Built models"))
        self.assertIsNone(tailor.problem_with(BULLET, new, "", [], "Réduit les erreurs de 40%"))

    def test_a_full_skills_list_makes_room_but_keeps_tools(self):
        text = "Business Transformation • Retail Sector Exposure • BigQuery • Power BI"
        fits = lambda new: len(new) <= len(text)
        swap = lambda spare, keywords=("RAG",): tailor.swap_into_skills(text, ["RAG"], fits, spare, keywords)
        self.assertEqual(swap(["Retail Sector Exposure"]), "Business Transformation • BigQuery • Power BI • RAG")
        self.assertEqual(swap(["Business Transformation"]), "Retail Sector Exposure • BigQuery • Power BI • RAG")
        self.assertEqual(swap(["Power BI", "BigQuery", "Something not listed"]), text)
        self.assertEqual(swap(["Business Transformation"], ["RAG", "business transformation"]), text)

    def test_a_bullet_keeps_its_final_full_stop(self):
        self.assertEqual(tailor.match_ending("Built reports. ", "Wrote reports"), "Wrote reports.")
        self.assertEqual(tailor.match_ending("Built reports", "Wrote reports."), "Wrote reports")

    def test_a_bullet_can_start_with_a_new_verb(self):
        self.assertIsNone(tailor.problem_with("• Built reports.", "• Implemented reports.", "", []))
        self.assertIsNotNone(tailor.problem_with("• Built reports.", "• Built Tableau reports.", "", []))

    def test_the_file_uses_the_full_name_on_the_resume(self):
        document = docx.Document(self.source)
        document.add_paragraph("Tailor Test Surname")
        document.save(self.source)
        self.assertEqual(tailor.full_name("Tailor Test", self.source), "Tailor Test Surname")
        self.assertEqual(tailor.full_name("Someone Else", self.source), "Someone Else")

    def test_generating_again_replaces_the_copy(self):
        self.run_with(["data governance"], self.good_rewrite)
        result = self.run_with([])
        folder = profiles.profile_dir(self.slug) / "generated" / "job1"
        self.assertEqual([path.name for path in folder.iterdir()], [result["name"]])

    def test_files_are_found_only_by_their_recorded_name(self):
        self.job["generated"] = {"name": "../../profile.json"}
        self.assertIsNone(tailor.generated_file(self.slug, self.job))

    def test_applications_record_the_tailored_resume(self):
        job = {**self.job, "generated": {"name": "resume - Acme.docx"}, "posted_on": None, "added_on": "2026-11-02", "url": None}
        jobs.save_decision(self.slug, job)
        jobs.save_outcome(self.slug, "job1", "applied", dt.date(2026, 11, 2))
        rows = jobs.applications(self.slug, dt.date(2026, 11, 2), self.profile, CONFIG)["rows"]
        self.assertEqual(rows[0]["best_resume"], "resume - Acme.docx")


class Measuring(unittest.TestCase):
    def test_keywords(self):
        self.assertTrue(tailor.is_specific("Power BI"))
        self.assertTrue(tailor.is_specific("dbt"))
        self.assertFalse(tailor.is_specific("data governance"))
        self.assertFalse(tailor.contains(tailor.normalize("NoSQL databases"), "SQL"))
        self.assertTrue(tailor.contains(tailor.normalize("Gestion de Données"), "gestion de donnees"))

    def test_an_acronym_must_be_found_not_just_the_other_words(self):
        # "agents" alone must not count as "AI agents"; the AI must be on the resume too
        self.assertFalse(tailor.is_known("insurance agents and sales", "AI agents"))
        self.assertTrue(tailor.is_known("ai tools and agents", "AI agents"))

    def test_words_from_different_places_dont_add_up_to_a_skill(self):
        known = "financial decisions for the transportation budget " + "other words here " * 5 + "improved reporting"
        self.assertFalse(tailor.is_known(known, "financial reporting"))
        self.assertTrue(tailor.is_known("reporting on financial results", "financial reporting"))

    def test_plurals_count_as_the_same_keyword(self):
        self.assertTrue(tailor.mentions("Connected several APIs and dashboards", "API"))
        self.assertTrue(tailor.mentions("Built a dashboard", "dashboards"))
        self.assertFalse(tailor.mentions("NoSQL databases", "SQL"))

    def test_a_longer_text_takes_more_lines(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "r.docx"
            make_resume(path)
            root = tailor.read_document(path)
            page = tailor.Page(path, root)
            paragraph = tailor.body_paragraphs(root)[1]
            lines = page.line_count(paragraph)
            if lines is None:
                self.skipTest("The resume's font isn't on this Mac")
            tailor.set_paragraph_text(paragraph, SUMMARY * 6)
            self.assertGreater(page.line_count(paragraph), lines)


if __name__ == "__main__":
    unittest.main()
