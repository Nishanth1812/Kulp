import contextvars
import json
import threading
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import openai
import pytest

from kulp.config import Settings
from kulp.services.llm import (
    GeminiLLM,
    LLMError,
    LLMTimeout,
    OpenAIStyleLLM,
    ask,
    configure_tracing,
    make_llm,
    parse_code,
    parse_explanation,
    parse_fields,
    parse_yes_no,
)
from tests.fixtures.fakes import FakeLLM


def settings(provider="groq"):
    return Settings(provider=provider, model="m", llm_api_key="k")


@pytest.mark.parametrize(
    "provider, kind", [("groq", OpenAIStyleLLM), ("openrouter", OpenAIStyleLLM), ("gemini", GeminiLLM)]
)
def test_make_llm_picks_the_client(provider, kind):
    assert type(make_llm(settings(provider))) is kind


@pytest.mark.parametrize("provider, host", [("groq", "api.groq.com"), ("openrouter", "openrouter.ai")])
def test_client_points_at_the_provider(provider, host):
    assert host in str(OpenAIStyleLLM(settings(provider)).client.base_url)


def fake_openai(reply=None, error=None):
    sent = {}

    def create(**kwargs):
        sent.update(kwargs)
        if error:
            raise error
        return reply

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), sent=sent)


def completion(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


def test_openai_style_sends_the_two_messages_and_returns_the_text():
    client = fake_openai(completion("YES"))
    assert OpenAIStyleLLM(settings(), client=client).complete("sys", "usr", "step", temperature=0.7) == "YES"
    assert client.sent == {
        "name": "step",
        "model": "m",
        "messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": "usr"}],
        "temperature": 0.7,
    }


def test_empty_reply_is_an_empty_string():
    assert OpenAIStyleLLM(settings(), client=fake_openai(completion(None))).complete("s", "u", "n") == ""


@pytest.mark.parametrize("reply", [SimpleNamespace(choices=None, error={"message": "upstream broke"}), "<html>"])
def test_reply_without_choices_is_an_llm_error(reply):
    with pytest.raises(LLMError, match="No answer"):
        OpenAIStyleLLM(settings("openrouter"), client=fake_openai(reply)).complete("s", "u", "n")


def test_rate_limit_after_retries_is_an_llm_error():
    client = fake_openai(error=openai.OpenAIError("rate limit"))
    with pytest.raises(LLMError, match="rate limit"):
        OpenAIStyleLLM(settings(), client=client).complete("s", "u", "n")


def test_the_real_client_sends_only_what_every_provider_accepts():
    """The tracing wrapper takes `name`; it must not reach the provider."""
    bodies = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            message = {"role": "assistant", "content": "NO"}
            data = json.dumps(
                {"id": "x", "object": "chat.completion", "created": 0, "model": "m",
                 "choices": [{"index": 0, "message": message, "finish_reason": "stop"}]}
            ).encode()  # fmt: skip
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        llm = OpenAIStyleLLM(settings())
        llm.client.base_url = f"http://127.0.0.1:{server.server_port}/v1"
        assert llm.complete("sys", "usr", "step") == "NO"
    finally:
        server.shutdown()
    assert sorted(bodies[0]) == ["messages", "model", "temperature"]


def fake_genai(text="YES", usage=None, error=None):
    sent = {}

    def create(**kwargs):
        sent.update(kwargs)
        if error:
            raise error
        return SimpleNamespace(output_text=text, usage=usage)

    return SimpleNamespace(interactions=SimpleNamespace(create=create), sent=sent)


def test_gemini_stores_nothing_and_sends_no_temperature():
    client = fake_genai()
    assert GeminiLLM(settings("gemini"), client=client).complete("sys", "usr", "n", temperature=0.7) == "YES"
    assert client.sent == {"model": "m", "system_instruction": "sys", "input": "usr", "store": False}


@pytest.mark.parametrize(
    "usage", [None, SimpleNamespace(total_input_tokens=3, total_output_tokens=None)]
)
def test_gemini_copes_with_an_empty_reply_and_partial_usage(usage):
    client = fake_genai(text=None, usage=usage)
    assert GeminiLLM(settings("gemini"), client=client).complete("s", "u", "n") == ""


def test_gemini_failure_is_an_llm_error():
    client = fake_genai(error=RuntimeError("boom"))
    with pytest.raises(LLMError, match="boom"):
        GeminiLLM(settings("gemini"), client=client).complete("s", "u", "n")


def test_parse_code_takes_last_python_block():
    assert parse_code("a\n```python\nx=1\n```\nb\n```py\ny=2\n```") == "y=2\n"


@pytest.mark.parametrize(
    "text, want",
    [
        ("```python\nx=1\n```\nrun it with\n```bash\npytest\n```", "x=1\n"),
        ("```\nx=1\n```", "x=1\n"),
        ("```python\nx=1\n```\n```\nsome output\n```", "x=1\n"),
        ("1. here:\n   ```python\n   if a:\n       b()\n   ```", "if a:\n    b()\n"),
        ("<think>\n```python\nwrong\n```\n</think>\n```python\nright\n```", "right\n"),
        ("```python\r\nx=1\r\n```\r\n", "x=1\n"),
    ],
)
def test_parse_code_copes_with_how_models_write(text, want):
    assert parse_code(text) == want


@pytest.mark.parametrize("text", ['{"code": "x = 1"}', "```python\nx = 1", "```bash\nls\n```", ""])
def test_parse_code_without_block_is_none(text):
    assert parse_code(text) is None


@pytest.mark.parametrize(
    "text, want",
    [
        ("YES", True),
        ("No.", False),
        ("**YES**", True),
        ("yes, because it raises", True),
        ("It depends", None),
        ("Not sure", None),
        ("Yes and no", None),
        ("", None),
        ("<think>no, wait</think>\nYES", True),
        ("no, wait\n</think>\nYES", True),
        ("<think>yes, probably", None),
    ],
)
def test_parse_yes_no(text, want):
    assert parse_yes_no(text) is want


def test_parse_fields_needs_every_name():
    names = ["EXPECTED", "ACTUAL"]
    assert parse_fields("EXPECTED: a\nACTUAL: b", names) == {"EXPECTED": "a", "ACTUAL": "b"}
    assert parse_fields("**Expected:** a: c\n- actual : b", names) == {"EXPECTED": "a: c", "ACTUAL": "b"}
    assert parse_fields("EXPECTED: a", names) is None
    assert parse_fields("EXPECTED:\nACTUAL: b", names) is None


def test_ask_returns_the_parsed_answer_first_time():
    fake = FakeLLM(["NO"])
    assert ask(fake, "s", "u", "n", parse_yes_no) is False and fake.calls == 1


def test_ask_retries_once_then_gives_none():
    fake = FakeLLM(["x", "y"])
    assert ask(fake, "s", "u", "n", parse_yes_no) is None and fake.calls == 2


@pytest.mark.parametrize(
    "parse, replies, hint",
    [
        (parse_yes_no, ["maybe", "YES"], "YES or NO"),
        (parse_code, ["sure!", "```python\nx\n```"], "code block"),
        (partial(parse_fields, names=["ACTUAL"]), ["dunno", "ACTUAL: x"], "ACTUAL: <value>"),
    ],
)
def test_ask_names_the_format_when_it_retries(parse, replies, hint):
    fake = FakeLLM(replies)
    assert ask(fake, "s", "question", "n", parse) is not None
    assert fake.prompts[0] == "question"
    assert fake.prompts[1].startswith("question\n") and hint in fake.prompts[1]


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"LANGFUSE_PUBLIC_KEY": "", "LANGFUSE_SECRET_KEY": ""},  # a copied .env.example
        {"LANGFUSE_PUBLIC_KEY": "pk"},
        {"LANGFUSE_SECRET_KEY": "sk"},
    ],
)
def test_nothing_is_traced_without_both_keys(env):
    configure_tracing(env)
    assert env["LANGFUSE_TRACING_ENABLED"] == "false"


def test_tracing_is_left_on_with_both_keys():
    env = {"LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk"}
    configure_tracing(env)
    assert "LANGFUSE_TRACING_ENABLED" not in env


@pytest.mark.parametrize(
    "reply, want",
    [
        ("The sign is  wrong.\nSo sums are off.", "The sign is wrong. So sums are off."),
        ("<think>calc.py:9?</think>One. Two! Three? Four.", "One. Two! Three?"),
        ("Version 3.2 broke it.", "Version 3.2 broke it."),
        ("", None),
        ("<think>only thoughts", None),
        ("Look:\n```python\nx = 1\n```", None),
        ("The bug is at calc.py:99.", None),
        ("The change on line 4 broke it.", None),
        ("See lines 4-6.", None),
        ("x" * 601, None),
    ],
)
def test_parse_explanation(reply, want):
    assert parse_explanation(reply) == want


def test_ask_says_what_an_explanation_must_look_like():
    llm = FakeLLM(["", "It subtracts."])
    assert ask(llm, "s", "u", "n", parse_explanation) == "It subtracts."
    assert "three plain sentences" in llm.prompts[1]


def waiting(provider, release):
    """A client of `provider` whose answer does not come until `release` is set."""

    def create(**kwargs):
        release.wait(30)

    if provider == "gemini":
        return SimpleNamespace(interactions=SimpleNamespace(create=create))
    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


@pytest.mark.parametrize("provider, kind", [("openrouter", OpenAIStyleLLM), ("gemini", GeminiLLM)])
def test_a_reply_that_takes_too_long_is_given_up_on(provider, kind):
    # A provider can keep the connection busy for ever, so its own timeout never fires.
    release = threading.Event()
    llm = kind(settings(provider).model_copy(update={"model_timeout_s": 0.2}), client=waiting(provider, release))
    with pytest.raises(LLMTimeout, match="No answer within 0.2 seconds"):
        llm.complete("s", "u", "n")
    release.set()
    assert issubclass(LLMTimeout, LLMError)


def test_the_call_keeps_the_callers_context():  # which is how it joins the run's trace
    step = contextvars.ContextVar("step", default=None)
    step.set("fix")
    seen = []

    def create(**kwargs):
        seen.append(step.get())
        return completion("ok")

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    assert OpenAIStyleLLM(settings(), client=client).complete("s", "u", "n") == "ok"
    assert seen == ["fix"]


def replies(*answers):
    """A client that gives each (content, finish_reason) in turn and records what it was sent."""
    sent, left = [], list(answers)

    def create(**kwargs):
        sent.append(kwargs)
        content, reason = left.pop(0)
        choice = SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=reason)
        return SimpleNamespace(choices=[choice])

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), sent=sent)


@pytest.mark.parametrize("second", [("the code", "stop"), (None, "length")])
def test_a_reply_cut_off_by_long_thinking_is_asked_for_again_with_less(second):
    # A reasoning model can spend its whole reply limit thinking and answer nothing.
    client = replies((None, "length"), second)
    answer = OpenAIStyleLLM(settings("openrouter"), client=client).complete("s", "u", "n")
    assert answer == (second[0] or "") and len(client.sent) == 2  # never a third time
    first, again = client.sent
    assert "extra_body" not in first and again["extra_body"] == {"reasoning": {"effort": "low"}}
    assert {k: v for k, v in again.items() if k != "extra_body"} == first


@pytest.mark.parametrize("provider, reason", [("openrouter", "stop"), ("groq", "length")])
def test_other_replies_are_not_asked_for_again(provider, reason):  # Groq refuses the extra setting
    client = replies(("partial", reason))
    assert OpenAIStyleLLM(settings(provider), client=client).complete("s", "u", "n") == "partial"
    assert len(client.sent) == 1
