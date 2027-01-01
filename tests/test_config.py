from pathlib import Path

import pytest

from kulp.config import PROVIDERS, Settings

MINIMAL = {"KULP_PROVIDER": "groq", "KULP_MODEL": "m", "GROQ_API_KEY": "k"}


@pytest.mark.parametrize(
    "provider,key",
    [("groq", "GROQ_API_KEY"), ("openrouter", "OPENROUTER_API_KEY"), ("gemini", "GEMINI_API_KEY")],
)
def test_from_env_reads_the_providers_key(provider, key):
    s = Settings.from_env({"KULP_PROVIDER": provider, "KULP_MODEL": "m", key: "k"})
    assert (s.provider, s.llm_api_key, s.attempts) == (provider, "k", 8)


@pytest.mark.parametrize("provider", ["groq", "openrouter"])
def test_openai_style_providers_have_https_base_urls(provider):
    base_url, key_variable = PROVIDERS[provider]
    assert base_url.startswith("https://") and key_variable.endswith("_API_KEY")


def test_gemini_is_left_to_googles_library():
    assert PROVIDERS["gemini"] == (None, "GEMINI_API_KEY")


@pytest.mark.parametrize(
    "env,missing",
    [
        ({}, "KULP_PROVIDER"),
        ({"KULP_PROVIDER": "groq", "GROQ_API_KEY": "k"}, "KULP_MODEL"),
        ({"KULP_PROVIDER": "groq", "KULP_MODEL": "m", "GROQ_API_KEY": "", "GEMINI_API_KEY": "k"}, "GROQ_API_KEY"),
    ],
)
def test_from_env_names_the_missing_variable(env, missing):
    with pytest.raises(ValueError, match=missing):
        Settings.from_env(env)


def test_from_env_rejects_unknown_provider():
    with pytest.raises(ValueError, match="groq, openrouter, gemini"):
        Settings.from_env({"KULP_PROVIDER": "nope", "KULP_MODEL": "m"})


def test_optional_values_have_defaults():
    s = Settings.from_env(MINIMAL)
    assert s.workdir == Path.home() / ".cache" / "kulp"
    assert (s.repeats, s.context_chars, s.github_token, s.database_url) == (3, 12_000, None, None)


def test_optional_values_are_read():
    s = Settings.from_env(
        MINIMAL
        | {
            "KULP_WORKDIR": "work",
            "KULP_CONTEXT_CHARS": "4000",
            "KULP_ATTEMPTS": "2",
            "GITHUB_TOKEN": "gh",
            "DATABASE_URL": "db",
        }
    )
    assert (s.workdir, s.context_chars, s.attempts) == (Path("work").resolve(), 4000, 2)
    assert (s.github_token, s.database_url) == ("gh", "db")


def test_blank_optional_values_mean_the_default():
    assert Settings.from_env(MINIMAL | {"KULP_ATTEMPTS": "", "KULP_WORKDIR": ""}).attempts == 8


@pytest.mark.parametrize("value", ["lots", "0"])
def test_bad_number_is_rejected(value):
    with pytest.raises(ValueError, match="attempts"):
        Settings.from_env(MINIMAL | {"KULP_ATTEMPTS": value})


def test_secrets_are_not_printed():
    env = MINIMAL | {"GROQ_API_KEY": "secret-key", "GITHUB_TOKEN": "secret-gh", "DATABASE_URL": "secret-db"}
    assert "secret" not in repr(Settings.from_env(env))


@pytest.mark.parametrize("value, ok", [("999", False), ("100", False), ("1000", True)])
def test_a_context_too_small_to_hold_a_question_is_refused(value, ok):
    env = {**MINIMAL, "KULP_CONTEXT_CHARS": value}
    if ok:
        assert Settings.from_env(env).context_chars == 1000
    else:
        with pytest.raises(ValueError, match="context_chars"):
            Settings.from_env(env)


def test_how_long_a_model_may_take():
    assert Settings.from_env(MINIMAL).model_timeout_s == 600
    assert Settings.from_env(MINIMAL | {"KULP_MODEL_TIMEOUT_S": "30"}).model_timeout_s == 30
    with pytest.raises(ValueError, match="model_timeout_s"):
        Settings.from_env(MINIMAL | {"KULP_MODEL_TIMEOUT_S": "0"})
