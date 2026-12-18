# Set up Job Decider

This guide is written so an AI assistant such as ChatGPT's Codex, Claude Code or Cursor can follow it, and so can a person. Assistants that read `AGENTS.md` find these rules there too. To have your assistant do it, paste this:

> Set up Job Decider from https://github.com/pafumat/job-decider on this computer by following its SETUP.md. Ask me which AI provider and model to use before choosing one, and let me do any sign-in or API key myself.

The whole setup is one command, `python3 start.py`. It installs the app's packages into a `.venv` folder inside the project, helps you connect an AI provider, tests it with one small request, and opens the app at http://127.0.0.1:8765.

## Rules for the AI assistant

1. **Let the person choose.** Show them the provider table below, then ask which provider and model to use. Don't choose for them, because it decides who receives their résumé and what they pay.
2. **Never handle secrets.** Don't ask for, read, print or store an API key, password or sign-in code, and don't open `.env`. The person signs in through their browser, or types the key into `start.py`'s hidden prompt in a terminal of their own.
3. **Ask before big or lasting changes.** Ask before installing software such as Python, Claude Code or Ollama, and before downloading an Ollama model, which is several gigabytes.
4. **Use the demo résumé for testing.** Test with `samples/demo-resume.txt` and the posts in `samples/jobs/`. The person uploads their own résumé when they're ready.

## Choose a provider

Start from what the person already pays for. A ChatGPT or Claude plan costs nothing extra.

| Provider | `--provider` | What the person needs | Cost | Where résumé text goes |
| --- | --- | --- | --- | --- |
| ChatGPT plan | `codex` | A ChatGPT Plus, Pro or Business plan, and OpenAI's [Codex CLI](https://developers.openai.com/codex/cli), signed in with `codex login` | Included in the plan, within its limits | OpenAI |
| Claude with a Claude subscription | `claude` | [Claude Code](https://code.claude.com/docs/en/setup), signed in with `claude auth login` | Included in a Pro, Max or Team plan, within its limits | Anthropic |
| Claude API | `anthropic` | An [Anthropic Console](https://platform.claude.com) account: sign in with `ant auth login`, or use an API key | Pay per use | Anthropic |
| OpenAI API | `openai` | An [OpenAI API key](https://platform.openai.com/api-keys). Separate from a ChatGPT plan | Pay per use | OpenAI |
| Ollama | `ollama` | [Ollama](https://ollama.com/download) and enough free memory for the model | Free | Nowhere: it stays on this computer |

### Models

Bigger models are more careful but slower, and they cost more or use a plan's limits faster. Prices are per million tokens of input / output, as of December 2026. Check the provider's pricing page for current prices.

| Provider | Model | Notes |
| --- | --- | --- |
| `codex` | `gpt-6.3-astra` | OpenAI's most capable, the best résumés, uses the plan's limits fastest |
| `codex` | `gpt-6.2-sol` | OpenAI's recommended model for Plus and Pro, fast and capable |
| `codex` | `gpt-6.1-terra` | Lighter on the plan's limits, less thorough |
| `codex` | `default` | Whichever model Codex recommends for the plan |
| `claude` | `opus` | Most capable, uses the plan's limits fastest |
| `claude` | `sonnet` | Fast and capable, the model this project was tuned with |
| `claude` | `haiku` | Quickest and lightest on limits, least thorough |
| `anthropic` | `claude-opus-5-5` | Most capable, $4 / $20 |
| `anthropic` | `claude-sonnet-5-5` | Fast and capable, $2 / $10 |
| `anthropic` | `claude-haiku-5-5` | Quickest and cheapest, $0.10 / $0.50 |
| `openai` | `gpt-6.2-astra` | OpenAI's flagship, $8 / $40 |
| `openai` | `gpt-6.2-sol` | $2 / $10 |
| `openai` | `gpt-6.1-terra` | $1 / $5 |
| `openai` | `gpt-6-luna` | Cheapest, $0.10 / $0.50, least thorough |
| `ollama` | `gemma4:latest` | The local model this project was tested with, a 9.6 GB download. Any other Ollama model also works |

For the best résumés, pick the most capable model the person can use: `gpt-6.3-astra`, `opus` or `claude-opus-5-5`. Any newer model name also works with `--model`. Grading one job takes 2 or 3 requests and tailoring one résumé takes 3 to 5, each with the job post and your résumé text.

## Steps

### 1. Check Python

```bash
python3 --version
```

It needs Python 3.11 or newer. If it's older or missing, install it from https://www.python.org/downloads/. On a Mac, `brew install python` also works. On Windows, use `py` instead of `python3` in the commands below.

### 2. Get the code

```bash
git clone https://github.com/pafumat/job-decider.git
```

```bash
cd job-decider
```

### 3. Connect the AI provider

The person can run this and answer the questions:

```bash
python3 start.py --setup
```

An assistant, which can't answer prompts, passes the person's choices instead:

```bash
python3 start.py --provider claude --model sonnet --check
```

`--check` stops after the test, without starting the app. The first run takes a minute or two while it installs the packages. It ends with `It works.` and exits with code 0. Any other ending says what's missing:

| Provider | If it says | The person does this |
| --- | --- | --- |
| `codex` | Codex isn't installed | Agrees to install it, then runs `curl -fsSL https://chatgpt.com/codex/install.sh \| sh` ([other ways](https://developers.openai.com/codex/cli)) |
| `codex` | Codex is signed out | Runs `codex login` and signs in with their ChatGPT account in the browser |
| `claude` | Claude Code isn't installed | Installs it from https://code.claude.com/docs/en/setup |
| `claude` | Claude Code is signed out | Runs `claude auth login` and approves in the browser |
| `anthropic` | The Claude API needs a sign-in | Runs `ant auth login` and approves in the browser ([install `ant`](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)). Or runs `python3 start.py --setup` in their own terminal and pastes an API key from https://platform.claude.com/settings/keys |
| `openai` | No OPENAI_API_KEY was found | Runs `python3 start.py --setup` in their own terminal and pastes a key from https://platform.openai.com/api-keys |
| `ollama` | Ollama isn't installed or isn't running | Installs it from https://ollama.com/download and opens the Ollama app |
| `ollama` | The model isn't downloaded yet | Agrees to the download, then runs `ollama pull gemma4:latest` |

Then run the same `--check` command again.

- **Claude API and Claude Code:** the Claude API is billed to the Anthropic Console account, separately from any claude.ai plan. If Claude Code warns that its own login is expiring or has ended, run `/login` in Claude Code before going on.
- **API keys:** they're saved only in the project's `.env` file, which only that user can read and git doesn't share.

### 4. Start the app

```bash
python3 start.py
```

It keeps running until Ctrl+C, so an assistant should start it in a separate terminal or in the background. It opens http://127.0.0.1:8765 in the browser. The app only accepts connections from the same computer.

### 5. Check that it works

```bash
curl -s http://127.0.0.1:8765/api/info
```

The answer should include `"ready": true` and the chosen model. In the browser, the first screen shows the model under the profile list, such as `AI: Claude, through Claude Code · sonnet`. To try it, create a profile with `samples/demo-resume.txt`, then paste a post from `samples/jobs/`.

## Later

- **Start it again:** `python3 start.py`
- **Change the provider or model:** `python3 start.py --setup`. The app picks up the change on its next request, without a restart.
- **Add a second model for when the first can't answer,** for example when a subscription's limit is reached. Add these lines under `[decider]` in `config.local.toml`:

  ```toml
  fallback_backend = "ollama"
  fallback_model = "gemma4:latest"
  ```

  Grades and résumés made by the second model say so on the page.
- **Settings:** `config.toml` holds the shared settings, such as the grading weights. `config.local.toml` holds this computer's own choices and overrides it. Neither file stores an API key.
- **Your data:** profiles, résumés and tailored copies stay in the project's `data/` folder, which git doesn't share.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `Job Decider needs Python 3.11 or newer` | Install a newer Python, then run `start.py` with it, for example `python3.13 start.py` |
| `Couldn't create .venv` on Debian or Ubuntu | `sudo apt install python3-venv`, then run it again |
| `Installing the packages failed` | Check the internet connection and run it again |
| The app stopped right away | Something else is using port 8765. Close it, or use another port: `JOB_DECIDER_PORT=8770 python3 start.py` |
| The page says `No AI model is set up yet` | `python3 start.py --setup` |
| A grade says the AI couldn't answer | The message says why, such as a signed-out account or a reached limit. `python3 start.py --check` tests the setup |
| `ant auth login` says it can't open a browser | Stop Job Decider first, because both use port 8765. Then run `ant auth login --no-browser --callback-port 8765` and open the link it prints |
