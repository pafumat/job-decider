"""Browser interface for Job Decider. The portfolio launch binds only to loopback."""
import base64
import binascii
import datetime as dt
import hashlib
import ipaddress
import json
import os
import re
import socket
import subprocess
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import jobs
import profiles
import route
import tailor
import decider
from decider import DeciderError

ROOT = Path(__file__).parent
PORT = int(os.environ.get("JOB_DECIDER_PORT") or 8765)  # another port if 8765 is taken
MIN_POST_CHARS = 200
MAX_UPLOAD_BYTES = 8_000_000
MAX_BODY_BYTES = 40_000_000
MAX_FAILED_PINS = 5
LOCKOUT_SECONDS = 60
HOST_RE = re.compile(r"^\[?([^\[\]]+)\]?:(\d+)$")
PIN_RE = re.compile(r"\d{4,6}")
MODELS = {
    "haiku": {"name": "Haiku", "id": "claude-haiku-5-5"},
    "sonnet": {"name": "Sonnet", "id": "claude-sonnet-5-5"},
    "opus": {"name": "Opus", "id": "claude-opus-5-5"},
}
# Lets a page left open on a phone notice that the app was updated.
PAGE_VERSION = hashlib.sha1((ROOT / "index.html").read_bytes()).hexdigest()[:12]
failed_pins = {}


def lan_address():
    """The Mac's network name and current IP address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))  # picks a route without sending anything
            ip = probe.getsockname()[0]
    except OSError:
        ip = None
    try:  # the name other devices can find, which can differ from this Mac's own hostname
        found = subprocess.run(["/usr/sbin/scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=5)
        host = found.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        host = ""
    host = host or socket.gethostname().removesuffix(".local")
    return f"{host}.local", ip


def host_allowed(host_header):
    """Only this Mac's own addresses. Stops a page on another site from reaching this server."""
    match = HOST_RE.match(host_header or "")
    if not match or match.group(2) != str(PORT):
        return False
    hostname = match.group(1)
    if hostname in ("127.0.0.1", "localhost", "::1") or hostname.endswith(".local"):
        return True
    try:
        return ipaddress.ip_address(hostname).is_private
    except ValueError:
        return False


def decode_upload(item):
    """Checks one uploaded file. Returns (filename, content, text)."""
    try:
        content = base64.b64decode(item.get("content_base64", ""), validate=True)
    except (binascii.Error, ValueError, AttributeError) as error:
        raise profiles.ResumeError("That file didn't upload properly. Please try again.") from error
    if len(content) > MAX_UPLOAD_BYTES:
        raise profiles.ResumeError("That file is too large (the limit is 8 MB).")
    name, text = profiles.check_upload(item.get("filename", "resume"), content)
    return name, content, text


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-App-Version", PAGE_VERSION)
        self.end_headers()
        self.wfile.write(data)

    def is_local(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def signed_in(self, slug):
        """The profile, if this request may use it. Otherwise replies with an error."""
        profile = profiles.load(slug)
        if not profile:
            self.reply(404, {"error": "That profile doesn't exist anymore."})
            return None
        if self.is_local():
            return profile
        token = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
        if profiles.check_token(profile, token):
            return profile
        self.reply(401, {"error": "Please sign in again.", "sign_in": True})
        return None

    # ------------------------------------------------------------ reading

    def do_GET(self):
        if not host_allowed(self.headers.get("Host")):
            self.reply(403, {"error": "Forbidden"})
            return
        try:
            self.route_get()
        except Exception:
            traceback.print_exc()
            self.reply(500, {"error": "Something went wrong. Please try again."})

    def route_get(self):
        parts = urlsplit(self.path)
        query = parse_qs(parts.query, keep_blank_values=True)
        slug = query.get("profile", [None])[0]
        if "pin" in query:  # only the previous version of the page sends this
            self.reply(401, {"error": "This page is out of date. Please reload it, then choose your name again."})
        elif parts.path == "/":
            page = (ROOT / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(page)
        elif parts.path == "/api/info":
            self.reply(200, {"is_local": self.is_local(), "ai": decider.describe(profiles.load_config()["decider"])})
        elif parts.path == "/api/profiles":
            self.reply(200, profiles.list_all())
        elif parts.path == "/api/resume":
            profile = self.signed_in(slug)
            if profile:
                self.send_tailored_resume(slug, query.get("id", [None])[0])
        elif parts.path in ("/api/me", "/api/jobs", "/api/applications", "/api/export"):
            profile = self.signed_in(slug)
            if profile:
                self.send_personal(parts.path, slug, profile)
        else:
            self.reply(404, {"error": "Not found"})

    def send_personal(self, path, slug, profile):
        config = profiles.load_config()
        today = dt.date.today()
        if path == "/api/me":
            self.reply(200, profiles.public(profile, slug))
        elif path == "/api/jobs":
            self.reply(200, jobs.todays_list(config, slug, today, profile))
        elif path == "/api/applications":
            self.reply(200, jobs.applications(slug, today, profile, config))
        else:
            data = ("﻿" + jobs.applications_csv(slug, today, profile, config)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="job-applications.csv"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def send_tailored_resume(self, slug, job_id):
        job = jobs.load_decisions(slug).get(job_id)
        path = tailor.generated_file(slug, job) if job else None
        if not path:
            self.reply(404, {"error": "That resume isn't available anymore. Generate it again."})
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(path.name)}")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # ------------------------------------------------------------ changing

    def do_POST(self):
        if not host_allowed(self.headers.get("Host")):
            self.reply(403, {"error": "Forbidden"})
            return
        if self.headers.get("Content-Type") != "application/json":
            self.reply(415, {"error": "Expected JSON"})
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY_BYTES:
            self.close_connection = True
            self.reply(413, {"error": "That's too much to upload at once."})
            return
        try:
            body = json.loads(self.rfile.read(length) or "{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            self.reply(400, {"error": "That request couldn't be read."})
            return
        handler = {
            "/api/signup": self.sign_up, "/api/login": self.log_in, "/api/route": self.pick_model,
            "/api/profile": self.update_profile, "/api/pin": self.change_pin,
            "/api/notes": self.change_notes, "/api/resumes": self.add_resumes,
            "/api/resumes/remove": self.drop_resume, "/api/rebuild": self.rebuild,
            "/api/profile/delete": self.delete_profile, "/api/jobs": self.add_job,
            "/api/regrade": self.regrade, "/api/feedback": self.give_feedback,
            "/api/status": self.set_status, "/api/resume": self.generate_resume, "/api/rename": self.rename_job,
        }.get(self.path)
        if not handler:
            self.reply(404, {"error": "Not found"})
            return
        try:
            handler(body)
        except DeciderError as error:
            self.reply(503, {"error": f"The AI model couldn't answer. {error}"})
        except (profiles.ResumeError, tailor.TailorError) as error:
            self.reply(400, {"error": str(error)})
        except Exception:
            traceback.print_exc()
            self.reply(500, {"error": "Something went wrong. Please try again."})

    def sign_up(self, body):
        """Nothing is saved until every part has worked, so a failure leaves no broken profile."""
        pin = str(body.get("pin") or "").strip()
        if pin and not PIN_RE.fullmatch(pin):
            self.reply(400, {"error": "The PIN should be 4 to 6 digits."})
            return
        if not pin and not self.is_local():
            self.reply(400, {"error": "Choose a PIN, so only you can open your profile from this device."})
            return
        pasted = str(body.get("text") or "").strip()
        uploads = [decode_upload(item) for item in body.get("files", []) if isinstance(item, dict)]
        texts = [text for _, _, text in uploads] + ([pasted] if pasted else [])
        if not any(len(text) >= 50 for text in texts):
            self.reply(400, {"error": "Add your resume, as a file or as pasted text."})
            return
        built = profiles.read_from_resumes(texts, profiles.load_config())
        slug, profile = profiles.create(built, pin)
        for name, content, _ in uploads:
            profiles.save_resume(slug, name, content)
        if pasted:
            profiles.save_resume(slug, "Pasted resume.txt", pasted.encode())
        token = profiles.new_token(slug, profile) if pin else None
        self.reply(200, {"id": slug, "name": profile["name"], "token": token})

    def log_in(self, body):
        slug = body.get("profile")
        profile = profiles.load(slug)
        if not profile:
            self.reply(404, {"error": "That profile doesn't exist anymore."})
            return
        if self.is_local():
            self.reply(200, {"id": slug, "name": profile["name"], "token": None})
            return
        if not profile.get("pin_hash"):
            self.reply(403, {"error": "This profile has no PIN yet. Add one in its Profile tab on the Mac."})
            return
        attempt = (self.client_address[0], slug)
        fails, locked_until = failed_pins.get(attempt, (0, 0))
        if time.time() < locked_until:
            self.reply(429, {"error": "Too many wrong PINs. Please wait a minute and try again."})
            return
        if not profiles.check_pin(profile, body.get("pin")):
            fails += 1
            failed_pins[attempt] = (0, time.time() + LOCKOUT_SECONDS) if fails >= MAX_FAILED_PINS else (fails, 0)
            self.reply(403, {"error": "Wrong PIN."})
            return
        failed_pins.pop(attempt, None)
        self.reply(200, {"id": slug, "name": profile["name"], "token": profiles.new_token(slug, profile)})

    def update_profile(self, body):
        slug = body.get("profile")
        profile = self.signed_in(slug)
        if not profile:
            return
        updates = {field: str(body[field]).strip() for field in profiles.EDITABLE if field in body}
        if "name" in updates and not updates["name"]:
            self.reply(400, {"error": "Your profile needs a name."})
            return
        if "level" in updates and updates["level"] not in profiles.LEVELS:
            self.reply(400, {"error": "Unknown career level."})
            return
        if any(profile.get(field) != value for field, value in updates.items()):
            profile.update(updates)
            profiles.changed(profile)
            profiles.save(slug, profile)
        self.reply(200, profiles.public(profile, slug))

    def change_pin(self, body):
        slug = body.get("profile")
        profile = self.signed_in(slug)
        if not profile:
            return
        pin = str(body.get("pin") or "").strip()
        if not PIN_RE.fullmatch(pin):
            self.reply(400, {"error": "The PIN should be 4 to 6 digits."})
            return
        profiles.set_pin(profile, pin)
        token = profiles.new_token(slug, profile)  # saves it too
        self.reply(200, {"token": None if self.is_local() else token})

    def change_notes(self, body):
        slug = body.get("profile")
        profile = self.signed_in(slug)
        if not profile:
            return
        action = body.get("action")
        if action == "add":
            done = profiles.add_note(profile, body.get("text", ""), "you")
        elif action == "edit":
            done = profiles.edit_note(profile, body.get("id"), body.get("text", ""))
        elif action == "remove":
            done = profiles.remove_note(profile, body.get("id"))
        else:
            done = None
        if not done:
            self.reply(400, {"error": "That couldn't be changed. It may be empty or already in your profile."})
            return
        profiles.save(slug, profile)
        self.reply(200, profiles.public(profile, slug))

    def add_resumes(self, body):
        slug = body.get("profile")
        profile = self.signed_in(slug)
        if not profile:
            return
        uploads = [decode_upload(item) for item in body.get("files", []) if isinstance(item, dict)]
        pasted = str(body.get("text") or "").strip()
        if not uploads and not pasted:
            self.reply(400, {"error": "Choose a file first."})
            return
        for name, content, _ in uploads:
            profiles.save_resume(slug, name, content)
        if pasted:
            profiles.save_resume(slug, "Pasted resume.txt", pasted.encode())
        profiles.changed(profile)  # grades read the resumes, so the saved ones are out of date
        profiles.save(slug, profile)
        self.reply(200, profiles.public(profile, slug))

    def drop_resume(self, body):
        slug = body.get("profile")
        profile = self.signed_in(slug)
        if not profile:
            return
        if len(profiles.resume_names(profile, slug)) <= 1:
            self.reply(400, {"error": "Keep at least one resume. Add the new one first."})
            return
        if not profiles.remove_resume(profile, slug, body.get("name", "")):
            self.reply(404, {"error": "That resume isn't here anymore."})
            return
        profiles.changed(profile)
        profiles.save(slug, profile)
        self.reply(200, profiles.public(profile, slug))

    def rebuild(self, body):
        """Re-reads the resumes. Skills and notes already in the profile are kept."""
        slug = body.get("profile")
        profile = self.signed_in(slug)
        if not profile:
            return
        resumes = profiles.load_resumes(profile, slug)
        if not resumes:
            self.reply(400, {"error": "Add a resume first."})
            return
        built = profiles.read_from_resumes([r["text"] for r in resumes.values()], profiles.load_config())
        with profiles.LOCK:
            profile = profiles.load(slug)  # it may have changed while the model was reading
            profiles.refresh(profile, built)
            profiles.save(slug, profile)
        self.reply(200, profiles.public(profile, slug))

    def delete_profile(self, body):
        slug = body.get("profile")
        if self.signed_in(slug):
            profiles.delete(slug)
            self.reply(200, {"ok": True})

    def add_job(self, body):
        slug = body.get("profile")
        profile = self.signed_in(slug)
        if not profile:
            return
        text = str(body.get("text") or "").strip()
        if len(text) < MIN_POST_CHARS:
            self.reply(400, {"error": "This looks too short. Paste the full job post."})
            return
        days_ago, applicants = body.get("days_ago"), body.get("applicants")
        for number in (days_ago, applicants):
            if number is not None and (not isinstance(number, int) or isinstance(number, bool) or number < 0):
                self.reply(400, {"error": "Days and applicants should be whole numbers."})
                return
        config = profiles.load_config()
        today = dt.date.today()
        title, company = body.get("title"), body.get("company")
        job = jobs.load_decisions(slug).get(hashlib.sha1(text.encode()).hexdigest()[:8])
        already_added = job is not None
        if already_added and (jobs.clean_name(title) or jobs.clean_name(company)):
            job = jobs.rename(slug, job, title or job.get("title"), company or job.get("company"))
        if not already_added:
            resumes = profiles.load_resumes(profile, slug)
            if not resumes:
                self.reply(400, {"error": "Add a resume in your Profile tab first."})
                return
            job = jobs.evaluate(
                text, config, profile, resumes, today, body.get("url"), days_ago, applicants, title=title, company=company
            )
            jobs.save_decision(slug, job)
            if jobs.load_outcomes(slug).get(job["id"], {}).get("status") == "skip":
                jobs.save_outcome(slug, job["id"], jobs.ACTIVE, today)
        self.reply(200, {**jobs.present(job, config, today, profile), "already_added": already_added})

    def regrade(self, body):
        slug = body.get("profile")
        profile = self.signed_in(slug)
        if not profile:
            return
        job = jobs.load_decisions(slug).get(body.get("id"))
        if not job or not job.get("text"):
            self.reply(400, {"error": "This older post wasn't saved in full, so it can't be re-graded."})
            return
        config = profiles.load_config()
        today = dt.date.today()
        resumes = profiles.load_resumes(profile, slug)
        if not resumes:
            self.reply(400, {"error": "Add a resume in your Profile tab first."})
            return
        fresh = jobs.evaluate(job["text"], config, profile, resumes, today, previous=job)
        with profiles.LOCK:
            latest = jobs.load_decisions(slug)[job["id"]]  # it may have changed while the model was grading
            fresh["id"] = job["id"]
            fresh |= jobs.name_job(fresh, latest)
            if latest.get("generated"):
                fresh["generated"] = latest["generated"]
            jobs.save_decision(slug, fresh)
        self.reply(200, jobs.present(fresh, config, today, profile))

    def generate_resume(self, body):
        """Makes a tailored copy of a resume. Skills the person confirms join their profile first."""
        slug = body.get("profile")
        profile = self.signed_in(slug)
        if not profile:
            return
        job = jobs.load_decisions(slug).get(body.get("id"))
        if not job:
            self.reply(400, {"error": "Unknown job."})
            return
        confirmed = [" ".join(str(word).split())[:60] for word in body.get("confirmed", [])[:10] if str(word).strip()]
        if confirmed:
            profile["skills"] = ", ".join(part for part in [profile["skills"], *confirmed] if part)
            profiles.changed(profile)
            profiles.save(slug, profile)
        config = profiles.load_config()
        made = tailor.generate(jobs._normalize(job), profile, slug, config)
        with profiles.LOCK:
            latest = jobs.load_decisions(slug)[job["id"]]  # it may have changed in the meantime
            latest["generated"] = made
            jobs.save_decision(slug, latest)
        self.reply(200, made)

    def rename_job(self, body):
        slug = body.get("profile")
        profile = self.signed_in(slug)
        if not profile:
            return
        job = jobs.load_decisions(slug).get(body.get("id"))
        if not job:
            self.reply(400, {"error": "Unknown job."})
            return
        job = jobs.rename(slug, job, body.get("title"), body.get("company"))
        self.reply(200, jobs.present(job, profiles.load_config(), dt.date.today(), profile))

    def give_feedback(self, body):
        slug = body.get("profile")
        profile = self.signed_in(slug)
        if not profile:
            return
        job_id, direction = body.get("id"), body.get("direction")
        comment = " ".join(str(body.get("comment") or "").split())[:500]
        if job_id not in jobs.load_decisions(slug) or direction not in ("too_high", "too_low"):
            self.reply(400, {"error": "Unknown job or feedback."})
            return
        config = profiles.load_config()
        jobs.save_feedback(slug, job_id, direction, comment, dt.date.today())
        facts = profiles.facts_in_comment(direction, comment, config) if comment else []
        with profiles.LOCK:
            profile = profiles.load(slug)  # it may have changed while the model was reading
            notes = [profiles.add_note(profile, fact, "learned", "From your comment on a grade") for fact in facts]
            learned = [note for note in notes if note] + profiles.learn_patterns(profile, jobs.signals(slug), config)
            profiles.save(slug, profile)
        self.reply(200, {"learned": learned, "version": profile["version"]})

    def set_status(self, body):
        slug = body.get("profile")
        profile = self.signed_in(slug)
        if not profile:
            return
        job = jobs.load_decisions(slug).get(body.get("id"))
        status = body.get("status")
        if not job or status not in jobs.STATUSES:
            self.reply(400, {"error": "Unknown job or status."})
            return
        config = profiles.load_config()
        today = dt.date.today()
        was = jobs.verdict(jobs._normalize(job), config, today, profile)[0]
        jobs.save_outcome(slug, job["id"], status, today, was)
        learned = profiles.learn_patterns(profile, jobs.signals(slug), config)
        profiles.save(slug, profile)
        self.reply(200, {"learned": learned, "version": profile["version"]})

    def pick_model(self, body):
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            self.reply(400, {"error": "Paste a prompt first."})
            return
        answers = route.choose(prompt, route.load_config())
        self.reply(200, {**MODELS[answers["tier"]], "why": answers["why"]})

    def log_message(self, format, *args):
        """One line per request, without query strings, to show whether a device got through."""
        if format.startswith('"%s" %s'):
            # A request that can't be read, such as https:// instead of http://, has no path.
            path = urlsplit(getattr(self, "path", "") or "").path or "(unreadable request)"
            print(f"{time.strftime('%H:%M:%S')} {self.client_address[0]} {self.command or '-'} {path} {args[1]}", flush=True)


def main():
    profiles.upgrade_all(profiles.load_config())
    print(f"Job Decider: http://127.0.0.1:{PORT}", flush=True)
    with ThreadingHTTPServer(("127.0.0.1", PORT), Handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
