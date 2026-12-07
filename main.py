from __future__ import annotations

import asyncio
import hashlib
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.platform import MessageType
from astrbot.api.star import Context, Star
from astrbot.api.util import get_astrbot_plugin_data_path

from .core.accounts import (
    account_folder,
    account_key,
    all_accounts,
    is_admin,
    resolve_account,
    validate_account,
    visible_accounts,
)
from .core.config import config_get, one_line, safe_int
from .core.constants import (
    EMAIL_ACCOUNT_TOOL,
    EMAIL_CANCEL_DRAFT_TOOL,
    EMAIL_CONFIRM_SEND_TOOL,
    EMAIL_CREATE_DRAFT_TOOL,
    EMAIL_QUERY_TOOL,
    EMAIL_REPLY_TOOL,
    LOG_PREFIX,
    PLUGIN_NAME,
)
from .core.prompts import get_prompt
from .handlers.commands import EmailCommandHandler
from .handlers.llm_tools import EmailLlmToolHandler
from .services.draft_service import EmailDraftService
from .services.notification_service import MailNotificationService
from .services.sync_service import MailSyncService
from .services.web_api import EmailCenterWebApi
from .storage.attachment_store import AttachmentStore
from .storage.index_store import MailHeaderIndex


def _email_llm_tool(name: str, description_prompt: str):
    def decorator(func):
        func.__doc__ = get_prompt(description_prompt)
        return filter.llm_tool(name=name)(func)

    return decorator


class EmailCenterPlugin(Star):
    """AstrBot v4.30+ 个人多邮箱工作台（Agent + WebUI 双用）。"""

    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        super().__init__(context)
        self.context = context
        self.config = config
        self._stop_event = asyncio.Event()
        self._poll_task: asyncio.Task | None = None
        self._account_locks: dict[str, asyncio.Lock] = {}
        self._status: dict[str, dict[str, Any]] = {}
        self._index_warnings: dict[str, str] = {}
        self._attachments: AttachmentStore | None = None
        self._attachment_download_lock = asyncio.Lock()
        self.data_dir: Path | None = None
        self._mail_index: MailHeaderIndex | None = None

        self.sync_service = MailSyncService(self)
        self.notification_service = MailNotificationService(self)
        self.draft_service = EmailDraftService(self)
        self.command_handler = EmailCommandHandler(self)
        self.tool_handler = EmailLlmToolHandler(self)
        self.page_api: EmailCenterWebApi | None = None

    def _resolve_data_dir(self) -> Path:
        return Path(get_astrbot_plugin_data_path()) / PLUGIN_NAME

    async def initialize(self) -> None:
        self._stop_event.clear()
        if config_get(self.config, "local_index_enabled", True):
            try:
                self.data_dir = self._resolve_data_dir()
                self.data_dir.mkdir(parents=True, exist_ok=True)
                self._mail_index = MailHeaderIndex(self.data_dir / "mail_headers.db")
                await asyncio.to_thread(self._mail_index.initialize)
                interrupted = await asyncio.to_thread(
                    self._mail_index.recover_interrupted_draft_sends
                )
                if interrupted:
                    logger.warning(
                        "%s 检测到 %s 个中断的草稿发送，已标记为结果不确定且不会自动重试。",
                        LOG_PREFIX,
                        interrupted,
                    )
                if self.sync_service.body_cache_enabled():
                    await asyncio.to_thread(
                        self._mail_index.prune_body_cache,
                        self.sync_service.body_cache_retention_days(),
                        self.sync_service.body_cache_max_total_bytes(),
                    )
                else:
                    await asyncio.to_thread(self._mail_index.clear_body_cache)
                try:
                    await asyncio.to_thread(self._attachment_store().prune)
                except Exception as exc:
                    logger.warning(
                        "%s 附件清理未完成，索引与已有草稿仍可用 error_type=%s",
                        LOG_PREFIX,
                        type(exc).__name__,
                    )
                logger.info(
                    "%s 本地邮件头索引已初始化 path=%s",
                    LOG_PREFIX,
                    self._mail_index.path,
                )
            except Exception as exc:
                self._mail_index = None
                logger.warning(
                    "%s 本地邮件头索引初始化失败，将回退实时 IMAP 查询: %s",
                    LOG_PREFIX,
                    one_line(exc, 180),
                )
        self._register_web_api()
        self._poll_task = asyncio.create_task(
            self.notification_service.poll_loop(), name="astrbot_plugin_email_poll"
        )
        logger.info("%s 后台邮件轮询已启动。", LOG_PREFIX)

    async def terminate(self) -> None:
        self._stop_event.set()
        if self._poll_task and not self._poll_task.done():
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
        logger.info("%s 插件已停止。", LOG_PREFIX)

    def _register_web_api(self) -> None:
        if self.page_api is not None or not hasattr(self.context, "register_web_api"):
            return
        try:
            self.page_api = EmailCenterWebApi(self)
            self.page_api.register_routes()
            logger.info("%s 邮件中心 Web API 已注册。", LOG_PREFIX)
        except Exception as exc:
            self.page_api = None
            logger.warning(
                "%s 邮件中心 Web API 注册失败: %s", LOG_PREFIX, one_line(exc, 180)
            )

    def _cursor_key(self, account: dict[str, Any]) -> str:
        folder = one_line(account_folder(account), 120)
        digest = hashlib.sha256(folder.encode("utf-8")).hexdigest()[:12]
        return f"email_center:last_uid:{account_key(account)}:{digest}"

    def _lock_for(self, account: dict[str, Any]) -> asyncio.Lock:
        return self._account_locks.setdefault(account_key(account), asyncio.Lock())

    def _attachment_store(self) -> AttachmentStore:
        if self._mail_index is None:
            raise RuntimeError("本地邮件索引未启用或初始化失败，附件存储不可用。")
        if self._attachments is None or self._attachments.index is not self._mail_index:
            self._attachments = AttachmentStore(
                self._mail_index,
                max_total_bytes=safe_int(
                    config_get(self.config, "attachment_cache_max_total_mb", 1024),
                    1024,
                    1,
                    1048576,
                )
                * 1024
                * 1024,
                retention_days=safe_int(
                    config_get(self.config, "attachment_retention_days", 90),
                    90,
                    1,
                    3650,
                ),
            )
        return self._attachments

    def _record_status(self, account: dict[str, Any], *, ok: bool, detail: str) -> None:
        status = self._status.setdefault(account_key(account), {})
        status.update(
            {
                "ok": bool(ok),
                "detail": one_line(detail, 180),
                "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
        if ok:
            status.update(
                last_success_at=time.time(), consecutive_failures=0, next_retry_at=0
            )

    def _log_mail_operation(
        self,
        operation: str,
        account: dict[str, Any],
        *,
        uid: int | None = None,
        detail: str = "",
    ) -> None:
        parts = [
            f"operation={one_line(operation, 40)}",
            f"account={account_key(account)}",
        ]
        if uid is not None:
            parts.append(f"uid={int(uid)}")
        if detail:
            parts.append(f"detail={one_line(detail, 100)}")
        logger.info("%s 邮件操作 %s", LOG_PREFIX, " ".join(parts))

    @staticmethod
    def _sender_id(event: AstrMessageEvent) -> str:
        try:
            return str(event.get_sender_id() or "").strip()
        except Exception:
            return str(getattr(event, "sender_id", "") or "").strip()

    @staticmethod
    def _is_private(event: AstrMessageEvent) -> bool:
        try:
            if event.get_message_type() == MessageType.FRIEND_MESSAGE:
                return True
        except Exception:
            pass
        try:
            if bool(event.is_private_chat()):
                return True
        except Exception:
            pass
        return "FriendMessage" in str(getattr(event, "unified_msg_origin", "") or "")

    def _visible_accounts(self, event: AstrMessageEvent) -> list[dict[str, Any]]:
        sender_id = self._sender_id(event)
        accounts = visible_accounts(self.config, sender_id=sender_id)
        if is_admin(sender_id, self.config):
            return accounts
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        return [
            item
            for item in accounts
            if self.notification_service.account_matches_event_platform(item, umo)
        ]

    def _resolve_for_event(self, event: AstrMessageEvent, selector: str):
        account, error = resolve_account(self._visible_accounts(event), selector)
        if account is not None:
            validation_error = validate_account(account, all_accounts(self.config))
            if validation_error:
                return None, validation_error
        return account, error

    # ---------- LLM 请求钩子与工具 ----------

    @filter.on_llm_request()
    async def inject_email_tool_conversation_rules(
        self, event: AstrMessageEvent, req: Any
    ) -> None:
        """按当前用户能力裁剪邮件工具，并注入精简安全交互规则。"""
        await self.tool_handler.on_llm_request(event, req)

    @_email_llm_tool(EMAIL_ACCOUNT_TOOL, "tool_list_accounts_description")
    async def tool_list_accounts(self, event: AstrMessageEvent) -> str:
        return await self.tool_handler.list_accounts(event)

    @_email_llm_tool(EMAIL_QUERY_TOOL, "tool_query_mailbox_description")
    async def tool_query_mailbox(
        self,
        event: AstrMessageEvent,
        operation: str,
        account: str = "",
        since_date: str = "",
        limit: int = 10,
        uid: int = 0,
        folder: str = "",
        attachment_id: str = "",
    ) -> str:
        return await self.tool_handler.query_mailbox(
            event,
            operation=operation,
            account=account,
            since_date=since_date,
            limit=limit,
            uid=uid,
            folder=folder,
            attachment_id=attachment_id,
        )

    @_email_llm_tool(EMAIL_CREATE_DRAFT_TOOL, "tool_create_draft_description")
    async def tool_create_draft(
        self,
        event: AstrMessageEvent,
        recipient: str,
        subject: str,
        body: str,
        account: str = "",
        attachments: list[str] | None = None,
    ) -> str:
        return await self.tool_handler.create_draft(
            event,
            recipient=recipient,
            subject=subject,
            body=body,
            account=account,
            attachments=attachments,
        )

    @_email_llm_tool(EMAIL_REPLY_TOOL, "tool_create_reply_draft_description")
    async def tool_create_reply_draft(
        self,
        event: AstrMessageEvent,
        uid: int,
        body: str,
        account: str = "",
        folder: str = "",
        attachments: list[str] | None = None,
    ) -> str:
        return await self.tool_handler.create_reply_draft(
            event,
            uid=uid,
            body=body,
            account=account,
            folder=folder,
            attachments=attachments,
        )

    @_email_llm_tool(EMAIL_CONFIRM_SEND_TOOL, "tool_confirm_send_description")
    async def tool_confirm_send(
        self,
        event: AstrMessageEvent,
        draft_id: str,
        confirmation_code: str,
    ) -> str:
        return await self.tool_handler.confirm_send(event, draft_id, confirmation_code)

    @_email_llm_tool(EMAIL_CANCEL_DRAFT_TOOL, "tool_cancel_draft_description")
    async def tool_cancel_draft(self, event: AstrMessageEvent, draft_id: str) -> str:
        return await self.tool_handler.cancel_draft(event, draft_id)

    # ---------- 私聊命令集 ----------

    @filter.command_group("email", alias={"邮箱"})
    def email_group(self):
        """管理邮箱账户，检查、查询、发送和回复邮件"""
        pass

    @email_group.command("help", alias={"帮助"})
    async def cmd_help(self, event: AstrMessageEvent):
        """查看 Agent 邮件中心命令帮助"""
        async for result in self.command_handler.handle_help(event):
            yield result

    @email_group.command("status", alias={"状态"})
    async def cmd_status(self, event: AstrMessageEvent, account: str = ""):
        """查看可用邮箱及最近检查状态"""
        async for result in self.command_handler.handle_status(event, account):
            yield result

    @email_group.command("test", alias={"测试"})
    async def cmd_test(self, event: AstrMessageEvent, account: str = ""):
        """测试邮箱的 IMAP 和 SMTP 登录"""
        async for result in self.command_handler.handle_test(event, account):
            yield result

    @email_group.command("check", alias={"检查"})
    async def cmd_check(self, event: AstrMessageEvent, account: str = ""):
        """立即检查新邮件并通知绑定用户"""
        async for result in self.command_handler.handle_check(event, account):
            yield result

    @email_group.command("sync", alias={"同步"})
    async def cmd_sync(self, event: AstrMessageEvent, account: str = ""):
        """同步本地邮件头索引并核对云端删除状态"""
        async for result in self.command_handler.handle_sync(event, account):
            yield result

    @email_group.command("list", alias={"列表"})
    async def cmd_list(
        self, event: AstrMessageEvent, account: str, since_date: str = ""
    ):
        """列出邮箱中指定日期以来的邮件"""
        async for result in self.command_handler.handle_list(
            event, account, since_date
        ):
            yield result

    @email_group.command("show", alias={"详情"})
    async def cmd_show(self, event: AstrMessageEvent, account: str, uid: int):
        """查看指定 UID 邮件的详情和正文"""
        async for result in self.command_handler.handle_show(event, account, uid):
            yield result

    @email_group.command("send", alias={"发送"})
    async def cmd_send(self, event: AstrMessageEvent):
        """使用指定邮箱发送纯文本邮件"""
        async for result in self.command_handler.handle_send(event):
            yield result

    @email_group.command("reply", alias={"回复"})
    async def cmd_reply(self, event: AstrMessageEvent):
        """回复指定 UID 的邮件并保留线程信息"""
        async for result in self.command_handler.handle_reply(event):
            yield result
