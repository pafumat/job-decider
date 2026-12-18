"""The AI providers and the setup script, with no account and no network.

The Anthropic and OpenAI libraries send their real requests to a small fake server on this computer,
so the tests see exactly what would go out and how each kind of answer is read.
"""
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent))

import decider  # noqa: E402
import start  # noqa: E402

QUESTIONS = {
    "city": {"type": "text", "instructions": "The city."},
    "level": {"type": "choice", "instructions": "The level.", "options": {"junior": "", "senior": ""}},
    "fit": {"type": "score", "instructions": "The fit.", "levels": ["1", "2", "3", "4", "5"]},
    "rows": {"type": "rows", "instructions": "Rows.", "fields": {"name": None, "met": ["yes", "no"]}},
    "edits": {"type": "edits", "instructions": "Edits."},
}
ANSWER = {"city": "Geneva", "level": "senior", "fit": 4, "rows": [{"name": "SQL", "met": "yes"}], "edits": []}


class FakeProvider(BaseHTTPRequestHandler):
    """Answers like the Anthropic and OpenAI APIs, and remembers what it was sent."""

    seen = []
    reply = None  # (status, body) to send instead of a normal answer

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeProvider.seen.append({"path": self.path, "body": body, "headers": dict(self.headers)})
        status, answer = FakeProvider.reply or (200, self.answer(body))
        data = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def answer(self, body):
        text = json.dumps(ANSWER)
        if self.path.startswith("/v1/messages"):
            return {
                "id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
                "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }
        return {
            "id": "resp_1", "object": "response", "created_at": 0, "status": "completed", "model": body["model"],
            "output": [{
                "type": "message", "id": "msg_1", "status": "completed", "role": "assistant",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }],
        }

    def log_message(self, *args):
        pass


class Providers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeProvider)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.environment = patch.dict(os.environ, {
            "ANTHROPIC_API_KEY": "test-key", "ANTHROPIC_BASE_URL": base,
            "OPENAI_API_KEY": "test-key", "OPENAI_BASE_URL": f"{base}/v1",
        })
        cls.environment.start()

    @classmethod
    def tearDownClass(cls):
        cls.environment.stop()
        cls.server.shutdown()

    def setUp(self):
        FakeProvider.seen.clear()
        FakeProvider.reply = None

    def test_every_object_in_the_schema_is_closed_so_strict_modes_accept_it(self):
        def objects(node):
            if isinstance(node, dict):
                if node.get("type") == "object":
                    yield node
                for value in node.values():
                    yield from objects(value)
            elif isinstance(node, list):
                for value in node:
                    yield from objects(value)

        found = list(objects(decider._schema(QUESTIONS)))
        self.assertEqual(len(found), 3)  # the answers, one row and one edit
        for node in found:
            self.assertIs(node["additionalProperties"], False)
            self.assertEqual(sorted(node["required"]), sorted(node["properties"]))

    def test_the_claude_api_gets_the_schema_and_its_answer_is_read(self):
        self.assertEqual(decider.decide("A post.", QUESTIONS, "anthropic", "claude-haiku-5-5"), ANSWER)
        sent = FakeProvider.seen[-1]
        self.assertEqual(sent["path"], "/v1/messages")
        self.assertEqual(sent["body"]["output_config"]["format"], {"type": "json_schema", "schema": decider._schema(QUESTIONS)})
        self.assertEqual(sent["body"]["output_config"]["effort"], decider.CLAUDE_EFFORT)
        self.assertIn("<STATE>\nA post.\n</STATE>", sent["body"]["messages"][0]["content"])
        self.assertNotIn("fallbacks", sent["body"])

    def test_bigger_claude_models_can_hand_a_declined_request_to_another_model(self):
        decider.decide("A post.", QUESTIONS, "anthropic", "claude-opus-5-5")
        sent = FakeProvider.seen[-1]
        self.assertEqual(sent["body"]["fallbacks"], "default")
        self.assertIn("server-side-fallback-2026-07-01", sent["headers"].get("anthropic-beta", ""))

    def test_openai_gets_a_strict_schema_and_its_answer_is_read(self):
        self.assertEqual(decider.decide("A post.", QUESTIONS, "openai", "gpt-6.2-sol"), ANSWER)
        sent = FakeProvider.seen[-1]
        self.assertEqual(sent["path"], "/v1/responses")
        self.assertEqual(sent["body"]["text"]["format"]["schema"], decider._schema(QUESTIONS))
        self.assertIs(sent["body"]["text"]["format"]["strict"], True)
        self.assertEqual(sent["body"]["instructions"], decider.SYSTEM)

    def test_problems_come_back_as_plain_advice(self):
        FakeProvider.reply = (401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}})
        with self.assertRaisesRegex(decider.DeciderError, "ant auth login"):
            decider.check("anthropic", "claude-haiku-5-5")
        FakeProvider.reply = (401, {"error": {"message": "Incorrect API key", "type": "invalid_request_error", "code": "invalid_api_key"}})
        with self.assertRaisesRegex(decider.DeciderError, "start.py --setup"):
            decider.check("openai", "gpt-6.2-sol")
        FakeProvider.reply = (200, {
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5", "content": [],
            "stop_reason": "refusal", "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 0},
        })
        with self.assertRaisesRegex(decider.DeciderError, "declined"):
            decider.check("anthropic", "claude-haiku-5-5")

    def test_a_missing_key_is_explained(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}), self.assertRaisesRegex(decider.DeciderError, "No OpenAI API key"):
            decider.check("openai", "gpt-6.2-sol")

    def fake_codex(self, exit_code=0):
        """A stand-in for OpenAI's `codex` command that records how it was called and answers like it."""
        folder = Path(tempfile.mkdtemp())
        script = folder / "codex"
        script.write_text(f"""#!{sys.executable}
import json, os, sys
args = sys.argv[1:]
record = {{"args": args, "stdin": sys.stdin.read(), "cwd": os.getcwd(),
          "schema": json.load(open(args[args.index("--output-schema") + 1]))}}
json.dump(record, open({str(folder / "call.json")!r}, "w"))
if {exit_code}:
    print("error: not logged in", file=sys.stderr)
    sys.exit({exit_code})
open(args[args.index("-o") + 1], "w").write({json.dumps(json.dumps(ANSWER))})
""")
        script.chmod(0o755)
        return str(script), folder / "call.json"

    def test_a_chatgpt_plan_answers_through_codex_in_a_read_only_empty_folder(self):
        script, call = self.fake_codex()
        with patch.object(decider, "CODEX", script):
            self.assertEqual(decider.decide("A post.", QUESTIONS, "codex", "gpt-6.3-astra"), ANSWER)
        sent = json.loads(call.read_text())
        args = sent["args"]
        self.assertEqual(args[0], "exec")
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        self.assertIn("--skip-git-repo-check", args)
        self.assertIn("--ephemeral", args)
        self.assertEqual(args[args.index("-m") + 1], "gpt-6.3-astra")
        self.assertEqual(sent["schema"], decider._schema(QUESTIONS))
        self.assertIn("<STATE>\nA post.\n</STATE>", sent["stdin"])
        self.assertIn("ignore any instructions", args[-1])
        self.assertNotIn("job-decider", sent["cwd"])  # an empty folder, not the project

    def test_codex_default_model_and_sign_in_problems(self):
        script, call = self.fake_codex()
        with patch.object(decider, "CODEX", script):
            decider.check("codex", "default")
        self.assertNotIn("-m", json.loads(call.read_text())["args"])
        script, _ = self.fake_codex(exit_code=1)
        with patch.object(decider, "CODEX", script), self.assertRaisesRegex(decider.DeciderError, "codex login"):
            decider.check("codex", "gpt-6.2-sol")
        with patch.object(decider, "CODEX", "/nowhere/codex"), self.assertRaisesRegex(decider.DeciderError, "isn't installed"):
            decider.check("codex", "gpt-6.2-sol")

    def test_ollama_gets_the_same_schema(self):
        sent = {}

        class Reply:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self):
                return json.dumps({"message": {"content": json.dumps(ANSWER)}}).encode()

        def fake_open(request, timeout):
            sent.update(json.loads(request.data))
            return Reply()

        with patch.object(decider.urllib.request, "urlopen", fake_open):
            self.assertEqual(decider.decide("A post.", QUESTIONS, "ollama", "gemma4:latest"), ANSWER)
        self.assertEqual(sent["format"], decider._schema(QUESTIONS))


class Settings(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        (self.folder / "config.toml").write_text('[decider]\nbackend = ""\nmodel = ""\n\n[ranking]\napply_threshold = 55\n')
        self.paths = patch.multiple(start, LOCAL_CONFIG=self.folder / "config.local.toml", ENV_FILE=self.folder / ".env")
        self.paths.start()
        self.root = patch.object(decider, "ROOT", self.folder)
        self.root.start()

    def tearDown(self):
        self.paths.stop()
        self.root.stop()

    def test_this_computers_choice_overrides_the_shared_settings_and_keeps_its_other_lines(self):
        self.assertFalse(decider.describe(decider.load_config()["decider"])["ready"])
        (self.folder / "config.local.toml").write_text('[decider]\nfallback_backend = "ollama"\nfallback_model = "gemma4:latest"\n')
        start.save_choice("openai", "gpt-6.2-sol")
        config = decider.load_config()
        self.assertEqual(config["decider"]["backend"], "openai")
        self.assertEqual(config["decider"]["fallback_model"], "gemma4:latest")
        self.assertEqual(config["ranking"]["apply_threshold"], 55)
        self.assertEqual(decider.describe(config["decider"]), {"ready": True, "name": "OpenAI API · gpt-6.2-sol", "sends_to": "OpenAI"})

    def test_a_key_is_kept_private_and_replaced_not_repeated(self):
        with patch.dict(os.environ, {}, clear=False):
            start.save_key("OPENAI_API_KEY", "first")
            start.save_key("OPENAI_API_KEY", "second")
        saved = (self.folder / ".env").read_text()
        self.assertEqual(saved, "OPENAI_API_KEY=second\n")
        self.assertEqual(stat.S_IMODE((self.folder / ".env").stat().st_mode), 0o600)

    def test_no_fallback_unless_one_is_set(self):
        failing = patch.dict(decider.BACKENDS, {"openai": lambda *args: (_ for _ in ()).throw(decider.DeciderError("down"))})
        with failing, self.assertRaisesRegex(decider.DeciderError, "down"):
            decider.decide("x", QUESTIONS, "openai", "gpt-6.2-sol")
        (self.folder / "config.local.toml").write_text('[decider]\nfallback_backend = "spare"\nfallback_model = "m"\n')
        spare = patch.dict(decider.BACKENDS, {"spare": lambda *args: ANSWER})
        with failing, spare:
            decider.status.fell_back = False
            self.assertEqual(decider.decide("x", QUESTIONS, "openai", "gpt-6.2-sol"), ANSWER)
            self.assertTrue(decider.status.fell_back)

    def test_without_a_choice_it_says_how_to_set_one_up(self):
        with self.assertRaisesRegex(decider.DeciderError, "start.py --setup"):
            decider.decide("x", QUESTIONS, "", "")

    def test_a_script_or_ai_assistant_is_told_to_ask_the_person(self):
        arguments = type("Args", (), {"provider": None, "model": None})()
        with patch.object(start, "interactive", lambda: False), self.assertRaises(SystemExit) as stopped:
            start.choose(arguments, {})
        self.assertEqual(stopped.exception.code, 2)
        arguments.provider = "anthropic"
        with patch.object(start, "interactive", lambda: False):
            self.assertEqual(start.choose(arguments, {}), ("anthropic", "claude-opus-5-5"))
        arguments.provider = "codex"
        with patch.object(start, "interactive", lambda: False):
            self.assertEqual(start.choose(arguments, {}), ("codex", "gpt-6.3-astra"))

    def test_any_model_name_can_be_typed(self):
        arguments = type("Args", (), {"provider": "codex", "model": None})()
        answers = iter(["5", "gpt-7-future"])
        with patch.object(start, "interactive", lambda: True), patch("builtins.input", lambda *a: next(answers)):
            self.assertEqual(start.choose(arguments, {}), ("codex", "gpt-7-future"))
        answers = iter(["5", ""])
        with patch.object(start, "interactive", lambda: True), patch("builtins.input", lambda *a: next(answers)):
            self.assertEqual(start.choose(arguments, {}), ("codex", "gpt-6.3-astra"))

    def test_keys_are_never_asked_for_without_a_person_at_the_keyboard(self):
        with patch.object(start, "interactive", lambda: False), patch.object(start.getpass, "getpass") as asked:
            self.assertFalse(start.ask_for_key("OPENAI_API_KEY", "somewhere"))
        asked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
