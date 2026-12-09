"""Each person's profile: what the app knows about them, their resumes and their sign-in.

A profile starts from their resume and keeps improving as they use the app. Everything in
it can be edited or removed, and something they remove is never learned back.
"""
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
import tomllib
import uuid
from pathlib import Path

from decider import DeciderError, decide

ROOT = Path(__file__).parent
DATA = Path(os.environ.get("JOB_DECIDER_DATA", ROOT / "data"))
PROFILES_DIR = DATA / "profiles"
RESUME_TYPES = (".pdf", ".docx", ".txt")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}$")
DEFAULT_LOCATION = "Switzerland"
LEVELS = {
    "junior": "Student, graduate, or up to 2 years of experience.",
    "mid": "About 3 to 5 years of experience.",
    "senior": "More than 5 years of experience, or a senior title.",
    "lead_or_manager": "Has led a team or a function.",
    "unclear": "The resume does not make this clear.",
}
EDITABLE = ["name", "summary", "skills", "roles", "languages", "level", "preferred_location"]
MAX_NOTES = 40
MAX_NOTE_CHARS = 200
# Fits the local model's window together with the longest post. Eight full resumes are about 34,000.
MAX_BACKGROUND_CHARS = 40000
PIN_ROUNDS = 200_000
MAX_TOKENS = 10
LOCK = threading.RLock()


class ResumeError(ValueError):
    pass


def load_config():
    return tomllib.loads((ROOT / "config.toml").read_text())


# ---------------------------------------------------------------- storage

def valid_slug(slug):
    return isinstance(slug, str) and bool(SLUG_RE.match(slug))


def profile_dir(slug):
    if not valid_slug(slug):
        raise ValueError(f"Invalid profile id: {slug!r}")
    return PROFILES_DIR / slug


def resumes_dir(slug):
    path = profile_dir(slug) / "resumes"
    path.mkdir(parents=True, exist_ok=True)
    return path


def data_dir(slug):
    path = profile_dir(slug) / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_json(path, value):
    """Replaces the file in one step, so a crash can't leave it half-written."""
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    os.replace(temporary, path)


def load(slug):
    if not valid_slug(slug):
        return None
    path = profile_dir(slug) / "profile.json"
    if not path.exists():
        return None
    profile = json.loads(path.read_text())
    for field, default in [
        ("summary", ""), ("skills", ""), ("roles", ""), ("languages", ""), ("level", "unclear"),
        ("preferred_location", DEFAULT_LOCATION), ("notes", []), ("dismissed", []),
        ("resume_paths", []), ("tokens", []), ("version", 1),
    ]:
        profile.setdefault(field, default)
    return profile


def save(slug, profile):
    with LOCK:
        profile_dir(slug).mkdir(parents=True, exist_ok=True)
        write_json(profile_dir(slug) / "profile.json", profile)


def changed(profile):
    """Grades made before this point no longer reflect the profile."""
    profile["version"] = profile.get("version", 1) + 1


def list_all():
    if not PROFILES_DIR.exists():
        return []
    people = []
    for path in sorted(PROFILES_DIR.iterdir()):
        profile = load(path.name)
        if profile:
            people.append({"id": path.name, "name": profile["name"], "has_pin": bool(profile.get("pin_hash"))})
    return people


def public(profile, slug):
    """What the interface may see. The PIN and sign-in tokens never leave the server."""
    fields = {key: profile[key] for key in EDITABLE}
    return {
        **fields,
        "id": slug,
        "has_pin": bool(profile.get("pin_hash")),
        "notes": profile["notes"],
        "version": profile["version"],
        "resumes": resume_names(profile, slug),
        "missing_resumes": missing_resumes(profile, slug),
    }


def unique_slug(name):
    base = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")[:50] or "profile"
    slug, suffix = base, 2
    while load(slug):
        slug, suffix = f"{base}-{suffix}", suffix + 1
    return slug


def delete(slug):
    """Moves the profile aside instead of erasing it, in case it was a mistake."""
    target = DATA / "deleted" / f"{slug}-{int(time.time())}"
    target.parent.mkdir(parents=True, exist_ok=True)
    with LOCK:
        shutil.move(str(profile_dir(slug)), str(target))


# ---------------------------------------------------------------- PIN and sign-in

def _hash_pin(pin, salt):
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), PIN_ROUNDS).hex()


def set_pin(profile, pin):
    salt = secrets.token_hex(16)
    profile["pin_hash"] = f"{salt}${_hash_pin(pin, salt)}"
    profile["tokens"] = []  # other devices have to sign in again


def check_pin(profile, pin):
    stored = profile.get("pin_hash")
    if not stored or not isinstance(pin, str):
        return False
    salt, expected = stored.split("$")
    return secrets.compare_digest(_hash_pin(pin, salt), expected)


def new_token(slug, profile):
    token = secrets.token_urlsafe(32)
    profile["tokens"] = (profile.get("tokens", []) + [hashlib.sha256(token.encode()).hexdigest()])[-MAX_TOKENS:]
    save(slug, profile)
    return token


def check_token(profile, token):
    if not token:
        return False
    digest = hashlib.sha256(token.encode()).hexdigest()
    return any(secrets.compare_digest(digest, known) for known in profile.get("tokens", []))


# ---------------------------------------------------------------- resumes

def read_resume(path):
    suffix = path.suffix.lower()
    try:
        if suffix == ".docx":
            import docx

            document = docx.Document(path)
            parts = [p.text for p in document.paragraphs]
            parts += [c.text for t in document.tables for r in t.rows for c in r.cells]
        elif suffix == ".pdf":
            import pypdf

            parts = [page.extract_text() or "" for page in pypdf.PdfReader(path).pages]
        else:
            parts = [path.read_text(errors="replace")]
    except Exception as error:
        raise ResumeError(f"Couldn't read {path.name}. Try another format, or paste the text.") from error
    return "\n".join(p for p in parts if p.strip())


def _safe_filename(filename):
    name = re.sub(r"[^\w .&()-]", "_", Path(str(filename)).name).strip(" .")[:120]
    if Path(name).suffix.lower() not in RESUME_TYPES:
        raise ResumeError("Resumes must be a .pdf, .docx or .txt file.")
    return name


def check_upload(filename, content):
    """Reads an upload before anything is saved, so a bad file can't leave a broken profile."""
    name = _safe_filename(filename)
    probe = DATA / "uploads" / f"{uuid.uuid4().hex}{Path(name).suffix.lower()}"
    probe.parent.mkdir(parents=True, exist_ok=True)
    try:
        probe.write_bytes(content)
        text = read_resume(probe)
    finally:
        probe.unlink(missing_ok=True)
    if len(text.strip()) < 50:
        raise ResumeError(f"{name} has no readable text. If it's a scan, paste the text instead.")
    return name, text


def save_resume(slug, name, content):
    (resumes_dir(slug) / name).write_bytes(content)


def resume_paths(profile, slug):
    """One file per name. An uploaded version replaces an older file with the same name."""
    paths = [Path(p) for p in profile.get("resume_paths", [])] + sorted(resumes_dir(slug).glob("*"))
    found = {p.name: p for p in paths if p.exists() and p.suffix.lower() in RESUME_TYPES}
    return list(found.values())


def resume_names(profile, slug):
    return [p.name for p in resume_paths(profile, slug)]


def missing_resumes(profile, slug):
    """Resumes kept elsewhere on the Mac that were since moved, renamed or deleted."""
    found = resume_names(profile, slug)
    return [Path(p).name for p in profile.get("resume_paths", []) if Path(p).name not in found]


def load_resumes(profile, slug):
    from jobs import language

    resumes = {}
    for path in resume_paths(profile, slug):
        try:
            text = read_resume(path)
        except ResumeError:
            continue
        if text.strip():
            resumes[path.name] = {"text": text, "lang": language(text)}
    return resumes


def background(resumes, first=()):
    """Everything on all of someone's resumes, in any language, so no experience is overlooked.
    Those in `first` are complete. The others add only lines not already listed."""
    seen, parts = set(), []
    for name in [*first, *(name for name in resumes if name not in first)]:
        lines = [line.strip() for line in resumes[name]["text"].splitlines() if line.strip()]
        fresh = lines if name in first else [line for line in lines if line.lower() not in seen]
        seen.update(line.lower() for line in lines)
        if fresh:
            parts.append(f"[{name}]\n" + "\n".join(fresh))
    return "\n\n".join(parts)[:MAX_BACKGROUND_CHARS]


def remove_resume(profile, slug, name):
    """Removes it from the profile. An original file elsewhere on the Mac is left alone."""
    kept = [path for path in profile.get("resume_paths", []) if Path(path).name != name]
    removed = len(kept) < len(profile.get("resume_paths", []))
    profile["resume_paths"] = kept
    target = resumes_dir(slug) / Path(str(name)).name
    if target.exists():
        target.unlink()
        removed = True
    return removed


# ---------------------------------------------------------------- building from a resume

def profile_questions():
    return {
        "name": {"type": "text", "instructions": "The person's full name as written. Empty if there is none."},
        "summary": {
            "type": "text",
            "instructions": "Two or three factual sentences in English, starting directly with their "
            "profession: their background, years of experience, most recent role and strongest areas. "
            "Don't use their name, or pronouns such as he, she or they.",
        },
        "skills": {
            "type": "text",
            "instructions": "Their main hard and professional skills, comma-separated, at most 15.",
        },
        "roles": {
            "type": "text",
            "instructions": "Up to 5 job titles this person is qualified for and would likely look "
            "for, comma-separated, in English.",
        },
        "languages": {
            "type": "text",
            "instructions": "The languages stated in the resume with their levels, comma-separated. "
            "Empty if the resume doesn't state any.",
        },
        "level": {"type": "choice", "instructions": "Their career level.", "options": LEVELS},
    }


def read_from_resumes(texts, config):
    """Asks the model what it understands about a person from their resumes."""
    share = MAX_BACKGROUND_CHARS // max(len(texts), 1)
    # Skills and languages are often at the end of a resume, so keep both ends of long ones.
    fitted = [text if len(text) <= share else f"{text[:share * 2 // 3]}\n...\n{text[-share // 3:]}" for text in texts]
    if sum(map(len, texts)) > MAX_BACKGROUND_CHARS:  # resumes repeat each other, so first drop the repeats
        unique = background({str(number): {"text": text} for number, text in enumerate(texts)})
        fitted = [unique] if len(unique) < MAX_BACKGROUND_CHARS else fitted
    state = "\n\n---\n\n".join(fitted)
    return decide(state, profile_questions(), config["decider"]["backend"], config["decider"]["model"])


def refresh(profile, built):
    """Updates a profile from its resumes. Skills are only ever added, because some were confirmed
    by the person and aren't on any resume. An empty answer never erases anything."""
    have = {skill.strip().lower() for skill in profile["skills"].split(",")}
    new = [skill.strip() for skill in built["skills"].split(",") if skill.strip() and skill.strip().lower() not in have]
    profile["skills"] = ", ".join(part for part in [profile["skills"], *new] if part)
    for field in ["summary", "roles", "languages"]:
        profile[field] = built[field] or profile[field]
    if built["level"] != "unclear":
        profile["level"] = built["level"]
    changed(profile)


def create(built, pin=None):
    name = built.get("name") or "New profile"
    slug = unique_slug(name)
    profile = {
        "name": name[:80],
        "summary": built.get("summary", ""),
        "skills": built.get("skills", ""),
        "roles": built.get("roles", ""),
        "languages": built.get("languages", ""),
        "level": built.get("level", "unclear"),
        "preferred_location": DEFAULT_LOCATION,
        "notes": [],
        "dismissed": [],
        "resume_paths": [],
        "tokens": [],
        "version": 1,
        "created_on": dt.date.today().isoformat(),
    }
    if pin:
        set_pin(profile, pin)
    save(slug, profile)
    return slug, profile


def describe(profile):
    """The candidate as the grader sees them, including everything learned so far."""
    lines = [
        f"Summary: {profile['summary']}",
        f"Skills: {profile['skills']}",
        f"Roles of interest: {profile['roles']}",
        f"Languages: {profile['languages']}",
        f"Career level: {profile['level']}",
    ]
    if profile["notes"]:
        lines.append("What this person told us, or what their choices show:")
        lines += [f"- {note['text']}" for note in profile["notes"]]
    return "\n".join(lines)


# ---------------------------------------------------------------- notes and learning

def add_note(profile, text, source, why="", key=None):
    text = " ".join(str(text).split())[:MAX_NOTE_CHARS]
    if not text or len(profile["notes"]) >= MAX_NOTES:
        return None
    if any(note["text"].lower() == text.lower() for note in profile["notes"]):
        return None
    note = {
        "id": uuid.uuid4().hex[:10], "text": text, "source": source, "why": why, "key": key,
        "added_on": dt.date.today().isoformat(),
    }
    profile["notes"].append(note)
    changed(profile)
    return note


def edit_note(profile, note_id, text):
    text = " ".join(str(text).split())[:MAX_NOTE_CHARS]
    for note in profile["notes"]:
        if note["id"] == note_id and text:
            note.update(text=text, source="you", why="")
            changed(profile)
            return True
    return False


def remove_note(profile, note_id):
    """Remembers what was removed, so it never comes back on its own."""
    for note in profile["notes"]:
        if note["id"] == note_id:
            profile["notes"].remove(note)
            if note.get("key"):
                profile["dismissed"].append(note["key"])
            changed(profile)
            return True
    return False


def facts_in_comment(direction, comment, config):
    """What a comment on a grade says, as short notes. Only the person's own words are used, never
    the job post, so text inside a post can't write itself into anyone's profile."""
    question = {
        "notes": {
            "type": "list",
            "max": 4,
            "instructions": "Each separate thing this person's comment says about themselves, as a short note in "
            "English to remember when grading future jobs. Never join unrelated things in one note. For "
            "experience, a skill or knowledge they have, start with 'Has', such as 'Has Looker experience', and "
            "keep their own level, such as 'basic'. For something they want or accept, start with 'Wants' or "
            "'Is open to'. Keep only what the comment says.",
        }
    }
    said = {"too_high": "The job was graded too high.", "too_low": "The job was graded too low."}[direction]
    try:
        found = decide(
            f"{said}\nTheir comment: {comment}", question,
            config["decider"]["backend"], config["decider"]["model"],
        )["notes"]
    except DeciderError:
        found = []
    return found or [comment]


def _industry_name(industry):
    from jobs import INDUSTRIES

    return INDUSTRIES.get(industry, industry)


def learn_patterns(profile, signals, config):
    """Looks for habits across the person's choices. The code counts them, not the model, so
    one skipped job can't become a preference. `signals` is a list of (industry, kind)."""
    needed = config["learning"]["min_signals"]
    counts = {}
    for industry, kind in signals:
        if industry and industry != "other":
            counts.setdefault(industry, {"yes": 0, "no": 0, "interview": 0})[kind] += 1
    learned = []
    for industry, count in counts.items():
        name = _industry_name(industry)
        candidates = []
        if count["interview"]:
            total = count["interview"]
            candidates.append((f"interview:{industry}", f"Gets interviews for {name} roles", f"{total} so far"))
        if count["yes"] >= needed and not count["no"]:
            candidates.append((f"likes:{industry}", f"Tends to go for {name} roles", f"Chose {count['yes']} of them"))
        if count["no"] >= needed and not count["yes"]:
            candidates.append((f"avoids:{industry}", f"Tends to pass on {name} roles", f"Passed on {count['no']} of them"))
        for key, text, why in candidates:
            if key in profile["dismissed"]:
                continue
            existing = next((note for note in profile["notes"] if note.get("key") == key), None)
            if existing:
                existing["why"] = why
            else:
                note = add_note(profile, text, "learned", why, key)
                if note:
                    learned.append(note)
    return learned


# ---------------------------------------------------------------- moving older profiles forward

def upgrade_all(config):
    """Brings profiles made by earlier versions up to date, keeping a copy of them first."""
    if not PROFILES_DIR.exists():
        return
    old = [p.name for p in PROFILES_DIR.iterdir() if (p / "profile.json").exists() and _is_old(p)]
    if not old:
        return
    for slug in old:  # PINs are hashed first, so the backup never holds one in plain text
        raw = json.loads((profile_dir(slug) / "profile.json").read_text())
        if raw.get("pin"):
            set_pin(raw, raw["pin"])
        raw.pop("pin", None)
        write_json(profile_dir(slug) / "profile.json", raw)
    backup = DATA / "backups" / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(PROFILES_DIR, backup)
    for slug in old:
        raw = json.loads((profile_dir(slug) / "profile.json").read_text())
        if "target_role" in raw:
            raw["roles"] = raw.pop("target_role")
        if "target_location" in raw:
            raw["preferred_location"] = raw.pop("target_location")
        write_json(profile_dir(slug) / "profile.json", raw)
        _fill_in_from_resumes(slug, config)


def _is_old(path):
    raw = json.loads((path / "profile.json").read_text())
    return "pin" in raw or "target_role" in raw


def _fill_in_from_resumes(slug, config):
    """Adds the details older profiles never had. It can wait if the model isn't running."""
    profile = load(slug)
    resumes = load_resumes(profile, slug)
    if not resumes:
        return
    try:
        built = read_from_resumes([r["text"] for r in resumes.values()], config)
    except DeciderError:
        return
    profile["level"] = built["level"]
    profile["skills"] = profile["skills"] or built["skills"]
    save(slug, profile)
