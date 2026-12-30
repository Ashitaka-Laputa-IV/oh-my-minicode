import pytest

from oh_my_minicode.config import (
    DEFAULT_API_KEY_ENV,
    DEFAULT_MODEL,
    DEFAULT_RECURSION_LIMIT,
    ENV_API_KEY_ENV,
    ENV_MODEL,
    ENV_REASONING_EFFORT,
    ENV_RECURSION_LIMIT,
    ENV_REQUEST_TIMEOUT,
    ConfigError,
    Settings,
    load_settings,
)


def test_load_settings_defaults():
    settings = load_settings({})

    assert settings == Settings()
    assert settings.model == DEFAULT_MODEL == "opencode_go/hy4-flash"
    assert settings.api_key_env == DEFAULT_API_KEY_ENV == "OPENCODE_GO_API_KEY"
    assert settings.request_timeout is None
    assert settings.recursion_limit == DEFAULT_RECURSION_LIMIT == 100
    assert settings.reasoning_effort is None


def test_load_settings_reads_overrides():
    settings = load_settings(
        {
            ENV_MODEL: "anthropic/claude-test",
            ENV_API_KEY_ENV: "CUSTOM_KEY",
            ENV_REQUEST_TIMEOUT: "12.5",
            ENV_RECURSION_LIMIT: "250",
            ENV_REASONING_EFFORT: " none ",
        }
    )

    assert settings == Settings(
        model="anthropic/claude-test",
        api_key_env="CUSTOM_KEY",
        request_timeout=12.5,
        recursion_limit=250,
        reasoning_effort="none",
    )


def test_load_settings_reads_os_environ(monkeypatch: pytest.MonkeyPatch):
    for name in (
        ENV_MODEL,
        ENV_API_KEY_ENV,
        ENV_REQUEST_TIMEOUT,
        ENV_RECURSION_LIMIT,
        ENV_REASONING_EFFORT,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_MODEL, "openai/gpt-test")
    monkeypatch.setenv(ENV_API_KEY_ENV, "MY_KEY")
    monkeypatch.setenv(ENV_REQUEST_TIMEOUT, "30")
    monkeypatch.setenv(ENV_RECURSION_LIMIT, "8")
    monkeypatch.setenv(ENV_REASONING_EFFORT, "high")

    settings = load_settings()

    assert settings == Settings(
        model="openai/gpt-test",
        api_key_env="MY_KEY",
        request_timeout=30.0,
        recursion_limit=8,
        reasoning_effort="high",
    )


@pytest.mark.parametrize("value", ["abc", "", "0", "-1", "nan", "inf"])
def test_invalid_request_timeout_is_rejected(value: str):
    with pytest.raises(ConfigError, match="OMN_REQUEST_TIMEOUT"):
        load_settings({ENV_REQUEST_TIMEOUT: value})


@pytest.mark.parametrize("value", ["abc", "", "0", "-3", "1.5"])
def test_invalid_recursion_limit_is_rejected(value: str):
    with pytest.raises(ConfigError, match="OMN_RECURSION_LIMIT"):
        load_settings({ENV_RECURSION_LIMIT: value})


@pytest.mark.parametrize("variable", [ENV_MODEL, ENV_API_KEY_ENV, ENV_REASONING_EFFORT])
def test_empty_model_or_api_key_env_is_rejected(variable: str):
    with pytest.raises(ConfigError, match=variable):
        load_settings({variable: "  "})
