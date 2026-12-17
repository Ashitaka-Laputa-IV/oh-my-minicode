"""固定常量和工具名列表。"""

import uuid

ARG_LIMIT = 160
RESULT_LIMIT = 200
APPROVAL_PREVIEW_LIMIT = 2000
SESSION_NAMESPACE = uuid.UUID("6f1a7f1e-6f6f-4f6f-8f6f-6f6f6f6f6f6f")
GATED_TOOLS = ("execute", "write_file", "edit_file", "delete")
RESERVED_TOOL_NAMES = frozenset(
    "compact_conversation delete edit_file execute glob grep ls read_file "  # noqa: SIM905
    "task write_file write_todos".split()
)
LITELLM_PROFILE_PROVIDER = "litellm"
