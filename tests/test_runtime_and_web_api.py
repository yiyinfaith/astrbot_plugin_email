from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from astrbot_plugin_email.core.constants import (
    EMAIL_ACCOUNT_TOOL,
    EMAIL_CANCEL_DRAFT_TOOL,
    EMAIL_CONFIRM_SEND_TOOL,
    EMAIL_CREATE_DRAFT_TOOL,
    EMAIL_QUERY_TOOL,
    EMAIL_REPLY_TOOL,
)
from astrbot_plugin_email.mail.parser import ParsedMail
from astrbot_plugin_email.main import EmailCenterPlugin
from astrbot_plugin_email.services import web_api as web_api_module
from astrbot_plugin_email.storage.index_store import MailHeaderIndex


class _FakeToolSet:
    def __init__(self, names):
        self.tools = [SimpleNamespace(name=n) for n in names]

    def names(self):
        return [t.name for t in self.tools]

    def remove_tool(self, name):
        self.tools = [t for t in self.tools if t.name != name]


class _FakeConversationManager:
    def __init__(self) -> None:
        self.pairs: list[tuple[str, object, object]] = []

    async def get_curr_conversation_id(self, umo: str) -> str:
        return "cid-1"

    async def add_message_pair(self, *, cid: str, user_message, assistant_message):
        self.pairs.append((cid, user_message, assistant_message))


class _FakePersonaManager:
    """模拟 AstrBot v4.30 2 参数、3 返回值的 resolve_selected_persona。"""

    async def resolve_selected_persona(self, *, umo: str, platform_name: str):
        return ("default", {"name": "default", "prompt": "你是一位严谨贴心的助理。"}, False)


class _FakePlatform:
    def __init__(self, pid: str, name: str) -> None:
        self._meta = SimpleNamespace(id=pid, name=name)

    def meta(self):
        return self._meta


class _FakeContext:
    def __init__(self) -> None:
        self.sent_messages: list[tuple[str, object]] = []
        self.llm_calls: list[dict] = []
        self.registered_routes: list[str] = []
        self.conversations = _FakeConversationManager()
        self.persona_manager = _FakePersonaManager()
        self.platform_manager = SimpleNamespace(
            get_insts=lambda: [_FakePlatform("qq_main", "aiocqhttp")]
        )

    async def get_current_chat_provider_id(self, umo: str) -> str:
        return "provider-default"

    async def llm_generate(self, **kwargs):
        self.llm_calls.append(kwargs)
        return SimpleNamespace(completion_text="你收到了一封来自例子的测试邮件。")

    async def send_message(self, session: str, chain):
        self.sent_messages.append((session, chain))
        return True

    def register_web_api(self, route: str, handler, methods, desc):
        self.registered_routes.append(route)


def _make_plugin(tmp_path: Path, **extra_cfg) -> EmailCenterPlugin:
    ctx = _FakeContext()
    cfg = {
        "mail_accounts": [
            {
                "account_id": "main",
                "name": "主邮箱",
                "enabled": True,
                "owner_user_id": "1001",
                "target_platform": "aiocqhttp",
                "receive_enabled": True,
                "query_enabled": True,
                "send_enabled": True,
                "organize_enabled": True,
                "email": "me@example.com",
                "username": "me@example.com",
                "password": "secret",
                "imap_host": "imap.example.com",
                "imap_port": 993,
                "imap_security": "ssl",
                "folder": "INBOX",
                "smtp_host": "smtp.example.com",
                "smtp_port": 465,
                "smtp_security": "ssl",
                "sender_name": "Me",
                "proxy_type": "none",
            }
        ],
        "notification_settings": {
            "notification_mode": "llm",
            "llm_write_official_history": True,
            "official_history_placeholder": "",
            "narration_prompt": "",
        },
        "llm_write_settings": {
            "llm_mail_write_enabled": True,
        },
        "storage_settings": {
            "local_index_enabled": True,
        },
    }
    cfg.update(extra_cfg)
    plugin = EmailCenterPlugin(ctx, cfg)
    plugin.data_dir = tmp_path
    plugin._mail_index = MailHeaderIndex(tmp_path / "mail_headers.db")
    plugin._mail_index.initialize()
    plugin._register_web_api()
    return plugin


def test_v430_llm_generate_and_history_placeholders(tmp_path: Path):
    plugin = _make_plugin(tmp_path)
    mail = ParsedMail(
        uid=1,
        subject="会议提醒",
        from_name="Bob",
        from_addr="bob@example.com",
        reply_to="bob@example.com",
        date="2026-12-07 10:00:00",
        timestamp=1796608800.0,
        body="下午三点开会。",
        has_attachments=False,
        message_id="<1@example.com>",
        references="",
    )
    account = plugin.config["mail_accounts"][0]

    asyncio.run(plugin.notification_service.send_mail_notification(account, mail))
    assert len(plugin.context.llm_calls) == 1
    call = plugin.context.llm_calls[0]
    assert call["chat_provider_id"] == "provider-default"
    assert "严谨贴心的助理" in (call["system_prompt"] or "")
    assert len(plugin.context.sent_messages) == 1
    assert plugin.context.sent_messages[0][0] == "qq_main:FriendMessage:1001"
    # 默认空字符串回退内置占位符
    assert len(plugin.context.conversations.pairs) == 1
    _, user_msg, _ = plugin.context.conversations.pairs[0]
    user_text = user_msg["content"] if isinstance(user_msg, dict) else user_msg.content[0].text
    assert "邮件主动承接占位" in user_text

    # 配置为 {none} 时写入空字符串占位
    plugin.config["notification_settings"]["official_history_placeholder"] = "{none}"
    asyncio.run(plugin.notification_service.archive_narration("qq_main:FriendMessage:1001", "转述2"))
    _, user_msg2, _ = plugin.context.conversations.pairs[1]
    user_text2 = user_msg2["content"] if isinstance(user_msg2, dict) else user_msg2.content[0].text
    assert user_text2 == ""


def test_llm_tool_pruning_and_confirmation_gate(tmp_path: Path):
    plugin = _make_plugin(tmp_path)
    event = SimpleNamespace(
        unified_msg_origin="qq_main:FriendMessage:1001",
        get_sender_id=lambda: "1001",
        get_message_type=lambda: "FriendMessage",
        is_private_chat=lambda: True,
        get_platform_name=lambda: "aiocqhttp",
        get_extra=lambda k: False,
        get_message_str=lambda: "帮我给 alice@example.com 写一封信",
        get_messages=lambda: [],
    )
    req = SimpleNamespace(
        func_tool=_FakeToolSet(
            [
                EMAIL_ACCOUNT_TOOL,
                EMAIL_QUERY_TOOL,
                EMAIL_CREATE_DRAFT_TOOL,
                EMAIL_REPLY_TOOL,
                EMAIL_CONFIRM_SEND_TOOL,
                EMAIL_CANCEL_DRAFT_TOOL,
            ]
        ),
        system_prompt="",
    )
    asyncio.run(plugin.inject_email_tool_conversation_rules(event, req))
    # 没有确认码也没有待取消草稿，confirm_send 和 cancel_draft 必须被裁剪
    assert set(req.func_tool.names()) == {
        EMAIL_ACCOUNT_TOOL,
        EMAIL_QUERY_TOOL,
        EMAIL_CREATE_DRAFT_TOOL,
        EMAIL_REPLY_TOOL,
    }
    assert "email_query_mailbox" in req.system_prompt
    assert "总结" not in req.system_prompt

    # 创建草稿并在同一轮尝试直接确认（应被拒绝）
    created = json.loads(
        asyncio.run(
            plugin.tool_create_draft(event, "alice@example.com", "问候", "你好 Alice")
        )
    )
    assert created["success"] is True
    code = created["draft"]["confirmation_code"]
    draft_id = created["draft"]["draft_id"]

    denied = json.loads(asyncio.run(plugin.tool_confirm_send(event, draft_id, code)))
    assert denied["success"] is False
    assert "严格匹配" in denied["error"]


def test_web_api_user_quick_send_and_bot_draft_protection(tmp_path: Path, monkeypatch):
    plugin = _make_plugin(tmp_path)
    api = plugin.page_api
    assert api is not None
    # 确认没有总结与翻译路由
    assert not any("summary" in r or "translate" in r or "ai-cache" in r for r in plugin.context.registered_routes)

    sent_payloads = []
    monkeypatch.setattr(
        "astrbot_plugin_email.services.draft_service.send_draft_message",
        lambda *args, **kwargs: sent_payloads.append((args, kwargs)),
    )

    class _StubRequest:
        def __init__(self, *, query=None, body=None, username="admin"):
            self.query = query or {}
            self._body = body or {}
            self.username = username

        async def json(self, default=None):
            return self._body

    # 1. 手动草稿允许直接 quick_send
    monkeypatch.setattr(
        web_api_module,
        "request",
        _StubRequest(
            body={
                "account_id": "main",
                "to_addrs": "to@example.com",
                "subject": "WebUI 发信",
                "body_text": "你好，这是 WebUI 直接发送的邮件。",
            }
        ),
    )
    created = asyncio.run(api.create_draft())
    assert created["status"] == "ok"
    draft_id = created["data"]["draft_id"]
    rev = created["data"]["revision"]

    monkeypatch.setattr(
        web_api_module,
        "request",
        _StubRequest(body={"draft_id": draft_id, "revision": rev}),
    )
    sent = asyncio.run(api.quick_send_draft())
    assert sent["status"] == "ok"
    assert sent["data"]["status"] == "sent"
    assert len(sent_payloads) == 1

    # 2. Bot 草稿禁止 quick_send，必须先人工 approve
    bot_draft = plugin._mail_index.create_draft(
        "main",
        to_addrs=("to@example.com",),
        subject="Bot 主题",
        body_text="Bot 正文",
        source="bot",
        status="pending_review",
    )
    monkeypatch.setattr(
        web_api_module,
        "request",
        _StubRequest(body={"draft_id": bot_draft.draft_id, "revision": bot_draft.revision}),
    )
    blocked = asyncio.run(api.quick_send_draft())
    assert blocked["status"] == "error"
    assert "审核通过" in blocked["message"]

    approved = asyncio.run(api.approve_draft())
    assert approved["status"] == "ok"
    assert approved["data"]["status"] == "approved"
