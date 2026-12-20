"""运行时配置：默认值集中在代码中，仅允许通过环境变量覆盖。"""

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_MODEL = "opencode_go/hy4-flash"
# 环境变量名，不是密钥本身；实际密钥只在运行时从该变量读取。
DEFAULT_API_KEY_ENV = "OPENCODE_GO_API_KEY"
DEFAULT_RECURSION_LIMIT = 100

ENV_MODEL = "OMN_MODEL"
ENV_API_KEY_ENV = "OMN_API_KEY_ENV"
ENV_REQUEST_TIMEOUT = "OMN_REQUEST_TIMEOUT"
ENV_RECURSION_LIMIT = "OMN_RECURSION_LIMIT"
ENV_REASONING_EFFORT = "OMN_REASONING_EFFORT"


class ConfigError(ValueError):
    """运行时配置值非法。"""


@dataclass(frozen=True)
class Settings:
    """一次运行使用的运行时配置。"""

    model: str = DEFAULT_MODEL
    api_key_env: str = DEFAULT_API_KEY_ENV
    request_timeout: float | None = None
    recursion_limit: int = DEFAULT_RECURSION_LIMIT
    reasoning_effort: str | None = None


def _positive_number(name: str, raw: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a positive number") from exc
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name} must be a positive number")
    return value


def _positive_int(name: str, raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a positive integer") from exc
    if value <= 0:
        raise ConfigError(f"{name} must be a positive integer")
    return value


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """从环境变量读取运行时配置；未设置时使用默认值。"""
    source = os.environ if env is None else env

    model = source.get(ENV_MODEL)
    if model is None:
        model = DEFAULT_MODEL
    elif not model.strip():
        raise ConfigError(f"{ENV_MODEL} must not be empty")

    api_key_env = source.get(ENV_API_KEY_ENV)
    if api_key_env is None:
        api_key_env = DEFAULT_API_KEY_ENV
    elif not api_key_env.strip():
        raise ConfigError(f"{ENV_API_KEY_ENV} must not be empty")

    raw_timeout = source.get(ENV_REQUEST_TIMEOUT)
    request_timeout = (
        None
        if raw_timeout is None
        else _positive_number(ENV_REQUEST_TIMEOUT, raw_timeout)
    )

    raw_limit = source.get(ENV_RECURSION_LIMIT)
    recursion_limit = (
        DEFAULT_RECURSION_LIMIT
        if raw_limit is None
        else _positive_int(ENV_RECURSION_LIMIT, raw_limit)
    )

    reasoning_effort = source.get(ENV_REASONING_EFFORT)
    if reasoning_effort is not None:
        reasoning_effort = reasoning_effort.strip()
        if not reasoning_effort:
            raise ConfigError(f"{ENV_REASONING_EFFORT} must not be empty")

    return Settings(
        model=model,
        api_key_env=api_key_env,
        request_timeout=request_timeout,
        recursion_limit=recursion_limit,
        reasoning_effort=reasoning_effort,
    )
