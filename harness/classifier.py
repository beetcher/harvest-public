"""The router's tiny classifier (step 17, R3): one short model call for unclear messages only.

`make_classifier(client)` returns a function `classify(text) -> ClassifierResult`. The model may only
answer with a label (help, search or refuse). Anything else comes back as label None, which the router
treats as "search". The message is quoted as data inside <message> tags (a closing tag in the text is
defanged), capped at config.ROUTER_MAX_CHARS, and sent with no tools, a tiny max_tokens and a short
timeout. Errors are not hidden here: they are raised, and the router turns any error into "search".

This is the only place the router can spend money, and it spends a few hundred input tokens.
"""

import re

import config
from harness.router import ClassifierResult

LABELS = ("help", "search", "refuse")


def load_prompt(name: str | None = None) -> str:
    text = config.prompt_path(name or config.ROUTER_PROMPT).read_text()
    return text.replace("{{ARCHIVE_DATE_RANGE}}", config.ARCHIVE_DATE_RANGE)


def quote(text: str) -> str:
    """The user's message as data: capped, and unable to close its own tag."""
    clipped = (text or "")[:config.ROUTER_MAX_CHARS]
    clipped = re.sub(r"</?\s*message\s*>", "[tag removed]", clipped, flags=re.I)
    return f"<message>{clipped}</message>"


def parse_label(answer) -> str | None:
    """"help", " Help. ", "HELP\\n" -> "help". Anything that isn't exactly one label -> None."""
    if not isinstance(answer, str):
        return None
    word = answer.strip().strip(".!\"'`*").lower()
    return word if word in LABELS else None


def _text(response) -> str:
    blocks = getattr(response, "content", None) or []
    return "".join(getattr(b, "text", "") or "" for b in blocks if getattr(b, "type", None) == "text")


def make_classifier(client=None, model: str | None = None, prompt: str | None = None):
    """`client` is an Anthropic client (or a test stand-in); None means make the real one on first use
    (a missing key then raises a readable error, which the router treats as "search")."""
    state = {"client": client}

    def classify(text: str) -> ClassifierResult:
        if state["client"] is None:
            from harness import providers
            state["client"] = providers.anthropic_client()
        response = state["client"].messages.create(
            model=model or config.ROUTER_MODEL, max_tokens=config.ROUTER_MAX_TOKENS,
            system=load_prompt(prompt), messages=[{"role": "user", "content": quote(text)}],
            timeout=config.ROUTER_TIMEOUT)
        usage = getattr(response, "usage", None)
        return ClassifierResult(parse_label(_text(response)),
                                int(getattr(usage, "input_tokens", 0) or 0),
                                int(getattr(usage, "output_tokens", 0) or 0))

    return classify


def cost(result: ClassifierResult, model: str | None = None) -> float | None:
    """Dollars for one classifier call, or None if the model's price isn't known."""
    return config.cost_usd(model or config.ROUTER_MODEL, result.input_tokens, result.output_tokens)
