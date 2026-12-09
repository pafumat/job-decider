"""Pick the cheapest Claude model likely to handle a prompt."""
import decider
from decider import decide

TIERS = ["haiku", "sonnet", "opus"]
QUESTIONS = {
    "tier": {
        "type": "choice",
        "instructions": (
            "Choose the cheapest Claude model that would do this request well. "
            "Judge the difficulty of the work, not the length of the request."
        ),
        "options": {
            "haiku": "Quick facts, short translations, reformatting, simple extraction, small one-step edits.",
            "sonnet": "Everyday work such as writing, ordinary coding, debugging one issue, SQL, "
            "data analysis and summarizing long documents.",
            "opus": "Hard reasoning or high stakes, such as system architecture, changes across a "
            "whole codebase, subtle bugs, multi-step research and legal or financial judgment.",
        },
    },
    "why": {
        "type": "text",
        "instructions": "In one or two short sentences, say what about this specific request "
        "calls for that tier: what a cheaper tier would likely get wrong or miss, or why a "
        "pricier tier would be wasted on it. Be concrete about this request, not generic.",
    },
}


def load_config():
    """The [router] settings if there are any, otherwise the same model as everything else."""
    config = decider.load_config()
    return config.get("router") or config["decider"]


def choose(prompt, config):
    """Returns {"tier": "haiku"|"sonnet"|"opus", "why": "..."}."""
    return decide(f"REQUEST:\n{prompt[:4000]}", QUESTIONS, config["backend"], config["model"])
