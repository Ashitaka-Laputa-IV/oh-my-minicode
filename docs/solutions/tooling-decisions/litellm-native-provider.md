---
title: LiteLLM 接入优先使用原生 provider 前缀
date: 2026-12-14
category: tooling-decisions
module: agent
problem_type: tooling_decision
component: tooling
severity: medium
applies_when:
  - "通过 LiteLLM 接入新的模型或 provider"
  - "准备手写 api_base、api_key 或 OpenAI 兼容端点"
  - "调整默认模型或模型环境变量"
retire_when: "LiteLLM 移除 opencode_go provider 或更改其密钥、base 环境变量；检查 https://docs.litellm.ai/docs/providers/opencode_go 和 litellm.provider_list。"
tags: [litellm, opencode-go, provider-prefix, model-config, adapter]
---

# LiteLLM 接入优先使用原生 provider 前缀

## Context

本仓库通过 `langchain-litellm` 接模型。最初的实现把 OpenCode Go 当成普通的 OpenAI 兼容端点：默认模型写 `openai/hy4-flash`，在 `build_model` 里手写 OpenCode 的 `api_base`，再自己传入 `api_key`、手写 `x-opencode-session` 头。

LiteLLM 已经内置 `opencode_go` provider。手工适配重复了 LiteLLM 的职责，还无法按模型选择协议、按 provider 读取标准密钥变量；会话头也只能自己拼。用户指出后改成直接使用 `opencode_go/hy4-flash`。

## Guidance

接入模型前先确认 LiteLLM 是否原生支持该 provider：查 provider 文档或 `litellm.provider_list`。有原生前缀时，模型名直接写成 `provider/model`，端点、密钥、协议和会话都交给 LiteLLM。

OpenCode Go 的约定：

- 模型名：`opencode_go/hy4-flash`。
- 密钥：`OPENCODE_GO_API_KEY` 或 `OPENCODE_API_KEY`。
- 端点：通常不用设置；需要覆盖时用 `OPENCODE_GO_API_BASE`。
- 会话：把稳定 ID 作为 `litellm_session_id` 传给 `ChatLiteLLM`，LiteLLM 会转发为 `x-opencode-session`。

`hy4-flash` 目前不在 LiteLLM 的 `model_cost` 目录中，端点按默认 chat completions 解析；目录中的模型会按支持的端点选择协议和目录价格。

`build_model` 不再接收 `api_base` 或 `api_key`，只传模型、超时、会话 ID 和 `User-Agent`：

```python
def build_model(session, settings=None):
    if settings is None:
        settings = resolve_settings()
    model_kwargs = {}
    if session:
        model_kwargs["litellm_session_id"] = str(
            uuid.uuid5(SESSION_NAMESPACE, session)
        )
    return ChatLiteLLM(
        model=settings.model,
        request_timeout=settings.request_timeout,
        model_kwargs=model_kwargs,
        extra_headers={"User-Agent": USER_AGENT},
    )
```

其他 provider 同理：`anthropic` 读 `ANTHROPIC_API_KEY`，`deepseek` 读 `DEEPSEEK_API_KEY`。CLI 只对 `opencode_go` 前缀的模型检查 OpenCode 密钥。

## Why This Matters

手写 `api_base` 和 `api_key` 会把 provider 的路由细节复制进业务代码。换模型或 LiteLLM 更新后，两份配置容易漂移。原生 provider 负责：

- 按模型选择 Chat Completions、Responses、Messages 或 Gemini 端点（模型在 LiteLLM 目录中时；没有目录项的模型默认走 chat completions）；
- 读取 provider 的密钥和 base 环境变量；
- 转发稳定会话 ID，让 provider 保持会话粘性；
- 记录 provider 的用量；有目录价格或 provider 自报成本时才估算价格。

仓库自己的代码只需决定用哪个模型、超时多久。

## When to Apply

- 接入新模型或新 provider。
- 想给模型补 `api_base`、`api_key` 或自定义请求头。
- 修改默认模型或 `OMN_MODEL` 的取值。
- 从旧的 OpenAI 兼容写法迁移到 LiteLLM。

## Examples

Before：把 OpenCode Go 当 OpenAI 兼容端点。

```python
DEFAULT_MODEL = "openai/hy4-flash"
BASE_URL = "https://opencode.ai/inference/go/openai/v1"

ChatLiteLLM(
    model=DEFAULT_MODEL,
    api_base=BASE_URL,
    api_key=os.environ["OPENCODE_GO_API_KEY"],
    extra_headers={"x-opencode-session": session_id},
)
```

After：使用 LiteLLM 的原生 provider。

```python
DEFAULT_MODEL = "opencode_go/hy4-flash"

ChatLiteLLM(
    model=DEFAULT_MODEL,
    model_kwargs={"litellm_session_id": session_id},
)
```

回归测试 `tests/test_agent.py` 的 `test_build_model_uses_litellm_provider_and_stable_session_id` 断言默认模型字面值是 `opencode_go/hy4-flash`，且 `api_base`、`api_key` 都是 `None`。把默认模型临时改回 `openai/hy4-flash` 时该测试失败，说明它能挡住这次错误。

## Related

- LiteLLM OpenCode Go 文档：https://docs.litellm.ai/docs/providers/opencode_go
- PR #18（open）：`feat/litellm` 分支的模型接入改动。
- `README.md` 的“模型配置”一节记录用户侧变量和默认值。
