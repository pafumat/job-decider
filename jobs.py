"""Grade a job post for one person, explain the grade, and track their applications."""
import csv
import datetime as dt
import hashlib
import io
import json
import math
import re
from collections import Counter

import profiles
from decider import decide, status as model_status

ACTIVE = "active"
TRACKED = ["applied", "interview", "offer", "rejected"]
STATUSES = TRACKED + ["skip", ACTIVE]
MAX_POST_CHARS = 12000
# Raise this when grading changes, so jobs graded the old way are offered for grading again.
GRADER_VERSION = 2
# A must-have counts twice as much as a nice-to-have. A close equivalent counts half.
REQUIREMENT_WEIGHT = {"must": 2, "nice": 1}
MATCH_VALUE = {"yes": 1, "partly": 0.5, "no": 0}
HEADER_CHARS = 600
HEADER_END = re.compile(r"about the job|à propos de l[’']offre d[’']emploi|info zum job", re.I)
FOLLOW_UP_DAYS = 7
LEVEL_ORDER = ["junior", "mid", "senior", "lead_or_manager"]
INDUSTRIES = {
    "technology": "technology",
    "finance_banking": "finance and banking",
    "insurance": "insurance",
    "life_sciences_pharma": "life sciences and pharma",
    "healthcare": "healthcare",
    "consulting": "consulting",
    "retail_luxury": "retail and luxury",
    "manufacturing": "manufacturing",
    "energy_commodities": "energy and commodities",
    "logistics": "logistics",
    "telecom": "telecom",
    "public_nonprofit": "public sector and nonprofit",
    "education": "education",
    "media_marketing": "media and marketing",
    "other": "other",
}
STOPWORDS = {
    "fr": "le la les des une et pour dans avec vous nous sur est du au nos votre".split(),
    "en": "the and for with you our are will to of in your this that have".split(),
    "de": "der die das und mit für wir sie ist von zu im auf eine ein".split(),
}


# ---------------------------------------------------------------- reading a post

def words(text):
    return re.findall(r"[^\W\d_]+", text.lower())


def language(text):
    counts = Counter(words(text))
    return max(STOPWORDS, key=lambda lang: sum(counts[w] for w in STOPWORDS[lang]))


def similarity(a, b):
    a, b = Counter(words(a)), Counter(words(b))
    dot = sum(a[w] * b[w] for w in a.keys() & b.keys())
    size = math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values()))
    return dot / size if size else 0


def shortlist(post, post_lang, resumes, size=3):
    """Send a resume in the language of the post whenever you have one."""
    wanted = post_lang if post_lang != "de" else "en"
    pool = {n: r for n, r in resumes.items() if r["lang"] == wanted} or resumes
    return sorted(pool, key=lambda n: similarity(post, pool[n]["text"]), reverse=True)[:size]


def header(text):
    """The part LinkedIn shows above the description, which has the date and applicants. The
    description can mention other dates and numbers, such as "founded 6 months ago"."""
    end = HEADER_END.search(text)
    return text[:end.start()] if end else text[:HEADER_CHARS]


def posted_on(text, today):
    """Reads "3 days ago", "il y a 3 jours" or "vor 3 Tagen" from the post."""
    days = {
        "minute": 0, "hour": 0, "day": 1, "week": 7, "month": 30,
        "heure": 0, "jour": 1, "semaine": 7, "mois": 30,
        "minut": 0, "stunde": 0, "tag": 1, "woche": 7, "monat": 30,
    }
    patterns = [
        r"(\d+)\s*(minute|hour|day|week|month)s?\s+ago",
        r"il y a\s+(\d+)\s*(minute|heure|jour|semaine|mois)s?",
        r"vor\s+(\d+)\s*(minut|stunde|tag|woche|monat)(?:en|e|n)?\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return (today - dt.timedelta(days=int(match[1]) * days[match[2].lower()])).isoformat()
    return None


def applicant_band_for(count):
    return "under_25" if count < 25 else "under_100" if count < 100 else "over_100"


def applicant_band(text):
    nouns = r"(?:people clicked apply|applicants?|candidat\w*|personnes ont cliqué|bewerb\w*)"
    if re.search(rf"(?:over|more than|plus de|über|mehr als)\s+100\s+(?:people|{nouns})", text, re.I):
        return "over_100"
    if re.search(rf"100\+\s*{nouns}", text, re.I):
        return "over_100"
    match = re.search(rf"\b(\d+)\s+{nouns}", text, re.I)
    return applicant_band_for(int(match[1])) if match else "unknown"


def fallback_label(text):
    """The first real line of the post, for when the model can't find a job title."""
    skip = {"about the job", "à propos de l’offre d’emploi", "à propos de l'offre d'emploi", "info zum job"}
    for line in text.splitlines():
        line = line.strip()
        if line and line.lower() not in skip:
            return line[:80]
    return "Untitled post"


PLACEHOLDERS = {"", "empty", "none", "n/a", "na", "unknown", "not stated", "not specified", "null", "-"}


def clean_name(value):
    """A job title or company, or an empty string for the placeholders a model sometimes writes."""
    text = " ".join(str(value or "").split()).strip(" .:-")[:100]
    lowered = text.lower()
    if lowered in PLACEHOLDERS or re.match(r"^(a|an|our|the)\s+(partner|client|company|leading)\b", lowered):
        return ""
    return text


def clean_url(url, text=""):
    """A short link for LinkedIn jobs. Other links count only if the person gave them."""
    given = url if isinstance(url, str) and re.match(r"https?://", url) else None
    found = re.search(r"https?://\S*linkedin\.com/\S*", text)
    link = given or (found[0] if found else None)
    if link:
        job_id = re.search(r"linkedin\.com/jobs/view/(?:[^/?]*-)?(\d+)|[?&]currentJobId=(\d+)", link)
        if job_id:
            return f"https://www.linkedin.com/jobs/view/{job_id[1] or job_id[2]}/"
    return link


# ---------------------------------------------------------------- the model's questions

def fact_questions(profile):
    """Answered from the job post alone, so details in the resumes can't confuse them."""
    questions = {
        "title": {
            "type": "text",
            "instructions": "The job title as the post states it, such as 'BI Analyst' or 'Chef de projet data'. "
            "If the post never states one, the job title that best fits the responsibilities described, in the "
            "post's language. Always a job title for one person, never a team, department or company name.",
        },
        "title_stated": {"type": "bool", "instructions": "True if the post itself states the job title."},
        "company": {
            "type": "text",
            "instructions": "The name of the hiring company, wherever the post mentions it. If a recruiter posts "
            "for an unnamed client, the recruiter's name. Empty if no company is named.",
        },
        "location": {"type": "text", "instructions": "The job's location as written. Empty if not stated."},
        "industry": {
            "type": "choice",
            "instructions": "The hiring company's main industry.",
            "options": {key: name for key, name in INDUSTRIES.items()},
        },
        "seniority": {
            "type": "choice",
            "instructions": "What is the level of the role?",
            "options": {
                "junior": "Entry level, graduate, or up to 2 years of experience.",
                "mid": "About 3 to 5 years of experience.",
                "senior": "Senior title or more than 5 years of experience.",
                "lead_or_manager": "Leads a team or a function.",
                "unclear": "The post does not say.",
            },
        },
        "work_mode": {
            "type": "choice",
            "instructions": "How is the work organized?",
            "options": {
                "on_site": "Based at the workplace.", "hybrid": "Partly remote.",
                "remote": "Fully remote.", "unclear": "The post does not say.",
            },
        },
        "contract": {
            "type": "choice",
            "instructions": "What type of contract is it?",
            "options": {
                "permanent": "Permanent.", "fixed_term": "Fixed-term or temporary.",
                "internship": "Internship, apprenticeship or graduate program.",
                "freelance": "Freelance or contractor.", "unclear": "The post does not say.",
            },
        },
    }
    if profile["roles"]:
        # A middle answer keeps borderline jobs in. Only clearly different work is ruled out.
        questions["role_fit"] = {
            "type": "choice",
            "instructions": f"This person is interested in: {profile['roles']}. Their background: "
            f"{profile['summary']} How does the core work in this post compare?",
            "options": {
                "same": "The same field, counting related job titles.",
                "overlaps": "A neighboring field or a mixed role, where part of the work draws on that field "
                "or on their background.",
                "different": "Clearly different work that doesn't use that expertise, such as data entry for "
                "a data analyst.",
            },
        }
    if profile["preferred_location"]:
        said = "; ".join(note["text"] for note in profile["notes"])
        also = f"Follow anything about location in what they've also said: {said}. " if said else ""
        questions["location_match"] = {
            "type": "choice",
            "instructions": f"This person prefers to work in: {profile['preferred_location']}. {also}"
            "Does this job's location fit that?",
            "options": {
                "matches": "The location fits the preference.",
                "remote_ok": "The job is fully remote and could be done from there.",
                "doesnt_match": "The location is somewhere else.",
                "unclear": "The post doesn't state a location.",
            },
        }
    if profile["languages"]:
        questions["required_languages"] = {
            "type": "list",
            "max": 4,
            "instructions": "Each language this post states as a must-have, in any language of the post, "
            "in English with the level the post states, like 'German C1' or 'French fluent'. When any one of "
            "several is enough, keep them together as one item, like 'German or French fluent'. Leave out any "
            "language described as a plus, and leave this empty if the post requires none.",
        }
    return questions


def language_check(required, profile):
    """A separate question, so nothing else in the post can distract from it."""
    return {
        "missing_language": {
            "type": "bool",
            "instructions": f"This job requires: {', '.join(required)}. This person speaks: "
            f"{profile['languages']}. True if the person lacks one of these. When an item offers a choice, such "
            "as 'German or French', any one of them is enough. A language they don't list is lacking, and so is "
            "a beginner level (A1 or A2) when the job asks for more.",
        },
        "language_gap": {
            "type": "text",
            "instructions": "The required language and level the person lacks, such as 'fluent German'. "
            "Empty if they lack none.",
        },
    }


def fit_questions(profile, resumes, options):
    """Answered from the person's profile and resumes alongside the job post. The code works out
    the skill fit from the list of requirements, so one overall impression can't swing the grade."""
    questions = {
        "requirements": {
            "type": "rows",
            "max": 15,
            "fields": {
                "requirement": None, "importance": list(REQUIREMENT_WEIGHT),
                "shown_by": None, "met": list(MATCH_VALUE),
            },
            "instructions": "Each separate skill, tool, type of experience or qualification the JOB POST asks "
            "for, in English and at most 8 words each, most important first. Leave out spoken languages, "
            "location, work permits, personality traits and the employer's description of itself. Keep "
            "alternatives together, like 'Tableau or Power BI'. importance: 'nice' if the post calls it a plus, "
            "preferred or an advantage, otherwise 'must'. shown_by: the few words in the CANDIDATE's profile or "
            "any of their resumes, in any language, that best show it. Empty if nothing does. met: 'yes' if those "
            "words show it, including in other words; 'partly' if they show a close equivalent or part of it, "
            "like BigQuery when the post asks for Snowflake, or 5 years when it asks for 7; otherwise 'no'.",
        },
        "domain_fit": {
            "type": "score",
            "instructions": "How close are the industry and type of work in the JOB POST to the "
            "CANDIDATE's background?",
            "levels": ["Unrelated.", "Distant.", "Adjacent.", "Close.", "The same."],
        },
        "best_resume": {
            "type": "choice",
            "instructions": "Which of these resumes best matches the JOB POST?",
            "options": {name: f"The resume named {name}." for name in options},
        },
        "summary": {
            "type": "text",
            "instructions": "One or two plain sentences in English, addressed to the candidate as 'you': "
            "how well this job fits their background, naming the role's actual focus. Describe the "
            "fit only. Don't tell them whether to apply.",
        },
        "strengths": {
            "type": "list",
            "max": 3,
            "instructions": "Up to 3 short points in English, each naming a specific requirement in the "
            "JOB POST the candidate meets and how. Leave out anything generic.",
        },
        "gaps": {
            "type": "list",
            "max": 3,
            "instructions": "Up to 3 short points in English, each naming a requirement the JOB POST states "
            "that nothing in the candidate's profile or any of their resumes shows, in any language. Leave out "
            "optional items, minor differences and anything the post doesn't state. An empty list is better "
            "than a weak point.",
        },
        "tips": {
            "type": "list",
            "max": 2,
            "instructions": "Up to 2 short points in English on what to highlight from the candidate's "
            "real experience when applying. Never suggest claiming experience they don't have.",
        },
    }
    if profile["notes"]:
        questions["preference_fit"] = {
            "type": "score",
            "instructions": "How well does this job suit what the candidate told us and what their "
            "choices show, in the list under CANDIDATE?",
            "levels": [
                "Goes clearly against it.", "Goes somewhat against it.",
                "Neutral, or not covered by it.", "Suits it.", "Suits it very well.",
            ],
        }
    return questions


def skill_fit(requirements):
    """The share of the job's requirements the person meets, on the same 1 to 5 scale as before."""
    total = sum(REQUIREMENT_WEIGHT[row["importance"]] for row in requirements)
    if not total:
        return 3  # the post states no requirements, so it says nothing either way
    met = sum(REQUIREMENT_WEIGHT[row["importance"]] * MATCH_VALUE[row["met"]] for row in requirements)
    return round(1 + 4 * met / total, 2)


def evaluate(text, config, profile, resumes, today, url=None, days_ago=None, applicants=None, previous=None,
             title=None, company=None):
    model_status.fell_back = False
    lang = language(text)
    options = shortlist(text, lang, resumes)
    post = text[:MAX_POST_CHARS]
    # What the person typed often says more than the text LinkedIn lets you copy, such as "Senior".
    typed = name_job({}, previous, title, company)
    labels = [f"{label}: {typed[key]}" for label, key in [("Job title", "title"), ("Company", "company")] if typed[key]]
    titled = "\n".join([*labels, post])
    backend, model = config["decider"]["backend"], config["decider"]["model"]
    state = (
        f"CANDIDATE:\n{profiles.describe(profile)}\n\nALL THEIR RESUMES:\n{profiles.background(resumes, options)}"
        f"\n\nJOB POST:\n{titled}"
    )
    answers = decide(titled, fact_questions(profile), backend, model)
    if answers.get("required_languages"):
        check = f"Required: {answers['required_languages']}\nSpoken: {profile['languages']}"
        answers |= decide(check, language_check(answers["required_languages"], profile), backend, model)
    answers |= decide(state, fit_questions(profile, resumes, options), backend, model)
    answers["skill_fit"] = skill_fit(answers["requirements"])
    answers["role_match"] = answers.get("role_fit") != "different"
    answers |= name_job(answers, previous, title, company)
    if previous:
        dates = {"posted_on": previous["posted_on"], "added_on": previous["added_on"]}
        band, link = previous["applicants"], previous.get("url")
    else:
        top = header(text)
        posted = posted_on(top, today) if days_ago is None else (today - dt.timedelta(days=days_ago)).isoformat()
        dates = {"posted_on": posted, "added_on": today.isoformat()}
        band = applicant_band(top) if applicants is None else applicant_band_for(applicants)
        link = clean_url(url, text)
    return {
        **answers,
        **dates,
        "id": hashlib.sha1(text.encode()).hexdigest()[:8],
        "fallback_label": fallback_label(text),
        "post_language": lang,
        "applicants": band,
        "top_applicant": bool(re.search(r"top applicant|meilleur(e)?s? candidat", header(text), re.I)),
        "url": link,
        "text": post,
        "profile_version": profile["version"],
        "grader_version": GRADER_VERSION,
        "local_model": model_status.fell_back,
    }


def name_job(answers, previous=None, title=None, company=None):
    """The job's title and company. What the person typed always wins, then what the post states,
    then the model's best guess at a title, which is marked as a guess."""
    previous = previous or {}
    if clean_name(title):
        named = {"title": clean_name(title), "title_source": "you"}
    elif previous.get("title_source") == "you":
        named = {"title": previous["title"], "title_source": "you"}
    else:
        found = clean_name(answers.get("title"))
        named = {"title": found, "title_source": ("post" if answers.get("title_stated") else "guessed") if found else ""}
    if clean_name(company):
        named |= {"company": clean_name(company), "company_source": "you"}
    elif previous.get("company_source") == "you":
        named |= {"company": previous["company"], "company_source": "you"}
    else:
        named |= {"company": clean_name(answers.get("company")), "company_source": "post"}
    return named


def rename(slug, job, title, company):
    """Sets the title and company the person typed."""
    job.update(name_job({}, None, title, company))
    if not clean_name(title):
        job.update(title="", title_source="")
    if not clean_name(company):
        job.update(company="", company_source="")
    save_decision(slug, job)
    return job


# ---------------------------------------------------------------- scoring

def _normalize(job):
    """Fills in anything older saved jobs don't have, so they keep working."""
    if "summary" not in job:
        job["summary"] = job.get("why", "")
    if "fallback_label" not in job:
        label = job.get("label", "Untitled post")
        job["fallback_label"] = re.sub(r"^About the job · ", "", label)
    for field, default in [
        ("title", ""), ("company", ""), ("title_source", "post"), ("location", ""), ("industry", "other"), ("strengths", []),
        ("gaps", []), ("tips", []), ("work_mode", "unclear"), ("contract", "unclear"),
        ("preference_fit", None), ("language_gap", ""), ("profile_version", 0), ("grader_version", 1),
        ("requirements", []), ("local_model", False),
        ("role_match", True), ("location_match", "unclear"), ("missing_language", False),
    ]:
        job.setdefault(field, default)
    return job


def seniority_gap(job, profile):
    """How far the role's level is from the person's own. Above zero means a stretch."""
    if job["seniority"] not in LEVEL_ORDER or profile["level"] not in LEVEL_ORDER:
        return None
    return LEVEL_ORDER.index(job["seniority"]) - LEVEL_ORDER.index(profile["level"])


def _seniority_key(gap):
    if gap is None:
        return "unclear"
    return {0: "same", 1: "one_above", -1: "one_below"}.get(gap, "far_above" if gap > 0 else "far_below")


def job_age(job, today):
    return (today - dt.date.fromisoformat(job["posted_on"])).days if job["posted_on"] else None


def rank(job, config, today, profile):
    """Turns the model's answers into a score. Returns (score, block reason or None)."""
    rules = config["ranking"]
    age = job_age(job, today)
    waiting = (today - dt.date.fromisoformat(job["added_on"])).days
    if not job["role_match"]:
        return 0, "This is a different kind of work from the roles in your profile"
    if job["missing_language"]:
        return 0, f"Requires {job['language_gap']}" if job["language_gap"] else "Requires a language you don't have"
    if age is not None and age > rules["too_old_days"]:
        return 0, f"Posted {age} days ago, so it has probably been filled"
    if age is None and waiting > rules["too_old_days"]:
        return 0, f"Added {waiting} days ago, so it has probably been filled"

    fit = (rules["skill_weight"] * job["skill_fit"] + rules["domain_weight"] * job["domain_fit"] - 1) / 4
    # Without a posting date, it counts as one half-life old when added, then ages like any other job.
    days = rules["freshness_half_life_days"] + waiting if age is None else age
    freshness = 0.5 ** (days / rules["freshness_half_life_days"])
    share = rules["freshness_share"]
    score = 100 * fit * (1 - share + share * freshness)
    score *= rules["competition"][job["applicants"]]
    score *= rules["seniority_gap"][_seniority_key(seniority_gap(job, profile))]
    if job["location_match"] == "doesnt_match":
        score *= rules["outside_location"]
    if job["preference_fit"] is not None:
        score *= rules["preference"][str(round(job["preference_fit"]))]
    if job["top_applicant"]:
        score *= rules["top_applicant_boost"]
    return round(min(score, 100)), None


def grade_for(score, config):
    bands = config["ranking"]["grades"]
    for letter in ["A", "B", "C", "D"]:
        if score >= bands[letter]:
            return letter
    return "F"


def verdict(job, config, today, profile):
    rules = config["ranking"]
    score, reason = rank(job, config, today, profile)
    grade = grade_for(score, config)
    if reason or score < rules["maybe_threshold"]:
        return "no", score, grade, reason
    return ("apply" if score >= rules["apply_threshold"] else "maybe"), score, grade, None


def factors(job, today, profile):
    """Everything that moved the grade, worked out by the code so it always matches the score."""
    found = []

    def add(effect, text):
        found.append({"effect": effect, "text": text})

    skill = job["skill_fit"]
    effect = "good" if skill >= 3.8 else "bad" if skill < 2.8 else "neutral"
    musts = [row["met"] for row in job["requirements"] if row["importance"] == "must"]
    if musts:
        partly = f", {musts.count('partly')} partly" if "partly" in musts else ""
        add(effect, f"Meets {musts.count('yes')} of {len(musts)} must-haves{partly}")
    else:
        add(effect, f"Skill fit {round(skill)}/5")
    domain = round(job["domain_fit"])
    add("good" if domain >= 4 else "bad" if domain <= 2 else "neutral", f"Industry fit {domain}/5")

    age = job_age(job, today)
    if age is None:
        add("neutral", "Posting date unknown")
    else:
        when = "today" if age == 0 else f"{age} day{'' if age == 1 else 's'} ago"
        add("good" if age <= 3 else "bad" if age >= 10 else "neutral", f"Posted {when}")

    if job["applicants"] != "unknown":
        add(
            {"under_25": "good", "under_100": "neutral", "over_100": "bad"}[job["applicants"]],
            {"under_25": "Under 25 applicants", "under_100": "Under 100 applicants", "over_100": "Over 100 applicants"}[job["applicants"]],
        )

    gap = seniority_gap(job, profile)
    if gap is not None and gap != 0:
        add("bad", "Above your level" if gap > 0 else "Below your level")
    elif gap == 0:
        add("good", "Matches your level")

    place = profile["preferred_location"]
    if job["location_match"] == "doesnt_match":
        add("bad", f"Outside {place}" if place else "Outside your preferred area")
    elif job["location_match"] == "unclear":
        add("neutral", "Location not stated")
    elif job["location_match"] == "remote_ok":
        add("good", "Fully remote")

    if job["preference_fit"] is not None:
        preference = round(job["preference_fit"])
        if preference >= 4:
            add("good", "Suits your preferences")
        elif preference <= 2:
            add("bad", "Goes against your preferences")
    if job["top_applicant"]:
        add("good", "LinkedIn top applicant")
    if job["local_model"]:
        add("neutral", "Claude wasn't available, so the local model graded this. Grade it again later.")
    return found


def present(job, config, today, profile):
    """A saved job, ready to show. The post's full text stays on the server."""
    _normalize(job)
    says, score, grade, reason = verdict(job, config, today, profile)
    outdated = job["profile_version"] < profile["version"] or job["grader_version"] < GRADER_VERSION or job["local_model"]
    age = job_age(job, today)
    expired = age is not None and age > config["ranking"]["too_old_days"]  # grading it again can't change the answer
    shown = {key: value for key, value in job.items() if key not in ("text", "why", "label")}
    return {
        **shown,
        "verdict": says,
        "score": score,
        "grade": grade,
        "reason": reason,
        "factors": factors(job, today, profile),
        "industry_name": INDUSTRIES.get(job["industry"], "other"),
        "can_regrade": bool(job.get("text")),
        "stale": bool(job.get("text")) and outdated and not expired,
    }


def todays_list(config, slug, today, profile):
    """Every job not yet acted on, grouped and sorted by score."""
    done = {job_id for job_id, row in load_outcomes(slug).items() if row["status"] != ACTIVE}
    groups = {"apply": [], "maybe": [], "no": []}
    for job in load_decisions(slug).values():
        if job["id"] not in done:
            job = present(job, config, today, profile)
            groups[job["verdict"]].append(job)
    for rows in groups.values():
        rows.sort(key=lambda job: job["score"], reverse=True)
    return groups


# ---------------------------------------------------------------- saved data

def load_decisions(slug):
    path = profiles.data_dir(slug) / "decisions.jsonl"
    if not path.exists():
        return {}
    rows = (json.loads(line) for line in path.read_text().splitlines() if line)
    return {job["id"]: job for job in rows}


def save_decision(slug, job):
    with profiles.LOCK, (profiles.data_dir(slug) / "decisions.jsonl").open("a") as file:
        file.write(json.dumps(job, ensure_ascii=False) + "\n")


def load_history(slug):
    path = profiles.data_dir(slug) / "outcomes.csv"
    if not path.exists():
        return []
    with path.open() as file:
        return list(csv.DictReader(file))


def load_outcomes(slug):
    """The latest status of each job, and the day it was first applied to."""
    latest = {}
    for row in load_history(slug):
        current = latest.setdefault(row["id"], {"applied_on": None})
        current.update(status=row["status"], date=row["date"])
        if row["status"] == "applied" and not current["applied_on"]:
            current["applied_on"] = row["date"]
    return latest


def save_outcome(slug, job_id, status, today, was=""):
    path = profiles.data_dir(slug) / "outcomes.csv"
    with profiles.LOCK:
        is_new = not path.exists()
        with path.open("a", newline="") as file:
            writer = csv.writer(file)
            if is_new:
                writer.writerow(["id", "status", "date", "was"])
            writer.writerow([job_id, status, today.isoformat(), was])


def save_feedback(slug, job_id, direction, comment, today):
    with profiles.LOCK, (profiles.data_dir(slug) / "feedback.jsonl").open("a") as file:
        row = {"id": job_id, "direction": direction, "comment": comment, "date": today.isoformat()}
        file.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_feedback(slug):
    path = profiles.data_dir(slug) / "feedback.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def signals(slug):
    """What the person's actions say, as (industry, kind) pairs. Passing on a job the app
    had already advised against says nothing, so it isn't counted."""
    jobs = load_decisions(slug)
    found = []
    latest = {}
    for row in load_history(slug):
        job = jobs.get(row["id"])
        if not job:
            continue
        industry = job.get("industry", "other")
        if row["status"] == "interview":
            found.append((industry, "interview"))
        latest[row["id"]] = row
    for job_id, row in latest.items():
        industry = jobs[job_id].get("industry", "other")
        if row["status"] in ("applied", "interview", "offer", "rejected"):
            found.append((industry, "yes"))
        elif row["status"] == "skip" and row.get("was") != "no":
            found.append((industry, "no"))
    for row in load_feedback(slug):
        job = jobs.get(row["id"])
        if job:
            found.append((job.get("industry", "other"), "yes" if row["direction"] == "too_low" else "no"))
    return found


# ---------------------------------------------------------------- applications

def applications(slug, today, profile, config):
    """The jobs someone has applied to, with what needs following up."""
    jobs = load_decisions(slug)
    rows = []
    for job_id, outcome in load_outcomes(slug).items():
        if outcome["status"] in TRACKED and job_id in jobs:
            job = _normalize(jobs[job_id])
            applied_on = outcome["applied_on"] or outcome["date"]
            days = (today - dt.date.fromisoformat(applied_on)).days
            rows.append({
                "id": job_id,
                "title": job["title"] or job["fallback_label"],
                "company": job["company"],
                "location": job["location"],
                "url": job["url"],
                "best_resume": (job.get("generated") or {}).get("name") or job.get("best_resume", ""),
                "status": outcome["status"],
                "applied_on": applied_on,
                "days_since": days,
                "follow_up": outcome["status"] == "applied" and days >= FOLLOW_UP_DAYS,
            })
    rows.sort(key=lambda row: row["applied_on"], reverse=True)
    week_start = today - dt.timedelta(days=today.weekday())
    return {
        "rows": rows,
        "this_week": sum(dt.date.fromisoformat(row["applied_on"]) >= week_start for row in rows),
        "total": len(rows),
        "interviews": sum(row["status"] in ("interview", "offer") for row in rows),
    }


def _safe_cell(value):
    """Stops a job post's text from running as a formula when the file opens in Excel."""
    text = str(value or "")
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def applications_csv(slug, today, profile, config):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Date applied", "Job", "Company", "Location", "Status", "Resume sent", "Link"])
    for row in applications(slug, today, profile, config)["rows"]:
        writer.writerow([_safe_cell(row[key]) for key in ["applied_on", "title", "company", "location", "status", "best_resume", "url"]])
    return out.getvalue()
