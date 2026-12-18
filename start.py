#!/usr/bin/env python3
"""Sets up Job Decider and starts it. Run it any time: it only does what's still missing.

  python3 start.py                  set up if needed, then start the app and open it in the browser
  python3 start.py --setup          choose the AI provider and model again
  python3 start.py --check          check the setup with one small request, without starting the app
  python3 start.py --provider openai --model gpt-6.2-sol
                                    choose without questions (for scripts and AI assistants)
  python3 start.py --no-browser     start without opening the browser

It uses only Python's own library until the app's .venv exists, so it runs on a fresh computer.
"""
import argparse
import getpass
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
INSTALLED = VENV / ".installed-requirements"
LOCAL_CONFIG = ROOT / "config.local.toml"
ENV_FILE = ROOT / ".env"
URL = f"http://127.0.0.1:{os.environ.get('JOB_DECIDER_PORT') or 8765}"
OLLAMA_TAGS = "http://localhost:11434/api/tags"

CHOICES = {
    "codex": {
        "title": "I have a ChatGPT plan (Plus, Pro, Business): uses it through OpenAI's Codex, no extra cost",
        "models": [
            ("gpt-6.3-astra", "GPT-6.3 Astra: OpenAI's most capable, best results, uses your plan's limits fastest"),
            ("gpt-6.2-sol", "GPT-6.2 Sol: OpenAI's recommended model for Plus and Pro, fast and capable"),
            ("gpt-6.1-terra", "GPT-6.1 Terra: lighter on your limits, less thorough"),
            ("default", "Whichever model Codex recommends for your plan"),
        ],
    },
    "claude": {
        "title": "I have a Claude plan (Pro, Max, Team): uses it through Claude Code, no extra cost",
        "models": [
            ("opus", "Opus: most capable, uses your plan's limits fastest"),
            ("sonnet", "Sonnet: fast and capable, the model this project was tuned with"),
            ("haiku", "Haiku: quickest and lightest on your limits, least thorough"),
        ],
    },
    "anthropic": {
        "title": "I have an Anthropic Console account: Claude API, paid per use (sign in with `ant auth login` or a key)",
        "models": [
            ("claude-opus-5-5", "Claude Opus 5.5: most capable, $4 / $20 per million tokens in / out"),
            ("claude-sonnet-5-5", "Claude Sonnet 5.5: fast and capable, $2 / $10"),
            ("claude-haiku-5-5", "Claude Haiku 5.5: quickest and cheapest, $0.10 / $0.50, least thorough"),
        ],
    },
    "openai": {
        "title": "I have an OpenAI API key: OpenAI API, paid per use (separate from a ChatGPT plan)",
        "models": [
            ("gpt-6.2-astra", "GPT-6.2 Astra: OpenAI's flagship, $8 / $40 per million tokens in / out"),
            ("gpt-6.2-sol", "GPT-6.2 Sol: $2 / $10"),
            ("gpt-6.1-terra", "GPT-6.1 Terra: $1 / $5"),
            ("gpt-6-luna", "GPT-6 Luna: cheapest, $0.10 / $0.50, least thorough"),
        ],
    },
    "ollama": {
        "title": "None of these: Ollama, free, runs on this computer, nothing is sent anywhere (slower, less thorough)",
        "models": [("gemma4:latest", "Gemma 4: the local model this project was tested with, a 9.6 GB download")],
    },
}


def say(text=""):
    print(text, flush=True)


def stop(text, code=1):
    say(f"\n{text}")
    sys.exit(code)


def interactive():
    return sys.stdin.isatty() and sys.stdout.isatty()


def ask_yes(question):
    """Only a person at a keyboard can say yes. Anything else counts as no."""
    if not interactive():
        return False
    return input(f"{question} [Y/n] ").strip().lower() in ("", "y", "yes")


# ---------------------------------------------------------------- step 1: Python and the app's own packages

def check_python():
    if sys.version_info < (3, 11):
        stop(
            f"Job Decider needs Python 3.11 or newer, and this is Python {sys.version.split()[0]}.\n"
            "Install a newer one from https://www.python.org/downloads/ (on a Mac, `brew install python` also works),\n"
            "then run this file with it, for example: python3.13 start.py"
        )


def install_packages():
    """A .venv folder inside the project, so nothing is installed for the whole computer."""
    wanted = hashlib.sha256((ROOT / "requirements.txt").read_bytes()).hexdigest()
    if PYTHON.exists() and INSTALLED.exists() and INSTALLED.read_text().strip() == wanted:
        return
    if not PYTHON.exists():
        say("Creating the app's own Python environment in .venv ...")
        made = subprocess.run([sys.executable, "-m", "venv", str(VENV)])
        if made.returncode or not PYTHON.exists():
            stop("Couldn't create .venv. On Debian or Ubuntu, install it with: sudo apt install python3-venv")
    say("Installing the app's packages (about a minute the first time) ...")
    pip = [str(PYTHON), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", str(ROOT / "requirements.txt")]
    if subprocess.run(pip).returncode:
        stop("Installing the packages failed. Check the internet connection, then run this again.")
    INSTALLED.write_text(wanted)


def in_project_venv():
    return Path(sys.prefix).resolve() == VENV.resolve()


# ---------------------------------------------------------------- step 2: the AI provider and model

def choose(args, current):
    """The provider and model from the command line, or asked of the person. Nothing is guessed."""
    provider = args.provider
    if not provider:
        if not interactive():
            say("No AI provider is chosen yet. Ask the person which one they want, then run one of these:")
            for key, choice in CHOICES.items():
                say(f"  python3 start.py --provider {key}    # {choice['title']}")
            stop("Add --model NAME to pick a model. The choices are listed in SETUP.md.", 2)
        say("\nWhich of these do you already have? Job Decider uses it to read job posts and your résumé,")
        say("so your résumé text and job posts are sent to that provider, except with Ollama.")
        keys = list(CHOICES)
        for number, key in enumerate(keys, 1):
            mark = "  (current)" if key == current.get("backend") else ""
            say(f"  {number}. {CHOICES[key]['title']}{mark}")
        provider = keys[pick(len(keys), keys.index(current["backend"]) + 1 if current.get("backend") in keys else 1) - 1]
    models = CHOICES[provider]["models"]
    model = args.model
    if not model and provider == "ollama":
        models = installed_ollama_models() or models
    if not model:
        if not interactive() or len(models) == 1:
            model = models[0][0]
        else:
            say("\nWhich model? The most capable ones write the best résumés, but are slower and cost more.")
            for number, (name, about) in enumerate(models, 1):
                say(f"  {number}. {name}  {about}")
            say(f"  {len(models) + 1}. Another model: type its name")
            number = pick(len(models) + 1, 1)
            model = models[number - 1][0] if number <= len(models) else input("Model name: ").strip() or models[0][0]
    return provider, model


def pick(count, default):
    while True:
        answer = input(f"Type a number from 1 to {count} [{default}]: ").strip()
        if not answer:
            return default
        if answer.isdigit() and 1 <= int(answer) <= count:
            return int(answer)


def installed_ollama_models():
    try:
        with urllib.request.urlopen(OLLAMA_TAGS, timeout=3) as response:
            names = [model["name"] for model in json.load(response).get("models", [])]
    except (OSError, ValueError):
        return []
    tested = [(name, "the model this project was tested with") for name in names if name == "gemma4:latest"]
    return tested + [(name, "already downloaded") for name in names if name != "gemma4:latest"]


def save_key(name, value):
    """Keeps an API key in .env, which only this user can read and git never shares."""
    lines = [line for line in (ENV_FILE.read_text().splitlines() if ENV_FILE.exists() else []) if not line.startswith(f"{name}=")]
    lines.append(f"{name}={value}")
    descriptor = os.open(ENV_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as file:
        file.write("\n".join(lines) + "\n")
    os.chmod(ENV_FILE, 0o600)
    os.environ[name] = value


def ask_for_key(name, where):
    if not interactive():
        say(f"No {name} was found. Only the person should handle it: they can run `python3 start.py --setup`")
        say(f"in their own terminal and paste the key there. Keys are made at {where}")
        return False
    say(f"\nPaste your {name} from {where}")
    say("It's saved only in .env on this computer, which isn't shared. Typing is hidden.")
    value = getpass.getpass("Key: ").strip()
    if not value:
        return False
    save_key(name, value)
    return True


def get_ready(provider, model):
    """Signs in, finds a key, or downloads the model, with the person's agreement. True if ready to test."""
    if provider == "codex":
        import decider
        if not (shutil.which("codex") or Path(decider.CODEX).exists()):
            say("OpenAI's Codex command isn't installed. It's what lets Job Decider use a ChatGPT plan.")
            say("Install it with OpenAI's installer: curl -fsSL https://chatgpt.com/codex/install.sh | sh")
            say("(see https://developers.openai.com/codex/cli), then sign in with: codex login")
            return False
        if subprocess.run([decider.CODEX, "login", "status"], capture_output=True).returncode == 0:
            return True
        if ask_yes("Codex is signed out. Sign in now with your ChatGPT account in the browser?"):
            subprocess.run([decider.CODEX, "login"])
            return True
        say("Codex is signed out. The person signs in with their ChatGPT account by running: codex login")
        return False
    if provider == "claude":
        import decider
        if not (shutil.which("claude") or Path(decider.CLAUDE).exists()):
            say("Claude Code isn't installed. Install it from https://code.claude.com/docs/en/setup")
            say("then sign in with: claude auth login")
            return False
        status = subprocess.run([decider.CLAUDE, "auth", "status"], capture_output=True, text=True)
        signed_in = '"loggedIn": true' in status.stdout
        if not signed_in and ask_yes("Claude Code is signed out. Sign in now in your browser?"):
            subprocess.run([decider.CLAUDE, "auth", "login", "--claudeai"])
            return True
        if not signed_in:
            say("Claude Code is signed out. The person signs in with: claude auth login")
            return False
        return True
    if provider == "anthropic":
        if os.environ.get("ANTHROPIC_API_KEY") or ant_signed_in():
            return True
        say("\nThe Claude API needs a sign-in. The easiest is in the browser, with Anthropic's `ant` command:")
        say("  ant auth login     (install `ant`: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)")
        say("Or use an API key. Use of the API is billed to your Anthropic Console account, separately from a")
        say("claude.ai plan. If Claude Code ever says its own login expired, run /login there before going on.")
        return ask_yes("Paste an API key instead?") and ask_for_key("ANTHROPIC_API_KEY", "https://platform.claude.com/settings/keys")
    if provider == "openai":
        return bool(os.environ.get("OPENAI_API_KEY")) or ask_for_key("OPENAI_API_KEY", "https://platform.openai.com/api-keys")
    if not shutil.which("ollama"):
        say("Ollama isn't installed. Install it from https://ollama.com/download, open it, then run this again.")
        return False
    names = [name for name, _ in installed_ollama_models()]
    if not names and not ollama_running():
        say("Ollama is installed but not running. Open the Ollama app, or run `ollama serve`, then run this again.")
        return False
    if model not in names:
        if not ask_yes(f"Download {model} now? Large models take a while."):
            say(f"The model isn't downloaded yet. The person can download it with: ollama pull {model}")
            return False
        if subprocess.run(["ollama", "pull", model]).returncode:
            return False
    return True


def ant_signed_in():
    if not shutil.which("ant"):
        return False
    shown = subprocess.run(["ant", "auth", "status"], capture_output=True, text=True).stdout
    return bool(re.search(r"\(active\)\s*\*", shown))


def ollama_running():
    try:
        urllib.request.urlopen(OLLAMA_TAGS, timeout=3).close()
        return True
    except OSError:
        return False


def test_model(provider, model):
    import decider
    say(f"\nTesting {model} with one small request ...")
    started = time.time()
    try:
        answer = decider.check(provider, model)
    except decider.DeciderError as error:
        say(f"It didn't work: {error}")
        return False
    say(f"It works. The model answered \"{answer}\" in {time.time() - started:.0f} seconds.")
    return True


def save_choice(provider, model):
    """config.local.toml holds this computer's own choices. Other settings already in it are kept."""
    import tomllib
    settings = tomllib.loads(LOCAL_CONFIG.read_text()) if LOCAL_CONFIG.exists() else {}
    settings.setdefault("decider", {}).update(backend=provider, model=model)
    lines = ["# This computer's own settings, written by start.py. Safe to edit. Not shared by git.", ""]
    for section, values in settings.items():
        lines += [f"[{section}]", *(f"{key} = {json.dumps(value)}" for key, value in values.items()), ""]
    LOCAL_CONFIG.write_text("\n".join(lines))


# ---------------------------------------------------------------- step 3: the app

def already_running():
    try:
        with urllib.request.urlopen(f"{URL}/api/info", timeout=2) as response:
            return "ai" in json.load(response)
    except (OSError, ValueError):
        return False


def run_app(open_browser):
    if already_running():
        say(f"Job Decider is already running at {URL}")
        if open_browser:
            webbrowser.open(URL)
        return
    app = subprocess.Popen([str(PYTHON), str(ROOT / "app.py")], cwd=ROOT)
    for _ in range(60):
        if already_running() or app.poll() is not None:
            break
        time.sleep(0.25)
    if app.poll() is not None:
        stop("The app stopped right away. The lines above say why. If the port is busy, close what uses it,\n"
             "or use another one, for example: JOB_DECIDER_PORT=8770 python3 start.py")
    say(f"\nJob Decider is running at {URL}  (press Ctrl+C here to stop it)")
    if open_browser:
        webbrowser.open(URL)
    try:
        app.wait()
    except KeyboardInterrupt:
        app.terminate()
        say("\nStopped.")


def main():
    parser = argparse.ArgumentParser(description="Set up Job Decider and start it.")
    parser.add_argument("--setup", action="store_true", help="choose the AI provider and model again")
    parser.add_argument("--provider", choices=list(CHOICES), help="the AI provider, without being asked")
    parser.add_argument("--model", help="the model name, without being asked")
    parser.add_argument("--check", action="store_true", help="test the setup with one small request, then stop")
    parser.add_argument("--no-browser", action="store_true", help="don't open the browser")
    args = parser.parse_args()

    check_python()
    install_packages()
    if not in_project_venv():
        sys.exit(subprocess.call([str(PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]]))

    sys.path.insert(0, str(ROOT))
    import decider
    current = decider.load_config()["decider"]
    if args.setup or args.provider or args.model or not decider.describe(current)["ready"]:
        provider, model = choose(args, current)
        if not get_ready(provider, model) or not test_model(provider, model):
            stop("The setup isn't finished. Fix the problem above, then run: python3 start.py --setup")
        save_choice(provider, model)
        sends_to = decider.PROVIDERS[provider]["sends_to"]
        say(f"Saved: {decider.describe({'backend': provider, 'model': model})['name']}.")
        say(f"Your résumé text and job posts will be sent to {sends_to}." if sends_to else "Everything stays on this computer.")
    elif args.check:
        provider, model = current["backend"], current["model"]
        if not get_ready(provider, model) or not test_model(provider, model):
            stop("The check failed. Fix the problem above, or choose again with: python3 start.py --setup")
    if args.check:
        say("Setup checked. Start the app with: python3 start.py")
        return
    run_app(not args.no_browser)


if __name__ == "__main__":
    main()
