from __future__ import annotations

import asyncio
import inspect
import random
import time
from datetime import datetime, timedelta
from typing import Any

from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Plain

from ..core.accounts import (
    account_display_name,
    account_folder,
    account_key,
    account_owner_user_id,
    account_target_platform,
    all_accounts,
    validate_account,
)
from ..core.config import config_get, one_line, optional_max_tokens, safe_int
from ..core.constants import IDLE_SAFETY_POLL_SECONDS, LOG_PREFIX, PLUGIN_NAME
from ..core.prompts import get_prompt, render_prompt
from ..mail.imap_client import fetch_after_uid, get_max_uid
from ..mail.parser import ParsedMail
from .idle_service import ImapIdleWatcher, make_change_callback


def _build_conversation_message(role: str, text: str) -> Any:
    """优先使用 AstrBot v4.30 MessageSegment，测试环境中回退为兼容 dict。"""
    try:
        from astrbot.api.agents import (
            AssistantMessageSegment,
            TextPart,
            UserMessageSegment,
        )

        if role == "user":
            return UserMessageSegment(content=[TextPart(text=text)])
        return AssistantMessageSegment(content=[TextPart(text=text)])
    except Exception:
        return {"role": role, "content": text}


class MailNotificationService:
    """负责后台轮询退避、新邮件通知、v4.30 llm_generate 人格转述与官方定时任务调度。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self.idle_watcher: ImapIdleWatcher | None = None
        self._idle_triggered: set[str] = set()
        self._wake = asyncio.Event()
        self._last_poll: dict[str, float] = {}
        self._idle_restart_task: asyncio.Task | None = None

    # ---------- IMAP IDLE ----------

    def idle_enabled(self) -> bool:
        return bool(config_get(self.plugin.config, "imap_idle_enabled", True))

    @staticmethod
    def _wants_polling(account: dict[str, Any]) -> bool:
        if not account.get("enabled", True):
            return False
        return bool(
            account.get("receive_enabled", True) or account.get("query_enabled", True)
        )

    def start_idle(self) -> None:
        if not self.idle_enabled() or self.idle_watcher is not None:
            return
        accounts = [
            item for item in all_accounts(self.plugin.config) if self._wants_polling(item)
        ]
        if not accounts:
            return
        self.idle_watcher = ImapIdleWatcher(
            self.plugin.sync_service.timeout(),
            make_change_callback(
                asyncio.get_running_loop(), self._idle_triggered, self._wake
            ),
            self.poll_interval,
        )
        self.idle_watcher.start(accounts)

    async def stop_idle(self) -> None:
        watcher, self.idle_watcher = self.idle_watcher, None
        if watcher is not None:
            await asyncio.to_thread(watcher.stop)

    def restart_idle(self) -> None:
        """账户授权等状态变化后重建 IDLE 连接（不阻塞调用方）。"""

        async def _restart() -> None:
            await self.stop_idle()
            if not self.plugin._stop_event.is_set():
                self.start_idle()

        if self._idle_restart_task is None or self._idle_restart_task.done():
            self._idle_restart_task = asyncio.create_task(_restart())

    def idle_state(self, aid: str) -> dict[str, Any]:
        if not self.idle_enabled():
            return {"state": "disabled"}
        if self.idle_watcher is None:
            return {"state": "off"}
        return self.idle_watcher.state(aid)

    def _poll_due(self, aid: str, triggered: set[str], now: float) -> bool:
        if aid in triggered:
            return True
        watcher = self.idle_watcher
        if watcher is None or not watcher.healthy(aid):
            return True
        # IDLE 正常时只做低频兜底检查
        return now - self._last_poll.get(aid, 0.0) >= IDLE_SAFETY_POLL_SECONDS

    def notification_mode(self) -> str:
        mode = one_line(
            config_get(self.plugin.config, "notification_mode") or "title", 40
        ).lower()
        return mode if mode in {"title", "llm", "cron"} else "title"

    def narration_body_limit(self) -> int:
        return safe_int(
            config_get(self.plugin.config, "narration_body_max_chars", 5000),
            5000,
            200,
            12000,
        )

    def fetch_limit(self) -> int:
        return safe_int(
            config_get(self.plugin.config, "max_fetch_per_check", 20), 20, 1, 100
        )

    @staticmethod
    def _platform_meta_value(meta: Any, key: str) -> str:
        if isinstance(meta, dict):
            return str(meta.get(key) or "").strip()
        return str(getattr(meta, key, "") or "").strip()

    def platform_instances(self) -> list[Any]:
        manager = getattr(self.plugin.context, "platform_manager", None)
        if manager is None:
            return []
        try:
            return list(manager.get_insts())
        except Exception:
            return list(getattr(manager, "platform_insts", []) or [])

    def resolve_notification_umo(self, account: dict[str, Any]) -> str:
        owner_id = one_line(account_owner_user_id(account), 160)
        if not owner_id:
            raise ValueError("账户未绑定私聊目标用户 ID。")
        selector = one_line(account_target_platform(account), 120)
        manager = getattr(self.plugin.context, "platform_manager", None)
        platforms = self.platform_instances()
        if manager is None:
            return f"{selector}:FriendMessage:{owner_id}"
        if not platforms:
            raise RuntimeError("当前没有已加载的消息平台，无法发送新邮件通知。")

        matches: list[tuple[Any, str, str]] = []
        available_labels: list[str] = []
        for platform in platforms:
            try:
                meta = platform.meta()
            except Exception:
                continue
            platform_id = self._platform_meta_value(meta, "id")
            platform_name = self._platform_meta_value(meta, "name")
            if platform_id:
                available_labels.append(
                    f"{platform_name}({platform_id})"
                    if platform_name and platform_name != platform_id
                    else platform_id
                )
            if (
                selector in {platform_id, platform_name}
                or selector.lower() in {platform_id.lower(), platform_name.lower()}
            ):
                matches.append((platform, platform_id, platform_name))
        if not matches:
            available_hint = (
                f"；当前在线平台：{'、'.join(available_labels)}"
                if available_labels
                else ""
            )
            raise RuntimeError(
                f"未找到目标平台“{selector}”，请确认平台已启用，或填写平台实例 ID{available_hint}。"
            )
        exact_id_matches = [item for item in matches if item[1] == selector]
        if exact_id_matches:
            matches = exact_id_matches
        if len(matches) > 1:
            ids = "、".join(item[1] for item in matches if item[1])
            raise RuntimeError(
                f"目标平台“{selector}”匹配到多个实例，请在配置中填写平台实例 ID：{ids}"
            )
        platform_id = matches[0][1]
        if not platform_id:
            raise RuntimeError(f"目标平台“{selector}”没有可用的实例 ID。")
        return f"{platform_id}:FriendMessage:{owner_id}"

    def account_matches_event_platform(
        self, account: dict[str, Any], umo: str
    ) -> bool:
        event_platform_id = str(umo or "").split(":", 1)[0].strip()
        if not event_platform_id:
            return False
        selector = account_target_platform(account)
        if (
            event_platform_id == selector
            or event_platform_id.lower() == selector.lower()
        ):
            return True
        for platform in self.platform_instances():
            try:
                meta = platform.meta()
            except Exception:
                continue
            platform_id = self._platform_meta_value(meta, "id")
            platform_name = self._platform_meta_value(meta, "name")
            if event_platform_id == platform_id and (
                selector in {platform_id, platform_name}
                or selector.lower() in {platform_id.lower(), platform_name.lower()}
            ):
                return True
        return False

    async def send_title_notification(
        self, account: dict[str, Any], subject: str, uid: int
    ) -> None:
        owner_umo = self.resolve_notification_umo(account)
        title = one_line(subject or "(无主题)", 300)
        name = account_display_name(account)
        aid = account_key(account)
        text = f"📧 [{name}] 新邮件：{title}\naccount_id: {aid} | uid: {uid}"
        sent = await self.plugin.context.send_message(
            owner_umo, MessageChain([Plain(text)])
        )
        if sent is False:
            raise RuntimeError(f"AstrBot 未找到目标平台，会话 {owner_umo} 未发送。")

    def render_narration_prompt(
        self, account: dict[str, Any], mail: ParsedMail
    ) -> str:
        template = str(config_get(self.plugin.config, "narration_prompt") or "").strip()
        if not template:
            template = get_prompt("default_narration")
        sender = mail.from_name.strip()
        if mail.from_addr:
            sender = f"{sender} <{mail.from_addr}>" if sender else mail.from_addr
        values = {
            "account_name": account_display_name(account),
            "sender": sender or "未知发件人",
            "date": mail.date or "未知时间",
            "subject": mail.subject or "(无主题)",
            "has_attachments": "是" if mail.has_attachments else "否",
            "body": mail.body_preview(self.narration_body_limit())
            or "（无可显示正文）",
            "uid": str(mail.uid),
        }
        rendered = template
        for key, value in values.items():
            rendered = rendered.replace("{" + key + "}", str(value))
        return rendered.strip()

    def _conversation_manager(self) -> Any | None:
        return getattr(self.plugin.context, "conversations", None) or getattr(
            self.plugin.context, "conversation_manager", None
        )

    async def current_persona_prompt(self, owner_umo: str) -> str:
        persona_manager = getattr(self.plugin.context, "persona_manager", None)
        if persona_manager is None:
            return ""
        platform_name = owner_umo.split(":", 1)[0]
        resolve = getattr(persona_manager, "resolve_selected_persona", None)
        if not callable(resolve):
            return ""
        try:
            sig = inspect.signature(resolve)
            params = sig.parameters
            accepts_legacy = (
                "conversation_persona_id" in params or "provider_settings" in params
            )
        except (TypeError, ValueError):
            accepts_legacy = False

        if accepts_legacy:
            conversation_persona_id = None
            conv_manager = self._conversation_manager()
            if conv_manager is not None:
                try:
                    cid = await conv_manager.get_curr_conversation_id(owner_umo)
                    if cid:
                        conversation = await conv_manager.get_conversation(owner_umo, cid)
                        conversation_persona_id = getattr(conversation, "persona_id", None)
                except Exception as exc:
                    logger.warning(
                        "%s 读取会话人格失败 session=%s error=%s",
                        LOG_PREFIX,
                        one_line(owner_umo, 120),
                        one_line(exc, 160),
                    )
            try:
                cfg = self.plugin.context.get_config(umo=owner_umo)
            except TypeError:
                cfg = self.plugin.context.get_config(owner_umo)
            except Exception:
                cfg = {}
            provider_settings = (
                cfg.get("provider_settings", {}) if isinstance(cfg, dict) else {}
            )
            resolved = await resolve(
                umo=owner_umo,
                conversation_persona_id=conversation_persona_id,
                platform_name=platform_name,
                provider_settings=provider_settings,
            )
        else:
            resolved = await resolve(umo=owner_umo, platform_name=platform_name)

        persona = (
            resolved[1]
            if isinstance(resolved, (tuple, list)) and len(resolved) >= 2
            else None
        )
        if not persona:
            return ""
        if isinstance(persona, dict):
            return str(persona.get("prompt") or "").strip()
        return str(getattr(persona, "prompt", "") or "").strip()

    def _narration_output_tool_set(self) -> Any | None:
        """暴露官方 send_message_to_user 的 Schema 做结构化输出，但不在此执行。"""
        try:
            try:
                from astrbot.api.agents import ToolSet
            except ImportError:
                from astrbot.core.agent.tool import ToolSet

            tool = None
            manager = getattr(self.plugin.context, "get_llm_tool_manager", None)
            tool_mgr = manager() if callable(manager) else None
            if tool_mgr is not None:
                get_func = getattr(tool_mgr, "get_func", None)
                if callable(get_func):
                    tool = get_func("send_message_to_user")
            if tool is None:
                send_tool_cls = None
                try:
                    from astrbot.core.astr_agent_runtime.tools.message_tools import (
                        SendMessageToUserTool,
                    )

                    send_tool_cls = SendMessageToUserTool
                except ImportError:
                    try:
                        from astrbot.core.tools.message_tools import (
                            SendMessageToUserTool,
                        )

                        send_tool_cls = SendMessageToUserTool
                    except ImportError:
                        send_tool_cls = None
                if send_tool_cls is not None:
                    if tool_mgr is not None and callable(
                        getattr(tool_mgr, "get_builtin_tool", None)
                    ):
                        tool = tool_mgr.get_builtin_tool(send_tool_cls)
                    if tool is None:
                        tool = send_tool_cls()
            if tool is None:
                return None
            tool_set = ToolSet()
            tool_set.add_tool(tool)
            return tool_set
        except Exception as exc:
            logger.warning(
                "%s 无法加载转述结构化输出工具，将只接受普通文本: %s",
                LOG_PREFIX,
                one_line(exc, 160),
            )
            return None

    @staticmethod
    def narration_from_response(response: Any) -> str:
        text = str(getattr(response, "completion_text", "") or "").strip()
        if text:
            return text
        names = list(getattr(response, "tools_call_name", None) or [])
        arguments = list(getattr(response, "tools_call_args", None) or [])
        for index, args in enumerate(arguments):
            if index < len(names) and names[index] != "send_message_to_user":
                continue
            if not isinstance(args, dict):
                continue
            messages = args.get("messages")
            if not isinstance(messages, list):
                continue
            plain_parts: list[str] = []
            for component in messages:
                if not isinstance(component, dict) or component.get("type") != "plain":
                    continue
                component_text = str(component.get("text") or "").strip()
                if component_text:
                    plain_parts.append(component_text)
            if plain_parts:
                return "\n".join(plain_parts)
        return ""

    async def _resolve_chat_provider_id(self, owner_umo: str) -> str:
        configured = one_line(
            config_get(self.plugin.config, "narration_provider_id"), 160
        )
        if configured:
            return configured
        getter = getattr(self.plugin.context, "get_current_chat_provider_id", None)
        if callable(getter):
            provider_id = await getter(umo=owner_umo)
            if provider_id:
                return str(provider_id).strip()
        raise RuntimeError("目标会话没有可用的聊天模型 Provider。")

    async def generate_narration(self, owner_umo: str, prompt: str) -> str:
        """使用 AstrBot v4.30 context.llm_generate() 生成人格化新邮件转述。"""
        llm_generate = getattr(self.plugin.context, "llm_generate", None)
        if not callable(llm_generate):
            raise RuntimeError("当前 AstrBot Context 不支持 llm_generate 接口。")
        provider_id = await self._resolve_chat_provider_id(owner_umo)
        logger.info(
            "%s 调用 llm_generate 生成邮件转述 provider=%s session=%s",
            LOG_PREFIX,
            provider_id,
            one_line(owner_umo, 120),
        )
        persona_prompt = await self.current_persona_prompt(owner_umo)
        output_tools = self._narration_output_tool_set()
        request_prompt = (
            render_prompt("direct_narration_tool_output", narration_prompt=prompt)
            if output_tools is not None
            else prompt
        )
        kwargs: dict[str, Any] = {
            "chat_provider_id": provider_id,
            "prompt": request_prompt,
            "system_prompt": persona_prompt or None,
        }
        if output_tools is not None:
            kwargs["tools"] = output_tools
        max_tokens = optional_max_tokens(
            config_get(self.plugin.config, "narration_max_tokens", 500), 500, 64, 2000
        )
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        response = await llm_generate(**kwargs)
        text = self.narration_from_response(response)
        if not text:
            raise RuntimeError("LLM 没有返回可发送的转述内容。")
        logger.info(
            "%s LLM 邮件转述生成完成 provider=%s chars=%s",
            LOG_PREFIX,
            provider_id,
            len(text),
        )
        return text

    async def archive_narration(self, owner_umo: str, narration: str) -> None:
        conv_manager = self._conversation_manager()
        if conv_manager is None:
            raise RuntimeError("当前 AstrBot Context 不提供会话管理器。")
        cid = await conv_manager.get_curr_conversation_id(owner_umo)
        if not cid:
            cid = await conv_manager.new_conversation(
                owner_umo, title="Agent 邮件中心主动转述"
            )
        configured = str(
            config_get(self.plugin.config, "official_history_placeholder", "") or ""
        )
        placeholder = (
            ""
            if configured.strip() == "{none}"
            else configured
            if configured.strip()
            else get_prompt("history_placeholder")
        )
        await conv_manager.add_message_pair(
            cid=cid,
            user_message=_build_conversation_message("user", placeholder),
            assistant_message=_build_conversation_message("assistant", narration),
        )

    def _cron_manager(self) -> Any | None:
        manager = getattr(self.plugin.context, "cron_manager", None)
        if manager is not None:
            return manager
        nested = getattr(self.plugin.context, "context", None)
        return getattr(nested, "cron_manager", None)

    async def schedule_narration(
        self,
        account: dict[str, Any],
        mail: ParsedMail,
        owner_umo: str,
        prompt: str,
        count: int = 1,
    ) -> None:
        cron_manager = self._cron_manager()
        if cron_manager is None:
            raise RuntimeError("当前 AstrBot 运行环境不提供官方定时任务管理器。")
        delay = safe_int(
            config_get(self.plugin.config, "cron_narration_delay_seconds", 5),
            5,
            1,
            300,
        )
        run_at = datetime.now().astimezone() + timedelta(seconds=delay)
        note = render_prompt("cron_narration_note", narration_prompt=prompt)
        await cron_manager.add_active_job(
            name=(
                f"邮件转述 {account_key(account)} UID {mail.uid}"
                if count <= 1
                else f"邮件摘要 {account_key(account)} {count} 封"
            ),
            cron_expression=None,
            payload={
                "session": owner_umo,
                "sender_id": account_owner_user_id(account),
                "note": note,
                "origin": PLUGIN_NAME,
                "email_center": {
                    "account_id": account_key(account),
                    "uid": int(mail.uid),
                },
            },
            description=(
                f"转述 {account_display_name(account)} 的新邮件"
                if count <= 1
                else f"汇总 {account_display_name(account)} 的 {count} 封新邮件"
            ),
            # run_at 已带时区偏移；无 IANA 名称时交给 AstrBot 使用系统时区
            timezone=str(getattr(run_at.tzinfo, "key", "") or "") or None,
            enabled=True,
            persistent=True,
            run_once=True,
            run_at=run_at,
        )
        self.plugin._log_mail_operation(
            "schedule_narration",
            account,
            uid=mail.uid,
            detail=f"delay={delay}s",
        )

    async def send_mail_notification(
        self, account: dict[str, Any], mail: ParsedMail
    ) -> None:
        mode = self.notification_mode()
        if mode == "title":
            await self.send_title_notification(account, mail.subject, mail.uid)
            return
        owner_umo = self.resolve_notification_umo(account)
        prompt = self.render_narration_prompt(account, mail)
        if mode == "cron":
            await self.schedule_narration(account, mail, owner_umo, prompt)
            return
        await self._deliver_narration(owner_umo, prompt)

    async def _deliver_narration(self, owner_umo: str, prompt: str) -> None:
        narration = await self.generate_narration(owner_umo, prompt)
        sent = await self.plugin.context.send_message(
            owner_umo, MessageChain([Plain(narration)])
        )
        if sent is False:
            raise RuntimeError(f"AstrBot 未找到目标平台，会话 {owner_umo} 未发送。")
        if config_get(self.plugin.config, "llm_write_official_history", False):
            try:
                await self.archive_narration(owner_umo, narration)
            except Exception as exc:
                logger.warning(
                    "%s LLM 转述已发送但官方历史写入失败 session=%s error=%s",
                    LOG_PREFIX,
                    one_line(owner_umo, 120),
                    one_line(exc, 180),
                )

    def poll_interval(self) -> int:
        return safe_int(
            config_get(self.plugin.config, "poll_interval_seconds", 60), 60, 30, 86400
        )

    def merge_threshold(self) -> int:
        return safe_int(
            config_get(self.plugin.config, "notification_merge_threshold", 3), 3, 0, 100
        )

    def render_digest_prompt(
        self, account: dict[str, Any], mails: list[ParsedMail]
    ) -> str:
        per_mail = max(200, self.narration_body_limit() // max(1, len(mails)))
        blocks = []
        for number, mail in enumerate(mails, 1):
            sender = mail.from_name.strip()
            if mail.from_addr:
                sender = f"{sender} <{mail.from_addr}>" if sender else mail.from_addr
            blocks.append(
                f"[{number}] 发件人：{sender or '未知发件人'}\n"
                f"时间：{mail.date or '未知时间'}\n"
                f"主题：{mail.subject or '(无主题)'}\n"
                f"附件：{'有' if mail.has_attachments else '无'}\n"
                f"正文摘录：{mail.body_preview(per_mail) or '（无可显示正文）'}"
            )
        return render_prompt(
            "digest_narration",
            account_name=account_display_name(account),
            count=str(len(mails)),
            mail_list="\n\n".join(blocks),
        )

    async def send_digest_notification(
        self, account: dict[str, Any], mails: list[ParsedMail]
    ) -> None:
        mode = self.notification_mode()
        owner_umo = self.resolve_notification_umo(account)
        if mode == "title":
            name = account_display_name(account)
            lines = [f"📧 [{name}] 收到 {len(mails)} 封新邮件："]
            for number, mail in enumerate(mails[:10], 1):
                sender = one_line(mail.from_name or mail.from_addr or "未知发件人", 60)
                lines.append(
                    f"{number}. {one_line(mail.subject or '(无主题)', 120)} — {sender}"
                )
            if len(mails) > 10:
                lines.append(f"……另有 {len(mails) - 10} 封")
            uids = [mail.uid for mail in mails]
            lines.append(
                f"account_id: {account_key(account)} | uid: {min(uids)}-{max(uids)}"
            )
            sent = await self.plugin.context.send_message(
                owner_umo, MessageChain([Plain("\n".join(lines))])
            )
            if sent is False:
                raise RuntimeError(f"AstrBot 未找到目标平台，会话 {owner_umo} 未发送。")
            return
        prompt = self.render_digest_prompt(account, mails)
        if mode == "cron":
            await self.schedule_narration(account, mails[-1], owner_umo, prompt, count=len(mails))
            return
        await self._deliver_narration(owner_umo, prompt)

    async def check_account(self, account: dict[str, Any]) -> tuple[int, bool]:
        validation_error = validate_account(
            account, all_accounts(self.plugin.config), require_owner=True
        )
        if validation_error:
            raise ValueError(validation_error)
        if not account.get("enabled", True):
            raise ValueError("账户已关闭。")
        if not account.get("receive_enabled", True):
            raise ValueError("账户接收功能已关闭。")
        aid = account_key(account)
        async with self.plugin._lock_for(account):
            try:
                sync_result = await self.plugin.sync_service.sync_index_locked(account)
                self.plugin._index_warnings.pop(aid, None)
            except Exception as exc:
                sync_result = None
                self.plugin._index_warnings[aid] = one_line(exc, 180)
                logger.warning(
                    "%s 收信前邮件头索引同步失败，将继续执行增量收信 account=%s error=%s",
                    LOG_PREFIX,
                    aid,
                    one_line(exc, 180),
                )
            cursor_key = self.plugin._cursor_key(account)
            last_uid = await self.plugin.get_kv_data(cursor_key, None)
            if last_uid is None:
                baseline = (
                    max(0, int(sync_result.uidnext) - 1)
                    if sync_result is not None
                    else await asyncio.to_thread(
                        get_max_uid, account, self.plugin.sync_service.timeout()
                    )
                )
                await self.plugin.put_kv_data(cursor_key, int(baseline))
                self.plugin._record_status(
                    account,
                    ok=not bool(self.plugin._index_warnings.get(aid)),
                    detail=f"已建立 UID 基线 {baseline}",
                )
                return 0, True
            try:
                last_uid_int = max(0, int(last_uid))
            except (TypeError, ValueError):
                last_uid_int = 0
            items = await asyncio.to_thread(
                fetch_after_uid,
                account,
                last_uid_int,
                self.fetch_limit(),
                self.plugin.sync_service.timeout(),
            )
            threshold = self.merge_threshold()
            parsed = [item for item in items if item.mail is not None]
            if threshold and len(parsed) >= threshold:
                return await self._notify_digest(account, items, cursor_key)
            sent = 0
            for item in items:
                if item.mail is None:
                    logger.warning(
                        "%s 跳过无法解析的邮件 account=%s uid=%s error=%s",
                        LOG_PREFIX,
                        aid,
                        item.uid,
                        one_line(item.error, 160),
                    )
                    await self.plugin.put_kv_data(cursor_key, int(item.uid))
                    continue
                logger.info(
                    "%s 收到新邮件 account=%s uid=%s subject=%s",
                    LOG_PREFIX,
                    aid,
                    item.uid,
                    one_line(item.mail.subject or "(无主题)", 100),
                )
                await self._index_new_mail(account, item.mail)
                notification_status = self.plugin._status.setdefault(aid, {})
                try:
                    await self.send_mail_notification(account, item.mail)
                except Exception as exc:
                    notification_status["notification_failed"] = (
                        notification_status.get("notification_failed", 0) + 1
                    )
                    notification_status["last_notification_error_type"] = type(
                        exc
                    ).__name__
                    raise
                outcome = (
                    "notification_scheduled"
                    if self.notification_mode() == "cron"
                    else "notification_delivered"
                )
                notification_status[outcome] = notification_status.get(outcome, 0) + 1
                notification_status["last_notification_at"] = time.time()
                await self.plugin.put_kv_data(cursor_key, int(item.uid))
                sent += 1
            self.plugin._record_status(
                account,
                ok=not bool(self.plugin._index_warnings.get(aid)),
                detail=f"检查完成，新邮件 {sent} 封",
            )
            return sent, False

    async def _index_new_mail(self, account: dict[str, Any], mail: ParsedMail) -> None:
        if self.plugin._mail_index is None:
            return
        aid = account_key(account)
        state = await asyncio.to_thread(
            self.plugin._mail_index.get_state, aid, account_folder(account)
        )
        if state is None:
            return
        await asyncio.to_thread(
            self.plugin._mail_index.upsert_header,
            aid,
            account_folder(account),
            state.uidvalidity,
            mail,
        )
        await self.plugin.sync_service.cache_mail_body(account, state.uidvalidity, mail)

    async def _notify_digest(
        self, account: dict[str, Any], items: list[Any], cursor_key: str
    ) -> tuple[int, bool]:
        """一次检查到多封新邮件时合并为一条摘要通知。"""
        aid = account_key(account)
        mails = [item.mail for item in items if item.mail is not None]
        for item in items:
            if item.mail is None:
                logger.warning(
                    "%s 跳过无法解析的邮件 account=%s uid=%s error=%s",
                    LOG_PREFIX,
                    aid,
                    item.uid,
                    one_line(item.error, 160),
                )
        for mail in mails:
            await self._index_new_mail(account, mail)
        logger.info(
            "%s 收到 %s 封新邮件，合并为一条通知 account=%s uids=%s-%s",
            LOG_PREFIX,
            len(mails),
            aid,
            mails[0].uid,
            mails[-1].uid,
        )
        notification_status = self.plugin._status.setdefault(aid, {})
        try:
            await self.send_digest_notification(account, mails)
        except Exception as exc:
            notification_status["notification_failed"] = (
                notification_status.get("notification_failed", 0) + 1
            )
            notification_status["last_notification_error_type"] = type(exc).__name__
            raise
        outcome = (
            "notification_scheduled"
            if self.notification_mode() == "cron"
            else "notification_delivered"
        )
        notification_status[outcome] = notification_status.get(outcome, 0) + 1
        notification_status["last_notification_at"] = time.time()
        await self.plugin.put_kv_data(cursor_key, max(int(item.uid) for item in items))
        self.plugin._record_status(
            account,
            ok=not bool(self.plugin._index_warnings.get(aid)),
            detail=f"检查完成，新邮件 {len(mails)} 封（已合并通知）",
        )
        return len(mails), False

    async def poll_account(self, account: dict[str, Any]) -> None:
        aid = account_key(account)
        status = self.plugin._status.setdefault(aid, {})
        if time.time() < status.get("next_retry_at", 0):
            return
        failures = int(status.get("consecutive_failures", 0))
        started = time.monotonic()
        try:
            if account.get("receive_enabled", True) and account_owner_user_id(account):
                await self.check_account(account)
                if self.plugin._index_warnings.get(aid):
                    raise RuntimeError(
                        "主文件夹索引同步失败，收信游标已按实际投递结果保存。"
                    )
            elif account.get("query_enabled", True):
                await self.plugin.sync_service.sync_account_index(account)
            await self.plugin.sync_service.sync_secondary_folder_step(account)
            self.plugin._record_status(account, ok=True, detail="后台同步完成")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failures += 1
            interval = safe_int(
                config_get(self.plugin.config, "poll_interval_seconds", 60),
                60,
                30,
                86400,
            )
            delay = min(3600, interval * 2 ** min(failures - 1, 8))
            delay = min(3600, delay * random.uniform(0.8, 1.2))
            self.plugin._record_status(
                account,
                ok=False,
                detail=f"{type(exc).__name__}: {one_line(exc, 140)}",
            )
            status.update(
                consecutive_failures=failures,
                next_retry_at=time.time() + delay,
                last_error_type=type(exc).__name__,
            )
            logger.warning(
                "%s 后台轮询失败 account=%s failures=%s retry_seconds=%s error_type=%s",
                LOG_PREFIX,
                aid,
                failures,
                int(delay),
                type(exc).__name__,
            )
        finally:
            status["last_poll_duration_ms"] = round((time.monotonic() - started) * 1000)

    async def poll_loop(self) -> None:
        try:
            await asyncio.wait_for(self.plugin._stop_event.wait(), timeout=5)
            return
        except asyncio.TimeoutError:
            pass
        try:
            self.start_idle()
        except Exception as exc:
            logger.warning("%s IMAP IDLE 启动失败，使用定时轮询: %s", LOG_PREFIX, one_line(exc))
        while not self.plugin._stop_event.is_set():
            # 先清除唤醒信号再取走触发集合，轮询期间到达的推送会让下一轮立即开始
            self._wake.clear()
            triggered = set(self._idle_triggered)
            self._idle_triggered.clear()
            for account in all_accounts(self.plugin.config):
                if self.plugin._stop_event.is_set():
                    break
                if not self._wants_polling(account):
                    continue
                aid = account_key(account)
                if not self._poll_due(aid, triggered, time.time()):
                    continue
                await self.poll_account(account)
                self._last_poll[aid] = time.time()
            if self.plugin._mail_index is not None:
                try:
                    await asyncio.to_thread(self.plugin._attachment_store().prune)
                except Exception as exc:
                    logger.warning(
                        "%s 附件清理失败: %s", LOG_PREFIX, type(exc).__name__
                    )
            interval = safe_int(
                config_get(self.plugin.config, "poll_interval_seconds", 60),
                60,
                30,
                86400,
            )
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue
