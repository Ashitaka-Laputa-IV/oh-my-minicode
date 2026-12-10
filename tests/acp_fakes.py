from collections import deque
from typing import Any

from acp.schema import (
    AllowedOutcome,
    DeniedOutcome,
    RequestPermissionResponse,
)


class RecordingClient:
    """ACP client stub that records updates and answers permission requests."""

    def __init__(self) -> None:
        self.updates: list[tuple[str, Any]] = []
        self.permission_requests: list[tuple[str, list[str], Any]] = []
        self.permission_responses: deque[RequestPermissionResponse] = deque()

    def queue_permission(self, option_id: str) -> None:
        self.permission_responses.append(
            RequestPermissionResponse(
                outcome=AllowedOutcome(outcome="selected", option_id=option_id)
            )
        )

    def queue_cancelled(self) -> None:
        self.permission_responses.append(
            RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))
        )

    async def session_update(
        self,
        session_id: str,
        update: Any,
        **_kwargs: Any,
    ) -> None:
        self.updates.append((session_id, update))

    async def request_permission(
        self,
        session_id: str,
        tool_call: Any,
        options: Any,
        **_kwargs: Any,
    ) -> RequestPermissionResponse:
        self.permission_requests.append(
            (session_id, [option.option_id for option in options], tool_call)
        )
        if not self.permission_responses:
            raise AssertionError("unexpected permission request")
        return self.permission_responses.popleft()

    def text_updates(self) -> list[str]:
        text: list[str] = []
        for _, update in self.updates:
            if getattr(update, "session_update", None) != "agent_message_chunk":
                continue
            content = getattr(update, "content", None)
            if getattr(content, "type", None) == "text":
                text.append(content.text)
        return text

    def tool_updates(self) -> list[Any]:
        return [
            update
            for _, update in self.updates
            if getattr(update, "session_update", None) in {"tool_call", "tool_call_update"}
        ]
