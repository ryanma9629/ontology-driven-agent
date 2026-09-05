"""Reference Agent adapter for the ontology service."""

from .chat import ChatClient, ChatResult, ChatUsage
from .conversation import Conversation, DemoAgent
from .prompts import SYSTEM_PROMPT, TOOL_SPECS, WIND_DOWN_PROMPT
from .trace import TracePrinter

__all__ = [
    "ChatClient",
    "ChatResult",
    "ChatUsage",
    "Conversation",
    "DemoAgent",
    "SYSTEM_PROMPT",
    "TOOL_SPECS",
    "TracePrinter",
    "WIND_DOWN_PROMPT",
]
