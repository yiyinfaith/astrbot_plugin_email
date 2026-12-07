from __future__ import annotations

import importlib
import logging
import sys
import tempfile
import types
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))


def _ensure_astrbot_stubs() -> None:
    try:
        import astrbot.api  # noqa: F401
        return
    except ImportError:
        pass

    astrbot_mod = types.ModuleType("astrbot")
    api_mod = types.ModuleType("astrbot.api")
    event_mod = types.ModuleType("astrbot.api.event")
    platform_mod = types.ModuleType("astrbot.api.platform")
    star_mod = types.ModuleType("astrbot.api.star")
    util_mod = types.ModuleType("astrbot.api.util")
    web_mod = types.ModuleType("astrbot.api.web")
    msg_comp_mod = types.ModuleType("astrbot.api.message_components")
    agents_mod = types.ModuleType("astrbot.api.agents")

    class AstrBotConfig(dict):
        def save_config(self) -> None:
            pass

    class Plain:
        def __init__(self, text: str) -> None:
            self.text = text

    class File:
        def __init__(self, name: str = "", file: str = "") -> None:
            self.name = name
            self.file = file

        async def get_file(self) -> str:
            return self.file

    class Image:
        def __init__(self, file: str = "", name: str = "") -> None:
            self.file = file
            self.name = name

        async def convert_to_file_path(self) -> str:
            return self.file

    class MessageChain:
        def __init__(self, chain: list[Any] | None = None) -> None:
            self.chain = list(chain or [])

    class AstrMessageEvent:
        def __init__(self, **kwargs: Any) -> None:
            for k, v in kwargs.items():
                setattr(self, k, v)

        def plain_result(self, text: str) -> str:
            return text

    class _FilterNamespace:
        @staticmethod
        def llm_tool(name: str = ""):
            def deco(fn):
                fn._llm_tool_name = name or fn.__name__
                return fn

            return deco

        @staticmethod
        def on_llm_request():
            def deco(fn):
                return fn

            return deco

        @staticmethod
        def command(name: str, alias: set[str] | None = None):
            def deco(fn):
                fn._command_name = name
                return fn

            return deco

        @staticmethod
        def command_group(name: str, alias: set[str] | None = None):
            def deco(fn):
                def command(sub_name: str, alias: set[str] | None = None):
                    def sub_deco(sub_fn):
                        return sub_fn

                    return sub_deco

                fn.command = command
                return fn

            return deco

    class MessageType:
        FRIEND_MESSAGE = "FriendMessage"
        GROUP_MESSAGE = "GroupMessage"

    class Context:
        pass

    class Star:
        def __init__(self, context: Context) -> None:
            self.context = context
            self._kv: dict[str, Any] = {}

        async def get_kv_data(self, key: str, default: Any = None) -> Any:
            return self._kv.get(key, default)

        async def put_kv_data(self, key: str, value: Any) -> None:
            self._kv[key] = value

    class FileResponse:
        def __init__(self, path: Any, **kwargs: Any) -> None:
            self.path = path
            self.kwargs = kwargs

        async def __call__(self, scope, receive, send) -> None:
            pass

    class JSONResponse:
        def __init__(self, content: Any, status_code: int = 200) -> None:
            self.content = content
            self.status_code = status_code

        async def __call__(self, scope, receive, send) -> None:
            pass

    class TextPart:
        def __init__(self, text: str) -> None:
            self.text = text

    class UserMessageSegment:
        def __init__(self, content: list[Any]) -> None:
            self.role = "user"
            self.content = content

    class AssistantMessageSegment:
        def __init__(self, content: list[Any]) -> None:
            self.role = "assistant"
            self.content = content

    class ToolSet:
        def __init__(self) -> None:
            self.tools: list[Any] = []

        def add_tool(self, tool: Any) -> None:
            self.tools.append(tool)

        def names(self) -> list[str]:
            return [getattr(t, "name", "") for t in self.tools]

        def remove_tool(self, name: str) -> None:
            self.tools = [t for t in self.tools if getattr(t, "name", "") != name]

    api_mod.AstrBotConfig = AstrBotConfig
    api_mod.logger = logging.getLogger("astrbot.test")
    event_mod.AstrMessageEvent = AstrMessageEvent
    event_mod.MessageChain = MessageChain
    event_mod.filter = _FilterNamespace
    platform_mod.MessageType = MessageType
    star_mod.Context = Context
    star_mod.Star = Star
    util_mod.get_astrbot_plugin_data_path = lambda: str(Path(tempfile.gettempdir()) / "astrbot_test_plugin_data")
    util_mod.get_astrbot_data_path = lambda: str(Path(tempfile.gettempdir()) / "astrbot_test_data")
    web_mod.FileResponse = FileResponse
    web_mod.JSONResponse = JSONResponse
    web_mod.request = None
    msg_comp_mod.Plain = Plain
    msg_comp_mod.File = File
    msg_comp_mod.Image = Image
    agents_mod.TextPart = TextPart
    agents_mod.UserMessageSegment = UserMessageSegment
    agents_mod.AssistantMessageSegment = AssistantMessageSegment
    agents_mod.ToolSet = ToolSet

    astrbot_mod.api = api_mod
    api_mod.event = event_mod
    api_mod.platform = platform_mod
    api_mod.star = star_mod
    api_mod.util = util_mod
    api_mod.web = web_mod
    api_mod.message_components = msg_comp_mod
    api_mod.agents = agents_mod

    for name, mod in {
        "astrbot": astrbot_mod,
        "astrbot.api": api_mod,
        "astrbot.api.event": event_mod,
        "astrbot.api.platform": platform_mod,
        "astrbot.api.star": star_mod,
        "astrbot.api.util": util_mod,
        "astrbot.api.web": web_mod,
        "astrbot.api.message_components": msg_comp_mod,
        "astrbot.api.agents": agents_mod,
    }.items():
        sys.modules[name] = mod


_ensure_astrbot_stubs()
importlib.invalidate_caches()
