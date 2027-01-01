import io
from contextlib import redirect_stdout
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from oh_my_minicode.config import DEFAULT_MODEL
from oh_my_minicode.runner import run


class FakeModel(BaseChatModel):
    responses: list[AIMessage]
    model_name: str = DEFAULT_MODEL
    index: int = 0
    bound_tools: list[Any] = Field(default_factory=list)
    seen_messages: list[list[Any]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _get_ls_params(self, **kwargs: Any) -> dict[str, str]:
        return {"ls_provider": "litellm", "ls_model_name": self.model_name}

    def bind_tools(self, tools: Any, **kwargs: Any) -> "FakeModel":
        object.__setattr__(self, "bound_tools", list(tools))
        return self

    def _generate(
        self,
        messages: list[Any],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        object.__setattr__(self, "seen_messages", self.seen_messages + [list(messages)])
        message = self.responses[min(self.index, len(self.responses) - 1)]
        object.__setattr__(self, "index", self.index + 1)
        return ChatResult(generations=[ChatGeneration(message=message)])


def run_with_stdout(
    agent: Any,
    task: str,
    config: dict[str, Any],
    out: Any,
    **kwargs: Any,
) -> str:
    with redirect_stdout(out):
        return run(agent, task, config, **kwargs)


def _run(
    agent: Any,
    task: str,
    session: str = "default",
    decide: Any = None,
    show_actions: bool = True,
) -> tuple[str, str]:
    out = io.StringIO()
    final = run_with_stdout(
        agent,
        task,
        {"configurable": {"thread_id": session}},
        out,
        decide=decide,
        show_actions=show_actions,
    )
    return final, out.getvalue()


def _final(text: str = "done") -> AIMessage:
    return AIMessage(content=text)


def _tool_call(name: str, args: dict[str, Any], call_id: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}],
    )
