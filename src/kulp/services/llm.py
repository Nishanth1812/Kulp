"""Ask a model a small question and read its answer in code.

Weak models are unreliable with JSON and tool calls, so the answers asked for are
a code block, YES or NO, or `NAME: value` lines.
"""

import contextvars
import logging
import os
import queue
import re
import threading
from collections.abc import Callable, MutableMapping
from functools import partial
from typing import Protocol, TypeVar

import openai
from google import genai
from google.genai import types
from langfuse import get_client
from langfuse.openai import OpenAI  # the OpenAI client, with every call traced

from kulp.analysis.extract import fenced_blocks
from kulp.config import PROVIDERS, Settings

def configure_tracing(env: MutableMapping[str, str] = os.environ) -> None:
    """Tracing is optional: without both keys it is switched off and nothing is sent.

    Langfuse counts a blank key, as in a copied .env.example, as set, and would send every prompt.
    """
    if not (env.get("LANGFUSE_PUBLIC_KEY") and env.get("LANGFUSE_SECRET_KEY")):
        env["LANGFUSE_TRACING_ENABLED"] = "false"
        logging.getLogger("langfuse").setLevel(logging.CRITICAL)  # no warning on every call


configure_tracing()

log = logging.getLogger("kulp")
T = TypeVar("T")


class LLMError(Exception):
    """The provider gave no answer: rate limit, outage, bad key or unusable reply."""


class LLMTimeout(LLMError):
    """No answer in time. The next question may well be answered."""


def _within(seconds: float, call: Callable):
    """`call()`, given up on after `seconds`.

    The provider's library cannot do this: a server that keeps sending blank lines while a model
    is busy never trips its timeout.
    shortcut: the request is left running, not cancelled; fine while a run is one short-lived process.
    """
    done: queue.Queue = queue.Queue()
    context = contextvars.copy_context()  # so the call is still traced as part of this run

    def work():
        try:
            done.put((context.run(call), None))
        except BaseException as error:  # handed back to whoever asked
            done.put((None, error))

    threading.Thread(target=work, daemon=True).start()
    try:
        answer, error = done.get(timeout=seconds)
    except queue.Empty:
        raise LLMTimeout(f"No answer within {seconds:g} seconds") from None
    if error:
        raise error
    return answer


class LLM(Protocol):
    def complete(self, system: str, user: str, name: str, temperature: float = 0.0) -> str: ...


class OpenAIStyleLLM:
    """Groq and OpenRouter, which accept OpenAI's request format."""

    def __init__(self, settings: Settings, client=None):
        base_url, _ = PROVIDERS[settings.provider]
        self.model = settings.model
        self.provider = settings.provider
        self.timeout_s = settings.model_timeout_s
        # The client waits and retries by itself on rate limits and server errors.
        self.client = client or OpenAI(
            api_key=settings.llm_api_key,
            base_url=base_url,
            max_retries=5,
            timeout=settings.model_timeout_s,
        )

    def complete(self, system: str, user: str, name: str, temperature: float = 0.0) -> str:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        # `name` labels the trace; the wrapper does not send it to the provider.
        request = partial(
            self.client.chat.completions.create,
            name=name, model=self.model, messages=messages, temperature=temperature,
        )  # fmt: skip

        def answer():
            response = request()
            choices = getattr(response, "choices", None)
            # A reasoning model can spend its whole reply limit thinking, and the limit cannot be
            # raised. Groq refuses the setting that asks for less.
            if self.provider == "openrouter" and choices and getattr(choices[0], "finish_reason", None) == "length":
                log.info("  the reply was cut off; asking again with less reasoning")
                return request(extra_body={"reasoning": {"effort": "low"}})
            return response

        try:
            response = _within(self.timeout_s, answer)
        except openai.OpenAIError as error:
            raise LLMError(f"{type(error).__name__}: {error}") from error
        choices = getattr(response, "choices", None)
        if not choices:  # OpenRouter can answer "OK" with only an error inside
            raise LLMError(f"No answer from the provider: {getattr(response, 'error', response)!s:.300}")
        return choices[0].message.content or ""


class GeminiLLM:
    """Gemini, through Google's own library."""

    def __init__(self, settings: Settings, client=None):
        self.model = settings.model
        self.timeout_s = settings.model_timeout_s
        self.client = client or genai.Client(
            api_key=settings.llm_api_key,
            http_options=types.HttpOptions(
                timeout=int(settings.model_timeout_s * 1000),
                retry_options=types.HttpRetryOptions(attempts=6),
            ),
        )

    def complete(self, system: str, user: str, name: str, temperature: float = 0.0) -> str:
        # `temperature` is ignored: newer Gemini models do not accept it. Their default samples, so
        # repeated questions (the judge's three votes) are still separate answers.
        # Google's library is not traced automatically, so record the call here.
        with get_client().start_as_current_observation(
            as_type="generation", name=name, model=self.model, input=[system, user]
        ) as trace:
            request = partial(
                self.client.interactions.create,
                model=self.model, system_instruction=system, input=user, store=False,
            )  # fmt: skip
            try:
                reply = _within(self.timeout_s, request)
            except LLMTimeout as error:
                trace.update(level="ERROR", status_message=str(error))
                raise
            except Exception as error:  # the library has no single base error
                trace.update(level="ERROR", status_message=str(error))
                raise LLMError(f"{type(error).__name__}: {error}") from error
            text = reply.output_text or ""
            counts = {
                "input": getattr(reply.usage, "total_input_tokens", None),
                "output": getattr(reply.usage, "total_output_tokens", None),
            }
            trace.update(output=text, usage_details={k: v for k, v in counts.items() if v is not None})
        return text


def make_llm(settings: Settings) -> LLM:
    return GeminiLLM(settings) if settings.provider == "gemini" else OpenAIStyleLLM(settings)


def _without_thinking(text: str) -> str:
    """Drop a reasoning model's thoughts, including ones missing their opening or closing tag."""
    text = re.sub(r"<think>.*?(</think>|\Z)", "", text.replace("\r\n", "\n"), flags=re.DOTALL)
    return text.rpartition("</think>")[2]


def parse_code(text: str) -> str | None:
    """The last Python code block in the reply."""
    blocks = fenced_blocks(_without_thinking(text))
    # An unlabelled block is often output or a command, so a labelled one wins.
    for wanted in (("python", "py", "python3"), ("",)):
        found = [code for language, code in blocks if language in wanted]
        if found:
            return found[-1]
    return None


def parse_explanation(text: str) -> str | None:
    """Up to three plain sentences. None if it is empty, long, has code, or cites a line: a model
    gets line numbers wrong, so those only ever come from git.
    """
    text = " ".join(_without_thinking(text).split())
    if not text or "```" in text or len(text) > 600 or re.search(r"\.py:\d|\blines? \d", text, re.IGNORECASE):
        return None
    return " ".join(re.split(r"(?<=[.!?]) ", text)[:3])


def parse_yes_no(text: str) -> bool | None:
    """True or False only when the reply starts with a plain yes or no."""
    match = re.match(r"\W*(yes|no)\b[*_\"'` ]*(?=[.,!:;)\n]|$)", _without_thinking(text).strip(), re.IGNORECASE)
    return None if match is None else match[1].lower() == "yes"


def parse_fields(text: str, names: list[str]) -> dict[str, str] | None:
    """`NAME: value` lines. All names must be there, each with a value."""
    text = _without_thinking(text)
    fields = {}
    for name in names:
        match = re.search(
            rf"^[\W_]*{re.escape(name)}[ \t*_]*:(.*)$", text, re.IGNORECASE | re.MULTILINE
        )
        value = match[1].strip(" \t*") if match else ""
        if not value:
            return None
        fields[name] = value
    return fields


def _format_hint(parse: Callable) -> str:
    if parse is parse_yes_no:
        return "Reply with only YES or NO."
    if parse is parse_code:
        return "Reply with one ```python code block and nothing else."
    if parse is parse_explanation:
        return "Reply with at most three plain sentences: no code and no line numbers."
    if getattr(parse, "func", None) is parse_fields:  # built as partial(parse_fields, names=[...])
        lines = "\n".join(f"{name}: <value>" for name in parse.keywords["names"])
        return f"Reply with exactly these lines and nothing else:\n{lines}"
    return "Reply in exactly the format asked for."


def ask(
    llm: LLM,
    system: str,
    user: str,
    name: str,
    parse: Callable[[str], T | None],
    temperature: float = 0.0,
) -> T | None:
    """Ask, and once more if the answer cannot be read. None means no usable answer."""
    answer = parse(llm.complete(system, user, name, temperature))
    if answer is None:
        retry = f"{user}\n\nYour last reply could not be read. {_format_hint(parse)}"
        answer = parse(llm.complete(system, retry, name, temperature))
    return answer
