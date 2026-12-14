"""Step 2: prove the key and the model work before building on them.

    python scripts/check_model.py            # Anthropic (Haiku and Sonnet)
    python scripts/check_model.py --openai   # OpenAI, for stretch 12B

Looks up the newest Haiku model ID from the Models API (so we don't trust an ID
from memory), sends one tiny message, and prints the reply, the model ID and the
token counts. Costs a fraction of a cent. Run it on the Mac once .env has the key.

NOT RUN in the cloud draft: there's no API key here, on purpose.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import config


def newest(models, family: str):
    """Newest model whose ID contains `family`. The API lists newest first."""
    for m in models:
        if family in m.id:
            return m
    return None


def check_openai() -> int:
    """Stretch 12B: list OpenAI's mini models and send one tiny message.

    Needs `pip install openai` and OPENAI_API_KEY in .env (put it there yourself).
    """
    from common.errors import ConfigError
    from harness.providers import openai_client

    try:
        client = openai_client()
    except ConfigError as e:
        print(e)
        return 1
    ids = sorted((m.id for m in client.models.list()), reverse=True)
    minis = [i for i in ids if i.startswith("gpt-") and "mini" in i]
    print("OpenAI mini models:", ", ".join(minis[:10]) or "(none found)")
    current = config.MODELS["gpt-mini"]
    if current not in ids:
        print(f"  config.py has MODELS['gpt-mini'] = {current!r}, which isn't in the list. "
              f"Pick one of the above.")
        return 1
    r = client.chat.completions.create(
        model=current, max_completion_tokens=200,
        messages=[{"role": "user", "content": "Say hello in five words."}])
    print(f"Reply: {(r.choices[0].message.content or '').strip()}")
    print(f"Model: {r.model}  finish_reason: {r.choices[0].finish_reason}")
    print(f"Tokens: {r.usage.prompt_tokens} in / {r.usage.completion_tokens} out")
    return 0


def main(argv=None) -> int:
    if "--openai" in sys.argv[1:]:
        return check_openai()
    import anthropic
    from dotenv import load_dotenv

    load_dotenv(config.ENV_FILE)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY isn't set. Put it in .env (never in a chat), then rerun.")
        return 1
    client = anthropic.Anthropic()

    models = list(client.models.list(limit=100))
    haiku = newest(models, "haiku")
    if haiku is None:
        print("No Haiku model in the list. Models seen:", ", ".join(m.id for m in models))
        return 1
    print(f"Newest Haiku: {haiku.id}  ({haiku.display_name})")
    if haiku.id != config.MODELS["haiku"]:
        print(f"  config.py has {config.MODELS['haiku']!r}; change MODELS['haiku'] to {haiku.id!r}.")
    sonnet = newest(models, "sonnet")
    if sonnet and sonnet.id != config.MODELS["sonnet"]:
        print(f"  Newest Sonnet is {sonnet.id}; config.py has {config.MODELS['sonnet']!r}.")

    r = client.messages.create(
        model=haiku.id,
        max_tokens=200,
        messages=[{"role": "user", "content": "Say hello in five words."}],
    )
    reply = "".join(b.text for b in r.content if b.type == "text").strip()
    print(f"Reply: {reply}")
    print(f"Model: {r.model}")
    print(f"Tokens: {r.usage.input_tokens} in / {r.usage.output_tokens} out")
    return 0


if __name__ == "__main__":
    from scripts._cli import run_main
    run_main(main)
