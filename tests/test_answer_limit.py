"""The answer length limit is Todd's setting: saved, checked against the model's most, and used."""
import pytest

from frontend import answer


def test_limit_is_saved_checked_and_streamed_when_large(tmp_path):
    f = tmp_path / "settings.json"
    assert answer.reply_limit(f) == answer.REPLY_MAX_TOKENS
    assert answer.set_reply_limit(f, "8000") == 8000 and answer.reply_limit(f) == 8000
    for bad in (0, answer.MODEL_MAX_TOKENS + 1, "lots"):
        with pytest.raises(ValueError):
            answer.set_reply_limit(f, bad)
    assert answer.reply_limit(f) == 8000

    used = []

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            return "streamed"

    class Messages:
        def create(self, **kw):
            used.append(("create", kw["max_tokens"]))
            return "plain"

        def stream(self, **kw):
            used.append(("stream", kw["max_tokens"]))
            return Stream()

    client = type("C", (), {"messages": Messages()})()
    mat = {"text": "q"}
    assert answer.call(client, "anthropic", "m", mat, limit=8000) == "plain"
    assert answer.call(client, "anthropic", "m", mat, limit=64000) == "streamed"
    assert used == [("create", 8000), ("stream", 64000)]
