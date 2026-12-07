from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

from astrbot.api.event import AstrMessageEvent

from ..core.accounts import (
    account_display_name,
    account_folder,
    account_key,
    extract_command_args,
)
from ..core.config import config_get, one_line, safe_int


class EmailCommandHandler:
    """独立中文私聊命令处理器（邮箱帮助 / 邮箱列表 / 查看邮箱 / 查看邮件）。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin

    async def handle_help(self, event: AstrMessageEvent):
        if not self.plugin._is_private(event):
            yield event.plain_result("❌ 邮件指令只能在私聊中使用。")
            return
        yield event.plain_result(
            "📮 Agent 邮件中心\n"
            "邮箱帮助 — 查看指令说明\n"
            "邮箱列表 — 查看可用邮箱账户与状态\n"
            "查看邮箱 <邮箱名或ID> [YYYY-MM-DD] — 查看指定邮箱中的近期邮件\n"
            "查看邮件 <UID> 或 查看邮件 <邮箱名或ID> <UID> — 查看指定邮件详细内容\n\n"
            "💡 发信、回复、附件与文件夹管理可直接让 Bot 代劳，或在 WebUI「邮件中心」操作。"
        )

    async def handle_list_accounts(self, event: AstrMessageEvent):
        if not self.plugin._is_private(event):
            yield event.plain_result("❌ 邮件指令只能在私聊中使用。")
            return
        accounts = self.plugin._visible_accounts(event)
        if not accounts:
            yield event.plain_result("📭 当前没有可用的邮箱账户，请在插件配置中添加。")
            return
        lines = ["📬 邮箱列表"]
        for item in accounts:
            aid = account_key(item)
            status = self.plugin._status.get(aid, {})
            state = "✅" if status.get("ok") else ("❌" if status else "⏳")
            abilities = (
                "/".join(
                    label
                    for label, enabled in (
                        ("收", item.get("receive_enabled", True)),
                        ("查", item.get("query_enabled", True)),
                        ("发", item.get("send_enabled", True)),
                        ("整", item.get("organize_enabled", False)),
                    )
                    if enabled
                )
                or "无"
            )
            detail = status.get("detail") or "等待首次检查"
            checked = status.get("checked_at") or ""
            entry = (
                f"{state} {account_display_name(item)} ({aid}) [{abilities}]\n"
                f"   状态：{detail} {checked}".rstrip()
            )
            if self.plugin._mail_index is not None:
                stats = await asyncio.to_thread(
                    self.plugin._mail_index.stats, aid, account_folder(item)
                )
                entry += f"\n   主文件夹 {account_folder(item)}：已索引 {stats.get('active', 0)} 封"
            lines.append(entry)
        lines.append("\n发送「查看邮箱 <邮箱名或ID>」即可查看邮件列表。")
        yield event.plain_result("\n".join(lines))

    async def handle_view_mailbox(self, event: AstrMessageEvent):
        if not self.plugin._is_private(event):
            yield event.plain_result("❌ 邮件指令只能在私聊中使用。")
            return
        args = extract_command_args(getattr(event, "message_str", ""), "查看邮箱")
        account_selector = ""
        since_text = ""
        if len(args) == 1:
            # 仅传一个日期且用户只有一个邮箱时，视作日期过滤
            try:
                datetime.strptime(args[0], "%Y-%m-%d")
                since_text = args[0]
            except ValueError:
                account_selector = args[0]
        elif len(args) >= 2:
            account_selector = args[0]
            since_text = args[1]

        selected, error = self.plugin._resolve_for_event(event, account_selector)
        if not selected:
            visible = self.plugin._visible_accounts(event)
            if not account_selector and len(visible) > 1:
                names = "、".join(
                    f"{account_display_name(a)}({account_key(a)})" for a in visible
                )
                yield event.plain_result(
                    f"请指定要查看的邮箱，例如：查看邮箱 {account_display_name(visible[0])}\n可选邮箱：{names}"
                )
                return
            yield event.plain_result(f"❌ {error}")
            return
        if not selected.get("query_enabled", True):
            yield event.plain_result("❌ 该邮箱的查询功能已关闭。")
            return
        try:
            since = (
                datetime.strptime(since_text, "%Y-%m-%d")
                if since_text
                else datetime.now() - timedelta(days=7)
            )
        except ValueError:
            yield event.plain_result("❌ 日期格式应为 YYYY-MM-DD，例如：查看邮箱 工作邮箱 2026-12-01")
            return
        try:
            self.plugin._log_mail_operation(
                "cmd_view_mailbox", selected, detail=f"since={since.strftime('%Y-%m-%d')}"
            )
            mails = await self.plugin.sync_service.query_mail_headers(
                selected, since, self.plugin.sync_service.query_limit()
            )
        except Exception as exc:
            yield event.plain_result(f"❌ 查询失败：{one_line(exc)}")
            return
        if not mails:
            yield event.plain_result(
                f"📭 {account_display_name(selected)} 在 {since.strftime('%Y-%m-%d')} 起没有邮件。"
            )
            return
        lines = [
            f"📬 {account_display_name(selected)}（{since.strftime('%Y-%m-%d')} 起，共 {len(mails)} 封）"
        ]
        warning = self.plugin._index_warnings.get(account_key(selected), "")
        if warning:
            lines.append(f"⚠️ 云端同步异常，以下为本地索引结果：{warning}")
        for mail in mails:
            sender = mail.from_name or mail.from_addr or "未知发件人"
            attach_tag = " 📎" if mail.has_attachments else ""
            lines.append(
                f"UID {mail.uid}｜{mail.date}{attach_tag}\n"
                f"{one_line(sender, 80)}｜{one_line(mail.subject, 160)}"
            )
        lines.append("发送「查看邮件 <UID>」可查看对应邮件详情。")
        yield event.plain_result("\n\n".join(lines))

    async def _resolve_mail_target(
        self, event: AstrMessageEvent, args: list[str]
    ) -> tuple[dict[str, Any] | None, int, str]:
        if not args:
            return None, 0, "用法：查看邮件 <UID> 或 查看邮件 <邮箱名或ID> <UID>"
        account_selector = ""
        uid_text = ""
        if len(args) == 1:
            uid_text = args[0]
        else:
            # 兼容「查看邮件 邮箱名 UID」与「查看邮件 UID 邮箱名」
            if args[1].isdecimal():
                account_selector, uid_text = args[0], args[1]
            elif args[0].isdecimal():
                uid_text, account_selector = args[0], args[1]
            else:
                return None, 0, "邮件 UID 必须是正整数，例如：查看邮件 1288 或 查看邮件 工作邮箱 1288"
        if not uid_text.isdecimal() or int(uid_text) <= 0:
            return None, 0, "邮件 UID 必须是正整数，例如：查看邮件 1288"
        uid = int(uid_text)

        if account_selector:
            selected, error = self.plugin._resolve_for_event(event, account_selector)
            if not selected:
                return None, 0, error
            return selected, uid, ""

        visible = [
            a
            for a in self.plugin._visible_accounts(event)
            if a.get("query_enabled", True)
        ]
        if not visible:
            return None, 0, "当前没有启用查询功能的可用邮箱。"
        if len(visible) == 1:
            selected, error = self.plugin._resolve_for_event(event, account_key(visible[0]))
            return selected, uid, error

        # 多邮箱只传 UID 时，优先从本地索引反查唯一命中的邮箱
        index = self.plugin._mail_index
        if index is not None:
            matched: list[dict[str, Any]] = []
            for item in visible:
                row = await asyncio.to_thread(
                    index.get_header, account_key(item), account_folder(item), uid
                )
                if row is not None:
                    matched.append(item)
            if len(matched) == 1:
                selected, error = self.plugin._resolve_for_event(
                    event, account_key(matched[0])
                )
                return selected, uid, error
            if len(matched) > 1:
                names = "、".join(account_display_name(a) for a in matched)
                return (
                    None,
                    0,
                    f"多个邮箱都存在 UID {uid}（{names}），请指定邮箱：查看邮件 <邮箱名或ID> {uid}",
                )
        names = "、".join(account_display_name(a) for a in visible)
        return (
            None,
            0,
            f"你有多个邮箱（{names}），请指定邮箱：查看邮件 <邮箱名或ID> {uid}",
        )

    async def handle_view_mail(self, event: AstrMessageEvent):
        if not self.plugin._is_private(event):
            yield event.plain_result("❌ 邮件指令只能在私聊中使用。")
            return
        args = extract_command_args(getattr(event, "message_str", ""), "查看邮件")
        selected, uid, error = await self._resolve_mail_target(event, args)
        if not selected:
            yield event.plain_result(f"❌ {error}")
            return
        if not selected.get("query_enabled", True):
            yield event.plain_result("❌ 该邮箱的查询功能已关闭。")
            return
        try:
            self.plugin._log_mail_operation("cmd_view_mail", selected, uid=uid)
            mail = await self.plugin.sync_service.fetch_remote_detail(selected, uid)
        except Exception as exc:
            yield event.plain_result(f"❌ 获取邮件失败：{one_line(exc)}")
            return
        limit = safe_int(
            config_get(self.plugin.config, "detail_body_max_chars", 12000),
            12000,
            200,
            100000,
        )
        body = mail.body_preview(limit) or "（无可显示的纯文本正文）"
        attachment = "有" if mail.has_attachments else "无"
        yield event.plain_result(
            f"📨 {account_display_name(selected)} · UID {mail.uid}\n"
            f"主题：{mail.subject}\n"
            f"发件人：{mail.from_name or '-'} <{mail.from_addr or '-'}>\n"
            f"回复地址：{mail.reply_to or '-'}\n"
            f"时间：{mail.date}\n附件：{attachment}\n\n{body}"
        )
