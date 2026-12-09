"""Makes a copy of a Word resume tailored to one job, changing only a few words.

Only the text inside the changed paragraphs is touched. Every other part of the file (fonts,
styles, colors, bullets, spacing, images) is copied byte for byte, so the format can't drift.
The text is measured with the resume's own fonts, and no change may add a line. A one-page
resume with the same number of lines is still one page.
"""
import difflib
import re
import unicodedata
import uuid
import zipfile
from pathlib import Path

from fontTools.ttLib import TTCollection, TTFont, TTLibError
from lxml import etree

import jobs
import profiles
from decider import LOCAL_FALLBACK, decide, status as model_status

WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = f"{{{WORD_NS}}}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
DOCUMENT = "word/document.xml"
MAX_REWRITES = 8
MAX_SHORTENED = 2
MAX_KEYWORDS = 15
MAX_NEW_SKILLS = 8
MIN_SIMILARITY = 0.5
GROWTH = {"bullet": 30, "summary": 45}
MAX_REPLACED = 3  # bullets that may become a different true point about the same job
MAX_SKILLS_LEFT_OUT = 5
YEAR = re.compile(r"\b(?:19|20)\d\d\b")
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
# New text must fit in slightly less width than Word has, as a margin for small measuring differences.
SAFETY_WIDTH = 0.98
FONT_FOLDERS = [
    Path("/Applications/Microsoft Word.app/Contents/Resources/DFonts"),
    Path.home() / "Library/Fonts",
    Path("/Library/Fonts"),
    Path("/System/Library/Fonts"),
    Path("/System/Library/Fonts/Supplemental"),
]
NAMED_TOOLS = {"dbt", "dataiku", "snowflake", "python", "tableau", "looker", "excel", "sap", "airflow", "databricks"}
POST_STOPWORDS = set("""the and for with you our are will that this from your have has their they them who what
into about such also more most other over well able must should would could within across using used work
les des une pour dans avec vous nous sur est aux par sont votre vos leur leurs plus être avoir cette ces qui que
der die das und mit für wir sie ist von zu im auf eine ein den dem des sich oder als auch bei nach""".split())
GENERIC_WORDS = set("""about across after their these those which while with within your from into have that this
experience highlight emphasize focus work working ability skills using used role strong your votre vos avec dans pour
votre expérience mettez avant compétences travail capacité sur des les une aux par""".split())
LANGUAGE_NAMES = {"en": "English", "fr": "French", "de": "German"}
SUMMARY_HEADINGS = {
    "summary", "professional summary", "profile", "about", "about me", "résumé", "profil",
    "profil professionnel", "à propos", "zusammenfassung",
}
SKILL_HEADINGS = {
    "core competencies", "competencies", "skills", "key skills", "technical skills", "expertise",
    "compétences", "compétences clés", "kompetenzen", "kernkompetenzen",
}
OTHER_HEADINGS = {
    "work experience", "experience", "professional experience", "expérience", "expérience professionnelle",
    "berufserfahrung", "education", "formation", "ausbildung", "languages", "langues", "sprachen",
    "certifications", "certificats", "references", "références", "interests", "projects", "projets",
}
LOCKED_SECTIONS = {
    "education", "formation", "ausbildung", "languages", "langues", "sprachen",
    "certifications", "certificats", "references", "références",
}
ALL_HEADINGS = SUMMARY_HEADINGS | SKILL_HEADINGS | OTHER_HEADINGS


class TailorError(RuntimeError):
    """A problem to show the person, in plain words."""


# ---------------------------------------------------------------- reading a Word file

def read_document(path):
    with zipfile.ZipFile(path) as package:
        return etree.fromstring(package.read(DOCUMENT))


def body_paragraphs(root):
    """Paragraphs in the main flow. The name and contact block sits in a table, so it's left alone."""
    return root.find(f"{W}body").findall(f"{W}p")


def paragraph_text(paragraph):
    return "".join(node.text or "" for node in paragraph.iter(f"{W}t"))


def _is_simple(paragraph):
    """Tabs, line breaks and links are layout. Paragraphs with them are never edited."""
    return next(paragraph.iter(f"{W}tab", f"{W}br", f"{W}hyperlink", f"{W}drawing"), None) is None


def _is_bullet(paragraph):
    style = paragraph.find(f"{W}pPr/{W}pStyle")
    listed = style is not None and style.get(f"{W}val", "").lower().startswith("list")
    return listed or paragraph.find(f"{W}pPr/{W}numPr") is not None or paragraph_text(paragraph).lstrip()[:1] in ("•", "-", "–")


def _heading_key(text):
    return text.strip().rstrip(":").lower()


def editable_paragraphs(root):
    """Which paragraphs may change, and what kind they are. Names, titles, companies, dates,
    education and languages are never in this list."""
    found = {}
    section = None
    for index, paragraph in enumerate(body_paragraphs(root)):
        text = paragraph_text(paragraph)
        key = _heading_key(text)
        if key in ALL_HEADINGS:
            section = key
            continue
        if not _is_simple(paragraph) or section in LOCKED_SECTIONS:
            continue
        if section in SKILL_HEADINGS and len(_separator(text) or "") and len(text) >= 30:
            found[index] = "skills"
        elif section in SUMMARY_HEADINGS and len(text) >= 80:
            found[index] = "summary"
        elif _is_bullet(paragraph) and len(text) >= 40:
            found[index] = "bullet"
    return found


def _separator(text):
    for mark in (" • ", " · ", " | ", ", "):
        if text.count(mark) >= 2:
            return mark
    return None


# ---------------------------------------------------------------- changing a Word file

def set_paragraph_text(paragraph, new_text):
    """Changes only the words that differ. New words take the formatting of the words beside them."""
    nodes = list(paragraph.iter(f"{W}t"))
    characters = [(character, position) for position, node in enumerate(nodes) for character in (node.text or "")]
    old_text = "".join(character for character, _ in characters)
    old_tokens = re.findall(r"\s+|[^\s]+", old_text)
    new_tokens = re.findall(r"\s+|[^\s]+", new_text)
    offsets = [0]
    for token in old_tokens:
        offsets.append(offsets[-1] + len(token))

    result = []
    matcher = difflib.SequenceMatcher(None, old_tokens, new_tokens, autojunk=False)
    for action, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        start, end = offsets[old_start], offsets[old_end]
        if action == "equal":
            result += characters[start:end]
            continue
        if not characters:
            owner = 0
        elif action == "replace":
            owner = characters[start][1]
        else:
            owner = characters[max(start - 1, 0)][1]
        result += [(character, owner) for character in "".join(new_tokens[new_start:new_end])]

    for position, node in enumerate(nodes):
        node.text = "".join(character for character, owner in result if owner == position)
        node.set(XML_SPACE, "preserve")


def build_copy(source, edits, destination):
    """Writes a copy with the edited paragraphs. All other parts of the file are copied unchanged."""
    root = read_document(source)
    paragraphs = body_paragraphs(root)
    for index, text in edits.items():
        set_paragraph_text(paragraphs[index], text)
    xml = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    temporary = Path(destination).with_name(f".{uuid.uuid4().hex}.docx")
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as copy:
        for item in original.infolist():
            copy.writestr(item, xml if item.filename == DOCUMENT else original.read(item.filename))
    temporary.replace(destination)


def format_differences(source, copy):
    """Proves the format is unchanged. Returns anything that differs other than the words."""
    problems = []
    with zipfile.ZipFile(source) as one, zipfile.ZipFile(copy) as two:
        if one.namelist() != two.namelist():
            problems.append("The files contain different parts.")
        for name in one.namelist():
            if name != DOCUMENT and name in two.namelist() and one.read(name) != two.read(name):
                problems.append(f"{name} changed.")
    before, after = _layout_only(read_document(source)), _layout_only(read_document(copy))
    if before != after:
        problems.append("The document's formatting changed.")
    return problems


def _layout_only(root):
    """The document with its words removed, so only formatting is left to compare."""
    for node in root.iter(f"{W}t"):
        node.text = ""
        node.attrib.pop(XML_SPACE, None)
    return etree.tostring(root, method="c14n")


# ---------------------------------------------------------------- measuring lines

_fonts = {}


def _load_font(family, bold):
    """The font's character widths, or None if it isn't on this Mac."""
    key = (family, bold)
    if key not in _fonts:
        _fonts[key] = _find_font(family, bold)
    return _fonts[key]


def _find_font(family, bold):
    wanted = f"{family} Bold" if bold else family
    first_word = family.split()[0].lower()
    for folder in FONT_FOLDERS:
        if not folder.exists():
            continue
        for path in folder.iterdir():
            if first_word not in path.name.lower() or path.suffix.lower() not in (".ttf", ".otf", ".ttc"):
                continue
            try:
                fonts = TTCollection(path).fonts if path.suffix.lower() == ".ttc" else [TTFont(path, lazy=True)]
            except (TTLibError, OSError):
                continue
            for font in fonts:
                names = {str(record) for record in font["name"].names if record.nameID == 4}
                if wanted in names or (not bold and f"{family} Regular" in names):
                    return font["hmtx"].metrics, font.getBestCmap(), font["head"].unitsPerEm
    return None


class Page:
    """The defaults a paragraph inherits, and the width available for its text."""

    def __init__(self, source, root):
        with zipfile.ZipFile(source) as package:
            styles = etree.fromstring(package.read("word/styles.xml"))
            self.theme_fonts = self._read_theme(package)
            self.stored_pages = None
            if "docProps/app.xml" in package.namelist():
                found = re.search(rb"<Pages>(\d+)</Pages>", package.read("docProps/app.xml"))
                self.stored_pages = int(found[1]) if found else None
        self.styles = {style.get(f"{W}styleId"): style for style in styles.findall(f"{W}style")}
        defaults = styles.find(f"{W}docDefaults")
        self.default_font = self._family(defaults.find(f".//{W}rFonts")) if defaults is not None else None
        size = defaults.find(f".//{W}sz") if defaults is not None else None
        self.default_size = int(size.get(f"{W}val")) if size is not None else 22
        section = root.find(f"{W}body/{W}sectPr")
        width = section.find(f"{W}pgSz")
        margins = section.find(f"{W}pgMar")
        self.column = int(width.get(f"{W}w")) - int(margins.get(f"{W}left")) - int(margins.get(f"{W}right"))

    @staticmethod
    def _read_theme(package):
        """The fonts a document names only as its theme's headings or body font."""
        names = [name for name in package.namelist() if name.startswith("word/theme/") and name.endswith(".xml")]
        if not names:
            return {}
        theme = etree.fromstring(package.read(names[0]))
        drawing = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
        found = {}
        for tag in ("major", "minor"):
            latin = theme.find(f".//{drawing}{tag}Font/{drawing}latin")
            if latin is not None:
                found[tag] = latin.get("typeface")
        return found

    def _family(self, fonts):
        if fonts is None:
            return None
        theme = fonts.get(f"{W}asciiTheme") or ""
        return fonts.get(f"{W}ascii") or self.theme_fonts.get("major" if theme.startswith("major") else "minor" if theme else "")

    def _style_chain(self, style_id):
        while style_id and style_id in self.styles:
            style = self.styles[style_id]
            yield style
            based_on = style.find(f"{W}basedOn")
            style_id = based_on.get(f"{W}val") if based_on is not None else None

    def _inherited(self, paragraph, tag):
        style = paragraph.find(f"{W}pPr/{W}pStyle")
        for item in self._style_chain(style.get(f"{W}val") if style is not None else "Normal"):
            found = item.find(f"{W}rPr/{W}{tag}")
            if found is not None:
                return found
        return None

    def width_of(self, paragraph):
        indent = paragraph.find(f"{W}pPr/{W}ind")
        left = right = 0
        if indent is not None:
            left = int(indent.get(f"{W}left") or indent.get(f"{W}start") or 0)
            right = int(indent.get(f"{W}right") or indent.get(f"{W}end") or 0)
        elif paragraph.find(f"{W}pPr/{W}numPr") is not None:
            left = 360
        return self.column - left - right

    def pieces(self, paragraph):
        """Each run's text, font, size and weight."""
        for run in paragraph.iter(f"{W}r"):
            text = "".join(node.text or "" for node in run.findall(f"{W}t"))
            if not text:
                continue
            properties = run.find(f"{W}rPr")
            fonts = properties.find(f"{W}rFonts") if properties is not None else None
            size = properties.find(f"{W}sz") if properties is not None else None
            bold = properties.find(f"{W}b") if properties is not None else None
            fonts = fonts if fonts is not None else self._inherited(paragraph, "rFonts")
            size = size if size is not None else self._inherited(paragraph, "sz")
            bold = bold if bold is not None else self._inherited(paragraph, "b")
            yield (
                text,
                self._family(fonts) or self.default_font,
                int(size.get(f"{W}val")) if size is not None else self.default_size,
                bold is not None and bold.get(f"{W}val") not in ("0", "false"),
            )

    def _widths(self, paragraph):
        """Each character with its width in twentieths of a point, or None if a font isn't available."""
        widths = []
        for text, family, size, bold in self.pieces(paragraph):
            font = _load_font(family, bold) if family else None
            if not font:
                return None
            metrics, characters, units = font
            for character in text:
                glyph = characters.get(ord(character))
                advance = metrics[glyph][0] if glyph in metrics else units // 2
                widths.append((character, advance / units * size * 10))  # size is in half points
        return widths

    def room(self, paragraph):
        """About how many characters fit on the lines the paragraph already takes."""
        text, widths = paragraph_text(paragraph), self._widths(paragraph)
        if not widths:
            return len(text)
        lines = self.line_count(paragraph)
        full = lines * self.width_of(paragraph) * SAFETY_WIDTH
        # Each line but the last ends part of a word early.
        return max(len(text), int(len(text) * full / sum(width for _, width in widths)) - 4 * lines)

    def line_count(self, paragraph, share=1.0):
        """How many lines the paragraph takes, or None if its font isn't available to measure."""
        widths = self._widths(paragraph)
        if widths is None:
            return None
        available = self.width_of(paragraph) * share
        lines, used, word = 1, 0.0, 0.0
        for character, width in widths:
            if character == " ":
                if used + word > available:
                    lines, used = lines + 1, 0.0
                used, word = used + word + width, 0.0
            else:
                word += width
        return lines + 1 if used + word > available else lines


def fits_same_lines(page, source_root, index, new_text):
    """True if the new text can't add a line. Without the font, it just can't be longer."""
    original = body_paragraphs(source_root)[index]
    trial = etree.fromstring(etree.tostring(original))
    set_paragraph_text(trial, new_text)
    before, after = page.line_count(original), page.line_count(trial, SAFETY_WIDTH)
    if before is None or after is None:
        return len(new_text) <= len(paragraph_text(original))
    return after <= before


# ---------------------------------------------------------------- matching keywords

def normalize(text):
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9+#]+", " ", plain).split())


def contains(haystack, phrase):
    """Whole words only, so "SQL" isn't found inside "NoSQL". `haystack` is already normalized."""
    return f" {normalize(phrase)} " in f" {haystack} "


NOT_SKILLS = {"team", "teams", "equipe", "equipes", "company", "entreprise", "client", "clients", "member",
               "role", "poste", "position", "office", "bureau", "colleague", "collegue"}


def is_skill(keyword):
    """Leaves out phrases like "analytics team" that name a group of people, not something you can do."""
    words = set(normalize(keyword).split())
    return bool(words) and not (words & NOT_SKILLS)


def mentions(text, keyword):
    """Like `contains`, for text that isn't normalized, and plurals count: "APIs" mentions "API"."""
    return f" {_singular(keyword)} " in f" {_singular(text)} "


def _singular(text):
    return " ".join(
        word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word
        for word in normalize(text).split()
    )


def is_known(known, phrase):
    """True if the person's resumes and profile show this skill, even in slightly different word
    order. The words must be close together: "financial" in one job and "reporting" in another
    don't add up to financial reporting."""
    if contains(known, phrase):
        return True
    important = {
        part for word in phrase.split() for part in normalize(word).split()
        if len(part) > 2 or word.isupper()  # short acronyms such as "AI" count too
    }
    words, reach = known.split(), len(important) + 2
    return bool(important) and any(
        important <= set(words[start:start + reach]) for start, word in enumerate(words) if word in important
    )


def is_specific(keyword):
    """A named tool or method, like Power BI or dbt, rather than a general skill."""
    words = keyword.split()
    named = any(word.isupper() or any(c.isdigit() or c in "+#/" for c in word) for word in words)
    return named or any(word[0].isupper() for word in words[1:] if word) or normalize(keyword) in NAMED_TOOLS


def find_duties(post, resume_language, config):
    """How the post describes the work itself, which a resume should echo where it's true."""
    question = {
        "duties": {
            "type": "list",
            "max": 12,
            "instructions": f"Up to 12 short phrases (2 to 5 words) describing the work and responsibilities in this "
            f"job post, close to the post's own wording, in {LANGUAGE_NAMES[resume_language]}. For example "
            "'translate business needs into specifications' or 'build executive dashboards'.",
        }
    }
    return decide(post, question, config["decider"]["backend"], config["decider"]["model"])["duties"]


def find_keywords(post, resume_language, config):
    question = {
        "keywords": {
            "type": "list",
            "max": MAX_KEYWORDS,
            "instructions": f"Up to {MAX_KEYWORDS} specific skills, tools and methods this job post asks for, "
            f"most important first, each 1 to 4 words, in natural {LANGUAGE_NAMES[resume_language]} with its "
            "small words kept. Leave out personality traits, spoken languages, degrees and years of experience.",
        }
    }
    return decide(post, question, config["decider"]["backend"], config["decider"]["model"])["keywords"]


def match_keywords(post, facts, language, config, keywords=None):
    """The job's keywords, each with the person's own words that prove they have it. A keyword
    counts only if those exact words really are in their resumes or profile."""
    which = (
        f"Exactly these keywords, spelled the same way: {'; '.join(keywords)}." if keywords else
        f"Up to {MAX_KEYWORDS} skills, tools and methods the JOB POST asks for, most important first, each 1 to 3 "
        f"words, the way they'd be listed on a resume in {LANGUAGE_NAMES[language]}. Use the post's own wording, "
        "one thing per keyword, never joined with 'and', and no parentheses. Write general terms in lowercase "
        "unless the language capitalizes them, like 'data strategy', and names as they're spelled, like 'Power BI'. Leave out personality traits, spoken "
        "languages, degrees, years of experience and phrases that only describe this employer's project."
    )
    question = {
        "keywords": {
            "type": "rows",
            "max": MAX_KEYWORDS,
            "fields": {"keyword": None, "proof": None},
            "instructions": f"{which} proof: words copied exactly from the BACKGROUND, in their original language, "
            "that on their own prove this person has done or used it, whether in the same words, a true synonym "
            "or a translation. Something specific also proves the broader kind it belongs to: BigQuery proves "
            "cloud data platforms, and building LLM applications proves generative AI. It never works the other "
            "way, and a different tool or something merely related isn't proof: BigQuery doesn't prove Snowflake. "
            "Leave proof empty if there is none.",
        }
    }
    rows = decide(
        f"BACKGROUND:\n{facts}\n\nJOB POST:\n{post}", question, config["decider"]["backend"], config["decider"]["model"],
    )["keywords"]
    known, found = normalize(facts), {}
    for row in rows:
        keyword, proof = row["keyword"], row["proof"]
        if is_skill(keyword) and (not keywords or keyword in keywords):
            real = bool(normalize(proof)) and contains(known, proof)
            found[keyword] = proof if real else keyword if mentions(facts, keyword) else ""
    for keyword in keywords or []:  # one the model skipped still counts
        found.setdefault(keyword, keyword if mentions(facts, keyword) else "")
    return found


def already_covered(keywords, resume_text, config):
    """Finds the keywords the resume already says in other words, or in another language."""
    if not keywords:
        return set()
    questions = {
        f"keyword_{position}": {
            "type": "bool",
            "instructions": f"Does the resume already state '{word}', including as a synonym, a closely related "
            "term or a translation into another language?",
        }
        for position, word in enumerate(keywords)
    }
    answers = decide(f"RESUME:\n{resume_text[:9000]}", questions, config["decider"]["backend"], config["decider"]["model"])
    return {word for position, word in enumerate(keywords) if answers[f"keyword_{position}"]}


def profile_facts(profile):
    """What the profile itself says is true. Roles they'd like aren't experience, and what the app
    worked out from their choices isn't either."""
    own = [note["text"] for note in profile["notes"] if note["source"] == "you"]
    return "\n".join([profile["summary"], profile["skills"], *own])


def evidence_for(profile, slug):
    """Everything known to be true about the person: all their resumes and their profile."""
    resumes = profiles.load_resumes(profile, slug)
    return normalize("\n".join([*(resume["text"] for resume in resumes.values()), profile_facts(profile)]))


# ---------------------------------------------------------------- choosing the resume

def word_source(job, profile, slug):
    """The Word version of the recommended resume, or the closest one the person has in Word.
    Returns (path, name of a different resume it replaces, or None)."""
    wanted = job.get("best_resume") or ""
    paths = profiles.resume_paths(profile, slug)
    words = [path for path in paths if path.suffix.lower() == ".docx" and not path.name.startswith("~$")]
    match = next((path for path in words if path.name == wanted), None)
    if match:
        return match, None
    stem = Path(wanted).stem
    same_name = next((path for path in words if path.stem == stem), None)
    if same_name:
        return same_name, None
    original = next((path for path in paths if path.name == wanted), None)
    beside = original.with_suffix(".docx") if original else None
    if beside and beside.exists():
        return beside, None
    if not words:
        raise TailorError(
            "This needs a Word version of your resume, because a PDF can't be edited without changing "
            "its format. Add a .docx file in your Profile tab, then try again."
        )
    resumes = profiles.load_resumes(profile, slug)
    post_language = job.get("post_language", "en")
    wanted_language = post_language if post_language != "de" else "en"
    readable = [path for path in words if path.name in resumes]
    same_language = [path for path in readable if resumes[path.name]["lang"] == wanted_language] or readable or words
    closest = max(same_language, key=lambda path: jobs.similarity(job.get("text", ""), resumes.get(path.name, {}).get("text", "")))
    return closest, wanted


# ---------------------------------------------------------------- deciding what to change

def roles(root):
    """Each job on the resume, as its heading lines and its bullets by paragraph number."""
    found, heading = [], []
    for index, paragraph in enumerate(body_paragraphs(root)):
        text = paragraph_text(paragraph).strip()
        if not text:
            continue
        if _heading_key(text) in ALL_HEADINGS:
            heading = []
            found.append({"heading": [], "bullets": {}})
        elif _is_bullet(paragraph):
            if heading or not found:
                found.append({"heading": heading, "bullets": {}})
                heading = []
            found[-1]["bullets"][index] = text
        else:
            heading.append(text)
    return [role for role in found if role["bullets"]]


def same_job_elsewhere(heading, resumes):
    """What someone's other resumes say about this same job. It must have the same first heading
    line and the same start year, so nothing done for one employer can move to another."""
    name, start = normalize(heading[0]) if heading else "", YEAR.search(" ".join(heading))
    found = []
    for resume in resumes.values() if name and start else ():
        lines = [line.strip() for line in resume["text"].splitlines() if line.strip()]
        for position, line in enumerate(lines):
            began = YEAR.search(" ".join(lines[position:position + 2]))
            if normalize(line) != name or not began or began[0] != start[0]:
                continue
            section = []
            for later in lines[position + 2:]:
                if YEAR.search(later):
                    section = section[:-1]  # the next job's dates, so the line above is its employer
                    break
                if _heading_key(later) in ALL_HEADINGS:
                    break
                section.append(later)
            found += section
    return found


def role_blocks(root, editable, resumes=None):
    """For each bullet, everything known about the job it belongs to. A tool can appear in a
    bullet only if it was used in that job."""
    blocks = {}
    for role in roles(root):
        text = "\n".join([*role["heading"], *role["bullets"].values(), *same_job_elsewhere(role["heading"], resumes or {})])
        blocks.update({index: text for index in role["bullets"] if editable.get(index) == "bullet"})
    return blocks


def post_terms(post, keywords):
    """The words that carry the job post's meaning, used to tell if a rewrite brings a bullet closer."""
    words = [word for word in normalize(post).split() if len(word) > 3 and word not in POST_STOPWORDS]
    counts = {}
    for word in words:
        counts[word] = counts.get(word, 0) + 1
    terms = {word for word, count in counts.items() if count >= 2}
    for keyword in keywords:
        terms.update(word for word in normalize(keyword).split() if len(word) > 2 and word not in POST_STOPWORDS)
    return terms


def closeness(text, terms):
    return len(set(normalize(text).split()) & terms)


def plan_placement(items, candidates, config):
    """Asks which paragraph suits each keyword or tip. Returns {paragraph index: [items]}."""
    if not items or not candidates:
        return {}
    choices = {str(index): text[:220] for index, (text, _) in candidates.items()}
    questions = {
        f"item_{position}": {
            "type": "choice",
            "instructions": f"Which numbered part of the resume could most honestly include or emphasize: {item}",
            "options": choices,
        }
        for position, item in enumerate(items)
    }
    answers = decide("A resume is being tailored to a job.", questions, config["decider"]["backend"], config["decider"]["model"])
    placement = {}
    for position, item in enumerate(items):
        placement.setdefault(int(answers[f"item_{position}"]), []).append(item)
    return placement


def rewrite(text, kind, phrases, language, job_title, config, limit=None, ideas=()):
    limit = limit or len(text) + GROWTH[kind]
    prefix = re.match(r"^[•\-–\s]*", text)[0]  # a bullet typed as text stays exactly as it was
    body = text[len(prefix):]
    part = "bullet point" if kind == "bullet" else "summary"
    use = f" Include these exact words from the job post: {'; '.join(phrases)}." if phrases else ""
    stress = f" Where it's true, bring out: {'; '.join(ideas)}." if ideas else ""
    tense = " Start with the same verb form as the original (for example a past tense stays past tense)." if kind == "bullet" else ""
    room = " To make room, drop minor words, never a fact." if limit and limit <= len(text) + 10 else ""
    question = {
        "rewritten": {
            "type": "list",
            "max": 3,
            "instructions": f"Three different versions of this resume {part}, each rephrased so it speaks to a "
            f"{job_title or 'new'} job, using the "
            f"job post's own wording where it truly describes this experience.{use}{stress} Weave the words into the "
            "sentence naturally, never tacked on at the end, so it reads like a person wrote it. Keep every fact, "
            f"number, tool and result, and don't add any the original doesn't have.{tense} Write in "
            f"{LANGUAGE_NAMES[language]}, each in at most {limit} characters.{room}",
        }
    }
    answers = decide(f"ORIGINAL TEXT:\n{body}", question, config["decider"]["backend"], config["decider"]["model"])["rewritten"]
    return [prefix + re.sub(r"^[•\-–\s]+", "", answer).strip() for answer in answers]


def _stems(text):
    return {word[:5] for word in normalize(text).split() if len(word) > 3 and word not in POST_STOPWORDS}


BROAD_WORDS = set("""data donnees donnee daten analyse analysis analyze analyser analyses analytics analytique
business solution solutions system systems process processes reporting report reports information projet project
projects service services platform platforms plateforme plateformes tool tools outil outils team teams equipe equipes
work travail support new nouveaux nouvelles management manage gestion""".split())


def _words(text):
    """Whole words with plurals folded in, so "Performed" never counts as "performance"."""
    found = set()
    for word in normalize(text).split():
        if len(word) <= 3 or word in POST_STOPWORDS:
            continue
        found.add(word[:-1] if word.endswith("s") and not word.endswith("ss") else word)
    return found


def phrases_for(text, block, phrases, limit=2):
    """Job phrases about something this bullet itself already describes, so using them stays truthful.
    At least half of a phrase's specific words must already be in the bullet."""
    own, own_words = normalize(text), _words(text)
    scored = []
    for phrase in phrases:
        specific = _words(phrase) - {word.rstrip("s") for word in BROAD_WORDS}
        if not specific or contains(own, phrase):
            continue
        share = len(specific & own_words) / len(specific)
        if share >= 0.5:
            scored.append((share, phrase))
    return [phrase for _, phrase in sorted(scored, reverse=True)[:limit]]


def tidy_case(new, phrases):
    """General phrases read in lowercase mid-sentence, the way a person would write them."""
    for phrase in phrases:
        if is_specific(phrase) or phrase == phrase.lower():
            continue
        new = re.sub(rf"(?<=[\w,;’'] ){re.escape(phrase)}", phrase.lower(), new, flags=re.I)
        new = re.sub(rf"(?<=[’'l]){re.escape(phrase)}", phrase.lower(), new, flags=re.I)
    return new


def only_appended(old, new):
    """True if the change just tacks words onto the end, which reads as keyword stuffing."""
    stem = old.rstrip(" .;")
    return new.startswith(stem) and len(new) > len(stem)


IRREGULAR_PAST = set("""built led wrote ran drove made grew won set began brought bought chose cut did drew fed found
gave got held kept knew laid left lent lost meant met paid put read rose saw sent shot sold spent spoke stood
taught thought told took understood went""".split())


def keeps_tense(old, new, language):
    """A bullet written in the past ("Développé", "Built") stays in the past."""
    first = lambda text: (re.findall(r"[^\W\d_]+", text) or [""])[0].lower()
    before, after = first(old), first(new)
    french_past = ("é", "i", "u", "is", "it", "ert")
    if language == "fr" and before.endswith(french_past) and not after.endswith(french_past):
        return False
    english_past = lambda word: word.endswith("ed") or word in IRREGULAR_PAST
    if language == "en" and english_past(before) and not english_past(after):
        return False
    return True


def strong_rewrites(job, parts, skills, wanted, lacking, language, config, rejected):
    """With a capable model, one request tailors the summary and bullets together. Returns the
    rewrites, and which skills could be left out to make room for ones the job asks for."""
    sections = {}
    for index, part in parts.items():
        sections.setdefault(part["role"], []).append(f"[{index}] (at most {part['room']} characters) {part['now']}")
    written = []
    for role, lines in sections.items():
        facts = next(part["elsewhere"] for part in parts.values() if part["role"] == role)
        written += [f"\n{role}", *lines]
        if facts:
            written += ["ALSO TRUE OF THIS JOB, FROM THEIR OTHER RESUMES:", *(f"- {fact}" for fact in facts)]
    proven = [f"- {keyword} (their own words: {proof})" for keyword, proof in wanted.items()]
    state = "\n".join([
        f"JOB POST:\n{job['text'][:12000]}", "\nRESUME PARTS THAT MAY CHANGE:", *written,
        f"\nSKILLS LIST: {skills or 'none'}",
        "\nKEYWORDS THEY CAN TRUTHFULLY USE:", *(proven or ["none"]),
        f"\nNEVER CLAIM: {', '.join(lacking) or 'nothing listed'}",
        f"WHAT TO HIGHLIGHT: {'; '.join(job.get('tips') or []) or 'the strongest matches'}",
        *(["\nREJECTED LAST TIME. Fix each one, or leave it out:"] if rejected else []),
        *(f"[{index}] {text}\n  Problem: {reason}" for index, (text, reason) in rejected.items()),
    ])
    question = {
        "edits": {
            "type": "edits",
            "instructions": f"You're an expert resume writer. Tailor this resume for the {job.get('title') or 'job'} "
            "role, so a recruiter or screening software sees the match right away. Rewrite the summary and up to "
            f"{MAX_REWRITES} bullets. Lead with the experience this job needs most, and say it in the post's own "
            "words wherever that stays true. Work in as many of the keywords as fit naturally, spelled exactly as "
            "listed, each where it's true and no more than twice in the whole resume. Each must be a real part of "
            "the sentence, never a label or an aside such as 'as data strategy'. A bullet may use only its own text and what's also true of that same "
            "job, never another job's. The summary may use any of the facts and keywords. You may replace up to "
            f"{MAX_REPLACED} bullets that matter least here with a more relevant true point about the same job. "
            "Don't replace a bullet that has a number, a result, or a tool the post asks for. Keep every claim "
            "exactly as strong as the facts: no bigger scope, seniority, results or impact, and don't turn helping "
            "into leading, or a skill into a job. When the post wants a tool they lack but they used an equivalent, "
            "name the kind of tool together with the one they used, such as 'cloud data warehouses (BigQuery)'. "
            "Write plainly and specifically, without buzzwords, lists of keywords or 'I'. Start each bullet with a "
            f"verb in the same tense as before, and keep its style. Write in {LANGUAGE_NAMES[language]}, and stay "
            "within each part's limit. Return only the parts you change, each with its [number].",
        },
        "leave_out": {
            "type": "list",
            "max": MAX_SKILLS_LEFT_OUT,
            "instructions": f"Up to {MAX_SKILLS_LEFT_OUT} items from the SKILLS LIST, copied exactly, that matter "
            "least for this job, least useful first. Choose soft skills, unrelated industries and repeats. Never "
            "choose a tool, a technical skill or anything the post asks for.",
        },
    }
    answers = decide(state, question, config["decider"]["backend"], config["decider"]["model"])
    found = {}
    for edit in answers["edits"]:
        if edit["index"] in parts:
            old = parts[edit["index"]]["old"]
            prefix = re.match(r"^[•\-–\s]*", old)[0]  # a bullet typed as text keeps its bullet
            found[edit["index"]] = match_ending(old, prefix + re.sub(r"^[•\-–\s]+", "", edit["text"]).strip())
    return found, answers["leave_out"]


def unsupported_claims(rewrites, parts, proofs, facts, config):
    """A separate check of new wording and of each keyword's proof, by a request that didn't write
    them. Returns {paragraph: the claim that goes too far}, and the keywords that aren't proven."""
    doubtful = {word: proof for word, proof in proofs.items() if not mentions(proof, word)}
    if not rewrites and not doubtful:
        return {}, []
    blocks = ["KEYWORDS AND THEIR PROOF:", *(f"- {word}: {proof}" for word, proof in doubtful.items())]
    for index, new in rewrites.items():
        part = parts[index]
        source = part["block"] if part["kind"] == "bullet" else "everything under ALL FACTS"
        blocks.append(f"[{index}] NEW TEXT: {new}\nITS FACTS: {part['old']}\n{source}")
    if any(parts[index]["kind"] == "summary" for index in rewrites):
        blocks.append(f"ALL FACTS (for a summary only):\n{facts}")
    state = "\n\n".join(blocks)
    question = {
        "problems": {
            "type": "edits",
            "instructions": "Check each NEW TEXT for a resume as a careful fact-checker. A bullet's only facts are "
            "listed right after it. List each text that states a skill, tool, task, result, number, scale or level "
            "of responsibility its facts don't show, or that makes something sound bigger than its facts do. For "
            "each, give its [number] as index, and in text the exact claim and why it goes too far. Translating, "
            "rewording with the same meaning and leaving things out are all fine. Return an empty list if every "
            "text is supported.",
        },
        "unproven": {
            "type": "list",
            "max": MAX_KEYWORDS,
            "instructions": "Each item under KEYWORDS AND THEIR PROOF, copied exactly, whose proof doesn't show this "
            "person has that skill. The same words, a true synonym, a translation, or something specific that "
            "belongs to that broader kind are all proof, such as BigQuery for cloud data platforms. A wider "
            "responsibility, a different tool or something merely related isn't, such as an analytics roadmap "
            "for data strategy. Return an empty list if all are proven.",
        },
    }
    answers = decide(state, question, config["decider"]["backend"], config["decider"]["model"])
    claims = {problem["index"]: problem["text"] for problem in answers["problems"] if problem["index"] in rewrites}
    return claims, [word for word in answers["unproven"] if word in doubtful]


def strong_edits(job, root, page, editable, keywords, proofs, current, facts, resumes, language, config):
    """Writes, checks, and gives rejected wording one chance to be fixed. Returns {paragraph: new
    text}, and the skills that could be left out."""
    skills = next((paragraph_text(body_paragraphs(root)[i]) for i, kind in editable.items() if kind == "skills"), "")
    paragraphs, known = body_paragraphs(root), normalize(facts)
    parts = {}
    top = {"heading": [], "bullets": {i: "" for i, kind in editable.items() if kind == "summary"}}
    for role in [top, *roles(root)]:
        elsewhere = [] if not role["heading"] else same_job_elsewhere(role["heading"], resumes)
        block = "\n".join([*role["heading"], *role["bullets"].values(), *elsewhere])
        for index in role["bullets"]:
            if editable.get(index) in ("bullet", "summary"):
                old = paragraph_text(paragraphs[index])
                parts[index] = {
                    "old": old, "now": old, "kind": editable[index], "role": "SUMMARY" if role is top else " / ".join(role["heading"]) or "OTHER",
                    "room": page.room(paragraphs[index]), "elsewhere": elsewhere,
                    "block": facts if editable[index] == "summary" else block,
                }
    wanted = {word: proofs[word] for word in keywords if proofs.get(word) and not mentions(current, word)}
    lacking = [word for word in keywords if not proofs.get(word) and not mentions(current, word)]
    budget, accepted, rejected, spare = LineBudget(page, root), {}, {}, []
    for attempt in range(2):
        passed = {}
        tried, leave_out = strong_rewrites(job, parts, skills, wanted, lacking, language, config, rejected)
        spare = spare or leave_out
        rejected = {}
        for index, new in tried.items():
            part = parts[index]
            used = lambda text: sum(mentions(text, word) for word in wanted)
            if new in (part["old"], part["now"]) or used(new) < used(part["now"]):
                continue
            reason = problem_with(part["old"], new, known, lacking, part["block"], keywords)
            extra = budget.change_in_lines(index, new)
            if not reason and part["kind"] == "bullet" and not keeps_tense(part["old"], new, language):
                reason = "it changes the verb's tense"
            if not reason and (extra is None or extra > 0):
                reason = f"it needs an extra line, so use at most {min(part['room'], len(new)) - 8} characters"
            if reason:
                rejected[index] = (new, reason)
            else:
                passed[index] = new
        claims, unproven = unsupported_claims(passed, parts, wanted if attempt == 0 else {}, facts, config)
        for index, claim in claims.items():
            rejected[index] = (passed.pop(index), f"its facts don't support this: {claim}")
        for word in unproven:  # kept out of the whole resume, including the skills list
            proofs[word] = ""
            wanted.pop(word)
            lacking.append(word)
            for index in [i for i in passed if mentions(passed[i], word) and not mentions(parts[i]["old"], word)]:
                rejected[index] = (passed.pop(index), f"nothing proves '{word}'")
        for index, new in passed.items():
            accepted[index] = parts[index]["now"] = new
        if not rejected:
            break

    gains = lambda i: sum(mentions(accepted[i], word) and not mentions(parts[i]["old"], word) for word in keywords)
    edits, replaced = {}, 0
    for index in sorted(accepted, key=lambda i: (parts[i]["kind"] != "summary", -gains(i))):
        is_new_point = parts[index]["kind"] == "bullet" and similar(parts[index]["old"], accepted[index]) < MIN_SIMILARITY
        if (not is_new_point or replaced < MAX_REPLACED) and budget.try_add(index, accepted[index]):
            edits[index] = accepted[index]
            replaced += is_new_point
    return edits, spare


def shorten(text, language, config):
    """Says the same thing in fewer words, to make room for a more important change elsewhere."""
    prefix = re.match(r"^[•\-–\s]*", text)[0]
    body = text[len(prefix):]
    question = {
        "shorter": {
            "type": "text",
            "instructions": f"Say exactly the same thing in about {int(len(body) * 0.75)} characters, keeping every "
            f"fact, number and tool, in {LANGUAGE_NAMES[language]}. Return only the new text.",
        }
    }
    answer = decide(f"ORIGINAL TEXT:\n{body}", question, config["decider"]["backend"], config["decider"]["model"])["shorter"]
    return prefix + re.sub(r"^[•\-–\s]+", "", answer).strip()


def rewrite_is_safe(old, new, kind, known, allowed, not_allowed, block="", keywords=()):
    """For the local model, which also can't grow a part much, reword it freely or add numbers."""
    if not new or new == old or len(new) > len(old) + GROWTH[kind] or similar(old, new) < MIN_SIMILARITY:
        return False
    if set(NUMBER.findall(new)) - set(NUMBER.findall(old)) or dropped_actions(old, new):
        return False
    return problem_with(old, new, known, not_allowed, block, keywords) is None


def similar(old, new):
    return difflib.SequenceMatcher(None, old.lower(), new.lower(), autojunk=False).ratio()


def problem_with(old, new, known, not_allowed, block="", keywords=()):
    """Why the code can't accept a rewrite, or None if it invents nothing and loses nothing that
    matters. `block` is everything known about the job a bullet belongs to."""
    facts = f"{old}\n{block}"
    numbers = set(NUMBER.findall(new))
    if numbers - set(NUMBER.findall(facts)):
        return f"it adds the number {min(numbers - set(NUMBER.findall(facts)))}, which isn't in this job's facts"
    if set(NUMBER.findall(old)) - numbers:
        return f"it loses the number {min(set(NUMBER.findall(old)) - numbers)}"
    old_plain, new_plain = normalize(old), normalize(new)
    for word in keywords:
        if mentions(old, word) and not mentions(new, word):
            return f"it loses '{word}', which the job asks for"
    old_words, new_words = _words(old), _words(new)
    for phrase in not_allowed:  # also catches a singular or reordered form of something they don't have
        specific = _words(phrase) - BROAD_WORDS
        if specific and specific <= new_words and not specific <= old_words:
            return f"it claims '{phrase}', which this person doesn't have"
    if (FIRST_PERSON & set(new_plain.split())) - set(old_plain.split()):
        return "it uses the first person"
    for word in re.findall(r"[^\W_][\w+#&.-]*", old):  # a named tool or acronym can't disappear
        if (word.isupper() and len(word) > 1 or normalize(word) in NAMED_TOOLS) and not mentions(new, word):
            return f"it loses {word}"
    sentence_starts = {match.end() for match in re.finditer(r"(^[•\-–\s]*|[.!?;:]\s+)", new)}
    for match in re.finditer(r"[^\W_][\w+#&.-]*", new):
        word = match.group()
        plain = normalize(word)
        if not plain or NUMBER.fullmatch(word) or mentions(facts, word):  # numbers are checked above
            continue
        if match.start() in sentence_starts and not (word.isupper() or plain in NAMED_TOOLS):
            continue  # a capital at the start of a sentence is just grammar
        named = plain in NAMED_TOOLS or word.isupper() or any(character.isdigit() or character in "+#" for character in word)
        if named:  # a named tool may appear only in a bullet whose job used it
            return f"nothing shows that {word} was part of this job"
        if word[0].isupper() and not contains(known, plain):
            return f"{word} isn't anywhere in this person's background"
    return None


FIRST_PERSON = {"i", "my", "me", "mine", "je", "mon", "ma", "mes", "moi", "ich", "mein", "meine"}


def dropped_actions(old, new):
    """Action verbs from the original that the rewrite lost, such as "maintained" in "Built and maintained"."""
    verb = r"\b[^\W\d_]+(?:ed|ing|é|ée|és|ées|i|u|ant)\b"
    before = {word.lower() for word in re.findall(verb, old)}
    after = normalize(new)
    return [word for word in before if len(word) > 4 and not contains(after, word) and word[:-2] not in after]


def adds_something(old, new, items):
    """True if the change brings in a keyword or idea the job asks for."""
    old_plain, new_plain = normalize(old), normalize(new)
    for item in items:
        if contains(new_plain, item) and not contains(old_plain, item):
            return True
        for word in normalize(item).split():
            if len(word) > 4 and word not in GENERIC_WORDS and contains(new_plain, word) and not contains(old_plain, word):
                return True
    return False


def match_ending(old, new):
    """Keeps the bullet's final punctuation the way the original has it."""
    stops = old.rstrip().endswith(".")
    if stops and not new.endswith("."):
        return new + "."
    if not stops and new.endswith("."):
        return new[:-1]
    return new


def add_to_skills(text, keywords, fits):
    """Adds as many keywords as fit without adding a line."""
    separator = _separator(text) or ", "
    ending = text[len(text.rstrip()):]
    current = text.rstrip()
    existing = [item for item in current.split(separator.strip()) if len(item.split()) > 1]
    titled = sum(all(word[:1].isupper() for word in item.split() if len(word) > 3) for item in existing)
    for keyword in keywords:
        # Match how the list is written, but a tool such as "dbt" stays "dbt"
        if keyword == keyword.lower() and normalize(keyword) not in NAMED_TOOLS:
            keyword = keyword.title() if titled * 2 > len(existing) else keyword.capitalize()
        longer = f"{current}{separator}{keyword}"
        if fits(longer + ending):
            current = longer
    return current + ending


def swap_into_skills(text, wanted, fits, spare, keywords):
    """Adds the keywords to the skills list. When it's full, items from `spare` make room, but
    named tools and anything the job asks for always stay."""
    separator = _separator(text) or ", "
    current = add_to_skills(text, wanted, fits)

    def is_tool(item):
        words = re.findall(r"[^\W_][\w+#.-]*", item)
        return len(words) < 2 or any(
            word.isupper() and len(word) > 1 or word[1:] != word[1:].lower() or normalize(word) in NAMED_TOOLS for word in words
        )

    listed = {item.strip() for item in text.split(separator.strip())}
    spare = [item for item in spare if item in listed and not is_tool(item) and not any(mentions(item, word) for word in keywords)]
    for keyword in wanted:
        trial = current
        while spare and not mentions(current, keyword):
            item = spare.pop(0)
            shorter = trial.replace(f"{separator}{item}", "", 1)
            trial = shorter if shorter != trial else trial.replace(f"{item}{separator}", "", 1)
            longer = add_to_skills(trial, [keyword], fits)
            if mentions(longer, keyword):
                current = longer
    return current


# ---------------------------------------------------------------- keeping it on one page

def line_group(page, paragraph):
    """Paragraphs in the same group have the same line height, so a line can move between them
    without changing the page's length."""
    spacing = paragraph.find(f"{W}pPr/{W}spacing")
    style = paragraph.find(f"{W}pPr/{W}pStyle")
    sizes = sorted({size for _, _, size, _ in page.pieces(paragraph)})
    return (
        etree.tostring(spacing) if spacing is not None else b"",
        style.get(f"{W}val") if style is not None else "",
        tuple(sizes),
    )


class LineBudget:
    """Tracks lines added and freed in each group. A group may never end up longer than before."""

    def __init__(self, page, root):
        self.page, self.paragraphs, self.used = page, body_paragraphs(root), {}

    def change_in_lines(self, index, text):
        original = self.paragraphs[index]
        trial = etree.fromstring(etree.tostring(original))
        set_paragraph_text(trial, text)
        before = self.page.line_count(original)
        after = self.page.line_count(trial, SAFETY_WIDTH)
        if before is None or after is None:  # the font can't be measured: no longer than before
            return 0 if len(text) <= len(paragraph_text(original)) else None
        return after - before

    def try_add(self, index, text):
        change = self.change_in_lines(index, text)
        if change is None or change > 1:
            return False
        group = line_group(self.page, self.paragraphs[index])
        if self.used.get(group, 0) + change > 0:
            return False
        self.used[group] = self.used.get(group, 0) + change
        return True


# ---------------------------------------------------------------- putting it together

def safe_name(text):
    return re.sub(r"\s+", " ", re.sub(r"[^\w .&()•-]", " ", text)).strip(" .-")[:90]


def full_name(name, source):
    """A profile may only have a first name. If the resume has the full one, recruiters should see it."""
    for line in profiles.read_resume(source).splitlines():
        line = line.strip()
        if name and normalize(line).startswith(f"{normalize(name)} ") and len(line.split()) <= 4 and not re.search(r"[\d@|,:]", line):
            return line
    return name


def output_paths(slug, job, source, profile):
    """Named the way recruiters expect, such as "Jane Doe - Data Analyst - Acme.docx"."""
    folder = profiles.profile_dir(slug) / "generated" / job["id"]
    folder.mkdir(parents=True, exist_ok=True)
    parts = [full_name(profile.get("name") or "", source), job.get("title") or "Resume", job.get("company")]
    stem = safe_name(" - ".join(part for part in parts if part)) or safe_name(source.stem)
    return folder, folder / f"{stem}.docx"


def local_edits(job, root, page, editable, keywords, usable, not_on_file, known, language, config):
    """The local model gets one small part at a time, with stricter checks. Returns {paragraph: new text}."""
    paragraphs = body_paragraphs(root)
    terms = post_terms(job["text"], keywords)
    blocks = role_blocks(root, editable)
    title = job.get("title")

    # Which paragraphs to rephrase: those given a keyword or tip, then the ones closest to the job
    candidates = {i: (paragraph_text(paragraphs[i]), kind) for i, kind in editable.items() if kind != "skills"}
    placement = plan_placement(usable + list(job.get("tips") or []), candidates, config)
    by_relevance = sorted(candidates, key=lambda i: jobs.similarity(job["text"], candidates[i][0]), reverse=True)
    summary = [i for i, (_, kind) in candidates.items() if kind == "summary"]
    chosen = list(dict.fromkeys(summary + list(placement) + by_relevance))[:MAX_REWRITES]

    truthful = [word for word in keywords if is_known(known, word)]
    duties = find_duties(job["text"], language, config)
    terms |= post_terms(" ".join(duties), [])
    proposals = []
    for index in chosen:
        old, kind = candidates[index]
        block = blocks.get(index, old)
        targets = placement.get(index, [])
        phrases = list(dict.fromkeys(
            [t for t in targets if len(t.split()) <= 4] + phrases_for(old, block, truthful) + phrases_for(old, block, duties, 1)
        ))[:3]
        ideas = [t for t in targets if len(t.split()) > 4][:1]
        if not phrases and not ideas:
            continue
        best = None
        for attempt in range(2):
            # The second try leaves less room, so the model trims minor words to fit the new ones in.
            limit = None if attempt == 0 else len(old) + 8
            for version in rewrite(old, kind, phrases, language, title, config, limit, ideas):
                new = match_ending(old, tidy_case(version, phrases))
                if not rewrite_is_safe(old, new, kind, known, usable, not_on_file, block, keywords) or only_appended(old, new):
                    continue
                if kind == "bullet" and not keeps_tense(old, new, language):
                    continue
                brought = [p for p in phrases if contains(normalize(new), p) and not contains(normalize(old), p)]
                gain = 3 * len(brought) + closeness(new, terms) - closeness(old, terms) + (2 if adds_something(old, new, ideas) else 0)
                if gain > 0 and (best is None or gain > best[0]):
                    best = (gain, index, new)
            if best:
                break
        if best:
            proposals.append(best)

    # Keep the most useful changes that fit, freeing lines from the least relevant bullets if needed
    budget = LineBudget(page, root)
    edits, waiting = {}, []
    for gain, index, new in sorted(proposals, reverse=True):
        if budget.try_add(index, new):
            edits[index] = new
        else:
            waiting.append((gain, index, new))
    if waiting:
        spare = [i for i in reversed(by_relevance) if i not in edits and candidates[i][1] == "bullet"]
        for index in spare[:MAX_SHORTENED]:
            old = candidates[index][0]
            short = match_ending(old, shorten(old, language, config))
            if (budget.change_in_lines(index, short) or 0) < 0 and rewrite_is_safe(
                old, short, "bullet", known, [], not_on_file, blocks.get(index, ""), keywords
            ) and keeps_tense(old, short, language) and budget.try_add(index, short):
                edits[index] = short
        for gain, index, new in waiting:
            if budget.try_add(index, new):
                edits[index] = new
    return edits


def generate(job, profile, slug, config):
    if not job.get("text"):
        raise TailorError("This older post wasn't saved in full. Paste it again to create a resume for it.")
    source, replaced = word_source(job, profile, slug)
    if not source.exists():
        raise TailorError(f"{source.name} can't be found anymore. Check your resumes in the Profile tab.")
    try:
        root = read_document(source)
    except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError) as error:
        raise TailorError(f"{source.name} couldn't be opened as a Word file.") from error
    paragraphs = body_paragraphs(root)
    editable = editable_paragraphs(root)
    if not editable:
        raise TailorError(f"{source.name} has a layout this can't safely edit, such as all its text in tables.")
    page = Page(source, root)
    if page.stored_pages and page.stored_pages > 1:
        raise TailorError(f"{source.name} is {page.stored_pages} pages long, so it can't be the base for a one-page resume.")

    # What the job asks for, and what the person can truthfully claim. The keywords are kept, so
    # making this resume again is measured against the same list.
    model_status.fell_back = False
    strong = config["decider"]["backend"] != "ollama"
    resume_text = "\n".join(paragraph_text(paragraph) for paragraph in paragraphs)
    language = jobs.language(resume_text)
    saved = (job.get("generated") or {}).get("keyword_list") or {}
    chosen = saved.get("words") if saved.get("language") == language else None
    if strong:
        resumes = profiles.load_resumes(profile, slug)
        facts = f"{profile_facts(profile)}\n\n{profiles.background(resumes, [source.name] if source.name in resumes else [])}"
        proofs = match_keywords(job["text"], facts, language, config, chosen)
        keywords = list(proofs)
        edits, spare = strong_edits(job, root, page, editable, keywords, proofs, resume_text, facts, resumes, language, config)
        usable = [word for word in keywords if proofs[word] and not mentions(resume_text, word)]
        not_on_file = [word for word in keywords if not proofs[word] and not mentions(resume_text, word)]
        covered = set()
        if model_status.fell_back:  # Claude stopped answering partway, so use the steps made for the local model
            local = dict(zip(("backend", "model"), LOCAL_FALLBACK))
            return {**generate(job, profile, slug, {**config, "decider": local}), "local_model": True}
    else:
        known = evidence_for(profile, slug)
        keywords = chosen or [word for word in find_keywords(job["text"], language, config) if is_skill(word)]
        missing = [word for word in keywords if not mentions(resume_text, word)]
        covered = already_covered(missing, resume_text, config)
        missing = [word for word in missing if word not in covered]
        usable = [word for word in missing if is_known(known, word)]
        not_on_file = [word for word in missing if not is_known(known, word)]
        proofs, spare = {}, []
        edits = local_edits(job, root, page, editable, keywords, usable, not_on_file, known, language, config)

    # Remaining keywords go in the skills list, as far as its lines allow
    leftovers = [word for word in usable if not mentions("\n".join([resume_text, *edits.values()]), word)]
    skills_index = next((i for i, kind in editable.items() if kind == "skills"), None)
    if leftovers and skills_index is not None:
        old = paragraph_text(paragraphs[skills_index])
        fits = lambda text: fits_same_lines(page, root, skills_index, text)
        longer = swap_into_skills(old, leftovers[:MAX_NEW_SKILLS], fits, spare, keywords)
        if longer != old:
            edits[skills_index] = longer

    folder, docx_path = output_paths(slug, job, source, profile)
    for old_file in folder.iterdir():
        old_file.unlink()
    build_copy(source, edits, docx_path)
    if format_differences(source, docx_path):
        docx_path.unlink(missing_ok=True)
        raise TailorError("The copy's format came out different, so it wasn't saved. Please try again.")

    final = "\n".join(paragraph_text(p) for p in body_paragraphs(read_document(docx_path)))
    added = [word for word in usable if mentions(final, word)]
    return {
        "name": docx_path.name,
        "based_on": source.name,
        "replaced": replaced,
        "changes": [
            {"before": paragraph_text(paragraphs[i]), "after": edits[i]} for i in sorted(edits)
        ],
        "keywords": len(keywords),
        "keyword_list": {"language": language, "words": keywords},
        "matched_before": len([word for word in keywords if mentions(resume_text, word) or word in covered]),
        "matched_after": len([word for word in keywords if mentions(final, word) or word in covered]),
        "added": added,
        "proof": {word: proofs[word] for word in added if proofs.get(word)},
        "not_added": [word for word in usable if word not in added],
        "not_on_file": not_on_file,
        "local_model": False,
    }


def generated_file(slug, job):
    """The saved file for a job, only ever by the name recorded for it."""
    name = (job.get("generated") or {}).get("name")
    if not name:
        return None
    path = profiles.profile_dir(slug) / "generated" / job["id"] / Path(name).name
    return path if path.exists() else None
