"""集中 deepagents/langchain 的内部约定；升级依赖时先检查这里和契约测试。"""

from typing import Any

from deepagents import HarnessProfile, register_harness_profile

from oh_my_minicode.permission import PermissionMode
from oh_my_minicode.prompts import EXECUTE_DESCRIPTION, READ_ONLY_EXECUTE_DESCRIPTION

HARNESS_PROVIDER = "litellm"
STREAM_INTERRUPTS_KEY = "__interrupt__"
STREAM_MODEL_NODE = "model"
STREAM_TOOLS_NODE = "tools"
APPROVAL_ACTIONS_KEY = "action_requests"
APPROVAL_REVIEWS_KEY = "review_configs"
MCP_ELICITATION_TYPE = "mcp_elicitation"


def build_task_request(task: str) -> dict[str, Any]:
    """构造一次运行的输入；显式把 skills_metadata 置空，强制每次重扫 skills。"""
    return {
        "messages": [{"role": "user", "content": task}],
        "skills_metadata": None,
    }


def register_execute_profile(permission: PermissionMode) -> None:
    """按权限模式注册 litellm harness profile 的 execute 工具描述覆盖。"""
    description = (
        READ_ONLY_EXECUTE_DESCRIPTION
        if permission is PermissionMode.READ_ONLY
        else EXECUTE_DESCRIPTION
    )
    register_harness_profile(
        HARNESS_PROVIDER,
        HarnessProfile(tool_description_overrides={"execute": description}),
    )
