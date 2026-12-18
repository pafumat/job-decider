# Job Decider

**An evidence-based assistant for deciding which jobs to apply for and tailoring a résumé without inventing experience.**

Paste a job description and upload a résumé. Job Decider compares requirements with your evidence, explains its recommendation, and can produce a tailored Word copy for you to review. It never submits an application.

> **Start here:** [Run it in a few minutes](#quick-start) · [Walk through a fictional case](docs/walkthrough.md) · [Read the architecture and trade-offs](docs/architecture.md)

## Quick start

You need Python 3.11+ and one AI provider. A **ChatGPT plan** (Plus, Pro, Business) or a **Claude plan** works with no extra cost. The OpenAI or Claude API, or a free local model with Ollama, also work.

```bash
git clone https://github.com/pafumat/job-decider.git
```

```bash
cd job-decider && python3 start.py
```

`start.py` installs what the app needs into the project's `.venv` folder, asks which plan or provider you have and which model to use, helps you sign in, tests it with one small request, and opens the app at http://127.0.0.1:8765. Run it again to start the app another time, or use `python3 start.py --setup` to switch models.

**Setting up with an AI assistant?** Paste this into ChatGPT's Codex, Claude Code, Cursor or a similar tool:

> Set up Job Decider from https://github.com/pafumat/job-decider on this computer by following its SETUP.md. Ask me which AI provider and model to use before choosing one, and let me do any sign-in or API key myself.

[SETUP.md](SETUP.md) has the provider and model choices, costs, and fixes for common problems.

## What this project demonstrates

| Capability | Implementation |
| --- | --- |
| LLM orchestration | A ChatGPT plan through Codex, Claude Code, the Claude API, the OpenAI API or local Ollama, all held to the same JSON schema, with optional fallback and separate model checks on the hosted-model tailoring path ([`decider.py`](decider.py), [`tailor.py`](tailor.py)) |
| Explainable analytics | Requirement-level matching with extra weight for must-haves; configurable scoring factors and explicit rejection rules ([`jobs.py`](jobs.py), [`config.toml`](config.toml)) |
| Document engineering | PDF and DOCX text extraction, Word XML edits on a copy, evidence checks and font-metric estimates to avoid adding lines ([`profiles.py`](profiles.py), [`tailor.py`](tailor.py)) |
| Product workflow | Browser UI, editable preference signals, application status, follow-up prompts and CSV export ([`index.html`](index.html), [`app.py`](app.py)) |
| Quality and evaluation | Offline regression tests, fictional postings and expected labels. Tests cover ranking rules, rejected edits, file handling and HTTP flows ([`tests/`](tests/), [`samples/`](samples/)) |

## How it works

1. **Extract:** The model reads the posting and résumé text and classifies each requirement as met, partial or unmet.
2. **Rank:** Python combines those judgments with factors such as recency, seniority and competition. The result shows the factors rather than presenting a score as a probability of getting hired.
3. **Tailor:** The app proposes edits to a Word copy. Deterministic checks screen for unsupported claims, invented numbers and changes to locked fields. With a hosted model (OpenAI or Claude), a separate verification request goes to the same model; the Ollama path relies on heuristics. You review the result before using it.
4. **Track:** Update the application status and record feedback. Repeated signals can update editable profile preferences; this is not model retraining.

## Try it

After `python3 start.py`, create a profile with the [fictional demo résumé](samples/demo-resume.txt), then paste a fictional posting from `samples/jobs/`. For document editing, upload a fictional Word résumé instead; PDF is sufficient for grading, not editing. **With a hosted provider, extracted résumé text and job posts are sent to that provider. Use a fictional résumé for a demo, or Ollama to keep everything on your computer.** The first screen shows which model is in use. Font discovery uses macOS paths; on other operating systems layout checks may be limited. Inspect the final Word document before sending it.

**No model or account needed for tests:**

```bash
python -m unittest discover -s tests -q
```

The tests exercise model-dependent paths with controlled responses. The labeled samples are small, hand-authored examples, not a benchmark or evidence of real-world accuracy.

## Privacy and limitations

- Private profiles, résumés and outputs live under `data/` and are excluded from this repository. The portfolio build listens only on loopback and is **not** designed to be deployed as a public multi-user service.
- Removing a profile from the UI moves its files to `data/deleted/`. That does not erase them or existing backups under `data/backups/`.
- With OpenAI or Claude, relevant job, profile and résumé text goes to that provider. To keep inference on your machine, choose Ollama. API keys entered in `start.py` are saved only in `.env`, and your provider choice in `config.local.toml`; git shares neither.
- Checks reduce the chance of unsupported wording; they don’t guarantee factual correctness or exact rendering in every Word environment. The app is decision support, not an automated hiring or application system.
