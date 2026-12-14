"""Provider-independent conversation records."""

from dataclasses import dataclass
from enum import StrEnum


class Role(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


@dataclass(frozen=True)
class ToolInvocation:
    name: str
    arguments: dict[str, object]
    result: str | None = None
    error: bool = False
    mutating: bool = False
    call_id: str = ""


@dataclass(frozen=True)
class Turn:
    role: Role
    content: str | None
    tool_calls: tuple[ToolInvocation, ...] = ()
    call_id: str = ""
