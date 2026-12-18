# Instructions for AI assistants

Job Decider grades job posts against a person's résumés and makes tailored Word résumés that claim only what their own résumés prove. These rules apply to any assistant working in this repository, such as ChatGPT's Codex, Claude Code or Cursor.

## Setting it up for someone

Follow [SETUP.md](SETUP.md). In short:

1. **Ask which plan or provider they have**, and which model they want, before running anything that sends data. A ChatGPT plan (`--provider codex`) or a Claude plan (`--provider claude`) costs them nothing extra. For the best résumés, suggest the most capable model they can use: `gpt-6.3-astra`, `opus` or `claude-opus-5-5`.
2. **Run** `python3 start.py --provider <provider> --model <model> --check`. It installs everything into `.venv`, checks the sign-in and sends one small test request. Exit code 0 means it works. Code 1 prints what's missing. Code 2 means no provider was given.
3. **Start it** with `python3 start.py` in a separate terminal or in the background, then check that `curl -s http://127.0.0.1:8765/api/info` says `"ready": true`.

## Rules

- **Never handle secrets.** Don't ask for, read, print or store an API key, password or sign-in code, and don't open `.env`. The person signs in through the browser (`codex login`, `claude auth login`, `ant auth login`) or types a key into `start.py --setup` in their own terminal.
- **Ask before installing** software (Python, Codex, Claude Code, Ollama) or downloading a model.
- **Test with fictional data:** `samples/demo-resume.txt` and `samples/jobs/`. The person uploads their real résumé themselves.
- **Résumés must stay true.** When changing the tailoring code in `tailor.py`, keep the checks that stop invented skills, numbers, tools and employers. A keyword is added only with proof from the person's own resumes or profile.
- **Run the tests** after any code change: `.venv/bin/python -m unittest discover -s tests`. They need no account or network.
