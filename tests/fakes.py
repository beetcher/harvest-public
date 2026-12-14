"""A scripted stand-in for the Anthropic client, so tests never call the API.

FakeClient takes a list of "steps". Each step is either a function that looks at
the request and returns a Message, or a ready Message. Every request is recorded
in .requests so tests can check what the harness actually sent.
"""

from types import SimpleNamespace

from anthropic.types import Message, TextBlock, ToolUseBlock, Usage

_n = 0


def _id(prefix):
    global _n
    _n += 1
    return f"{prefix}_{_n:04d}"


def text(t: str, stop="end_turn", tin=100, tout=20) -> Message:
    return Message(id=_id("msg"), type="message", role="assistant", model="fake",
                   content=[TextBlock(type="text", text=t)], stop_reason=stop,
                   stop_sequence=None, usage=Usage(input_tokens=tin, output_tokens=tout))


def tool(name: str, args: dict, say: str = "", stop="tool_use", tin=100, tout=30) -> Message:
    content = [TextBlock(type="text", text=say)] if say else []
    content.append(ToolUseBlock(type="tool_use", id=_id("toolu"), name=name, input=args))
    return Message(id=_id("msg"), type="message", role="assistant", model="fake",
                   content=content, stop_reason=stop, stop_sequence=None,
                   usage=Usage(input_tokens=tin, output_tokens=tout))


class FakeClient:
    def __init__(self, steps):
        self.steps = list(steps)
        self.requests = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        # Snapshot the message list: the harness mutates it after the call.
        self.requests.append({**kw, "messages": list(kw.get("messages", []))})
        if not self.steps:
            raise AssertionError("FakeClient ran out of scripted responses")
        step = self.steps.pop(0)
        return step(kw) if callable(step) else step


def last_tool_result_text(request) -> str:
    """Text of the tool_result blocks in the newest user message of a request."""
    msg = request["messages"][-1]
    return "\n".join(b["content"] for b in msg["content"] if b.get("type") == "tool_result")


# --- OpenAI (stretch 12B) ------------------------------------------------------
# Shaped like openai's ChatCompletion objects: .choices[0].message.content /
# .tool_calls[i].function.{name, arguments}, .choices[0].finish_reason, .usage.

def oa_text(t: str, finish="stop", tin=90, tout=15, refusal=None):
    msg = SimpleNamespace(role="assistant", content=t, tool_calls=None, refusal=refusal)
    return SimpleNamespace(id=_id("chatcmpl"), choices=[SimpleNamespace(
        index=0, message=msg, finish_reason=finish)],
        usage=SimpleNamespace(prompt_tokens=tin, completion_tokens=tout))


def oa_tools(*calls, say=None, finish="tool_calls", tin=90, tout=25):
    """calls: (name, args_dict_or_raw_json_string) pairs."""
    import json as _json
    tcs = [SimpleNamespace(id=_id("call"), type="function", function=SimpleNamespace(
        name=n, arguments=a if isinstance(a, str) else _json.dumps(a))) for n, a in calls]
    msg = SimpleNamespace(role="assistant", content=say, tool_calls=tcs, refusal=None)
    return SimpleNamespace(id=_id("chatcmpl"), choices=[SimpleNamespace(
        index=0, message=msg, finish_reason=finish)],
        usage=SimpleNamespace(prompt_tokens=tin, completion_tokens=tout))


class FakeOpenAIClient:
    def __init__(self, steps):
        self.steps = list(steps)
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.requests.append({**kw, "messages": list(kw.get("messages", []))})
        if not self.steps:
            raise AssertionError("FakeOpenAIClient ran out of scripted responses")
        step = self.steps.pop(0)
        return step(kw) if callable(step) else step
