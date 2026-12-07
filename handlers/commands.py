from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

from astrbot.api.event import AstrMessageEvent

from ..core.accounts import (
    account_display_name,
    account_folder,
    account_key,
    command_payload,
    parse_reply_payload,
    parse_send_payload,
    resolve_account,
)
from ..core.config import config_get, one_line, safe_int
from ..mail.imap_client import test_imap
from ..mail.smtp_client import send_mail, send_reply, test_smtp


class EmailCommandHandler:
    """/email (/邮箱) 私聊命令集处理器。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin

    async def handle_help(self, event: AstrMessageEvent):
        if not self.plugin._is_private(event):
            yield event.plain_result("❌ 邮件命令只能在私聊中使用。")
            return
        yield event.plain_result(
            "📮 Agent 邮件中心\n"
            "/email status [账户] — 查看邮箱与索引状态\n"
            "/email test [账户] — 测试 IMAP / SMTP 连通性\n"
            "/email check [账户] — 立即检查新邮件\n"
            "/email sync [账户] — 同步索引并核对云端删除\n"
            "/email list <账户> [YYYY-MM-DD] — 列出最近邮件\n"
            "/email show <账户> <UID> — 查看邮件详情\n"
            "/email send <账户> <收件人> <主题>|<正文> — 发送纯文本邮件\n"
            "/email reply <账户> <UID> <正文> — 线程回复邮件"
        )

    async def handle_status(self, event: AstrMessageEvent, account: str = ""):
        if not self.plugin._is_private(event):
            yield event.plain_result("❌ 邮件命令只能在私聊中使用。")
            return
        accounts = self.plugin._visible_accounts(event)
        if account:
            selected, error = resolve_account(accounts, account)
            if not selected:
                yield event.plain_result(f"❌ {error}")
                return
            accounts = [selected]
        if not accounts:
            yield event.plain_result("📭 当前用户没有可用的邮箱账户。")
            return
        lines = ["📊 邮箱状态"]
        for item in accounts:
            aid = account_key(item)
            status = self.plugin._status.get(aid, {})
            state = "✅" if status.get("ok") else ("❌" if status else "⏳")
            abilities = (
                "/".join(
                    name
                    for name, enabled in (
                        ("收", item.get("receive_enabled", True)),
                        ("查", item.get("query_enabled", True)),
                        ("发", item.get("send_enabled", True)),
                        ("整", item.get("organize_enabled", False)),
                    )
                    if enabled
                )
                or "无"
            )
            lines.append(
                f"{state} {account_display_name(item)} ({aid}) [{abilities}]\n"
                f"   {status.get('detail') or '尚未检查'} {status.get('checked_at') or ''}".rstrip()
            )
            if self.plugin._mail_index is not None:
                index_stats = await asyncio.to_thread(
                    self.plugin._mail_index.stats, aid, account_folder(item)
                )
                last_sync = float(index_stats.get("last_sync_at", 0) or 0)
                sync_text = (
                    datetime.fromtimestamp(last_sync).strftime("%Y-%m-%d %H:%M:%S")
                    if last_sync
                    else "尚未同步"
                )
                history_text = (
                    "历史已完整"
                    if index_stats.get("history_complete")
                    else f"历史回填至 UID {index_stats.get('history_before_uid', 0)}"
                )
                cached_mb = float(
                    index_stats.get("cached_body_bytes", 0) or 0
                ) / (1024 * 1024)
                lines.append(
                    f"   索引：有效 {index_stats.get('active', 0)}，"
                    f"云端失效 {index_stats.get('remote_missing', 0)}，"
                    f"{history_text}，{sync_text}"
                )
                lines.append(
                    f"   正文缓存：{index_stats.get('cached_bodies', 0)} 封，"
                    f"{cached_mb:.2f} MiB"
                )
                warning = self.plugin._index_warnings.get(aid, "")
                if warning:
                    lines.append(f"   ⚠️ 最近同步失败：{warning}")
        yield event.plain_result("\n".join(lines))

    async def handle_test(self, event: AstrMessageEvent, account: str = ""):
        if not self.plugin._is_private(event):
            yield event.plain_result("❌ 邮件命令只能在私聊中使用。")
            return
        selected, error = self.plugin._resolve_for_event(event, account)
        if not selected:
            yield event.plain_result(f"❌ {error}")
            return
        self.plugin._log_mail_operation("test", selected)
        timeout = self.plugin.sync_service.timeout()
        results: list[str] = []
        if selected.get("receive_enabled", True) or selected.get("query_enabled", True):
            try:
                await asyncio.to_thread(test_imap, selected, timeout)
                results.append("✅ IMAP 登录成功")
            except Exception as exc:
                results.append(f"❌ IMAP: {one_line(exc)}")
        else:
            results.append("⏭️ IMAP 接收和查询均已关闭")
        if selected.get("send_enabled", True):
            try:
                await asyncio.to_thread(test_smtp, selected, timeout)
                results.append("✅ SMTP 登录成功")
            except Exception as exc:
                results.append(f"❌ SMTP: {one_line(exc)}")
        else:
            results.append("⏭️ SMTP 发送已关闭")
        yield event.plain_result(
            f"🧪 {account_display_name(selected)}\n" + "\n".join(results)
        )

    async def handle_check(self, event: AstrMessageEvent, account: str = ""):
        if not self.plugin._is_private(event):
            yield event.plain_result("❌ 邮件命令只能在私聊中使用。")
            return
        accounts = self.plugin._visible_accounts(event)
        if account:
            selected, error = resolve_account(accounts, account)
            if not selected:
                yield event.plain_result(f"❌ {error}")
                return
            accounts = [selected]
        accounts = [item for item in accounts if item.get("receive_enabled", True)]
        if not accounts:
            yield event.plain_result("📭 没有启用接收功能的可用邮箱。")
            return
        lines: list[str] = []
        for item in accounts:
            try:
                self.plugin._log_mail_operation("check", item)
                count, baseline = await self.plugin.notification_service.check_account(
                    item
                )
                detail = (
                    "已建立基线，不推送历史邮件" if baseline else f"新邮件 {count} 封"
                )
                lines.append(f"✅ {account_display_name(item)}：{detail}")
            except Exception as exc:
                self.plugin._record_status(item, ok=False, detail=str(exc))
                lines.append(f"❌ {account_display_name(item)}：{one_line(exc)}")
        yield event.plain_result("🔍 检查完成\n" + "\n".join(lines))

    async def handle_sync(self, event: AstrMessageEvent, account: str = ""):
        if not self.plugin._is_private(event):
            yield event.plain_result("❌ 邮件命令只能在私聊中使用。")
            return
        if self.plugin._mail_index is None:
            yield event.plain_result("❌ 本地邮件头索引未启用或初始化失败。")
            return
        accounts = self.plugin._visible_accounts(event)
        if account:
            selected, error = resolve_account(accounts, account)
            if not selected:
                yield event.plain_result(f"❌ {error}")
                return
            accounts = [selected]
        accounts = [item for item in accounts if item.get("query_enabled", True)]
        if not accounts:
            yield event.plain_result("📭 没有启用查询功能的可用邮箱。")
            return
        lines: list[str] = []
        for item in accounts:
            try:
                self.plugin._log_mail_operation("sync_index", item)
                await self.plugin.sync_service.sync_account_index(
                    item, force_reconcile=True
                )
                stats = await asyncio.to_thread(
                    self.plugin._mail_index.stats,
                    account_key(item),
                    account_folder(item),
                )
                lines.append(
                    f"✅ {account_display_name(item)}：有效 {stats.get('active', 0)}，"
                    f"云端失效 {stats.get('remote_missing', 0)}，"
                    f"{'历史已完整' if stats.get('history_complete') else '历史继续回填中'}"
                )
            except Exception as exc:
                lines.append(f"❌ {account_display_name(item)}：{one_line(exc)}")
        yield event.plain_result("🔄 索引同步完成\n" + "\n".join(lines))

    async def handle_list(
        self, event: AstrMessageEvent, account: str, since_date: str = ""
    ):
        if not self.plugin._is_private(event):
            yield event.plain_result("❌ 邮件命令只能在私聊中使用。")
            return
        selected, error = self.plugin._resolve_for_event(event, account)
        if not selected:
            yield event.plain_result(f"❌ {error}")
            return
        if not selected.get("query_enabled", True):
            yield event.plain_result("❌ 该邮箱的查询功能已关闭。")
            return
        try:
            since = (
                datetime.strptime(since_date, "%Y-%m-%d")
                if since_date
                else datetime.now() - timedelta(days=7)
            )
        except ValueError:
            yield event.plain_result("❌ 日期格式应为 YYYY-MM-DD。")
            return
        try:
            self.plugin._log_mail_operation(
                "list", selected, detail=f"since={since.strftime('%Y-%m-%d')}"
            )
            mails = await self.plugin.sync_service.query_mail_headers(
                selected, since, self.plugin.sync_service.query_limit()
            )
        except Exception as exc:
            yield event.plain_result(f"❌ 查询失败：{one_line(exc)}")
            return
        if not mails:
            yield event.plain_result("📭 指定日期范围内没有邮件。")
            return
        lines = [
            f"📬 {account_display_name(selected)}（{since.strftime('%Y-%m-%d')} 起）"
        ]
        warning = self.plugin._index_warnings.get(account_key(selected), "")
        if warning:
            lines.append(f"⚠️ 云端同步失败，以下为本地缓存结果：{warning}")
        for mail in mails:
            sender = mail.from_name or mail.from_addr or "未知发件人"
            lines.append(
                f"UID {mail.uid}｜{mail.date}\n{one_line(sender, 80)}｜{one_line(mail.subject, 160)}"
            )
        yield event.plain_result("\n\n".join(lines))

    async def handle_show(self, event: AstrMessageEvent, account: str, uid: int):
        if not self.plugin._is_private(event):
            yield event.plain_result("❌ 邮件命令只能在私聊中使用。")
            return
        selected, error = self.plugin._resolve_for_event(event, account)
        if not selected:
            yield event.plain_result(f"❌ {error}")
            return
        if not selected.get("query_enabled", True):
            yield event.plain_result("❌ 该邮箱的查询功能已关闭。")
            return
        try:
            self.plugin._log_mail_operation("show", selected, uid=int(uid))
            mail = await self.plugin.sync_service.fetch_remote_detail(
                selected, int(uid)
            )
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
            f"📨 UID {mail.uid}\n"
            f"主题：{mail.subject}\n"
            f"发件人：{mail.from_name or '-'} <{mail.from_addr or '-'}>\n"
            f"回复地址：{mail.reply_to or '-'}\n"
            f"时间：{mail.date}\n附件：{attachment}\n\n{body}"
        )

    async def handle_send(self, event: AstrMessageEvent):
        if not self.plugin._is_private(event):
            yield event.plain_result("❌ 邮件命令只能在私聊中使用。")
            return
        try:
            payload = command_payload(event.message_str, ("send", "发送"))
            account_name, recipient, subject, body = parse_send_payload(payload)
        except ValueError as exc:
            yield event.plain_result(
                f"❌ {exc}\n用法：/email send <账户> <收件人> <主题>|<正文>"
            )
            return
        selected, error = self.plugin._resolve_for_event(event, account_name)
        if not selected:
            yield event.plain_result(f"❌ {error}")
            return
        if not selected.get("send_enabled", True):
            yield event.plain_result("❌ 该邮箱的发送功能已关闭。")
            return
        try:
            self.plugin._log_mail_operation("send", selected, detail="准备发送纯文本邮件")
            await asyncio.to_thread(
                send_mail,
                selected,
                recipient,
                subject,
                body,
                self.plugin.sync_service.timeout(),
            )
        except Exception as exc:
            yield event.plain_result(f"❌ 发送失败：{one_line(exc)}")
            return
        self.plugin._log_mail_operation("send_success", selected)
        yield event.plain_result(
            f"✅ 邮件已发送\n收件人：{recipient}\n主题：{subject}"
        )

    async def handle_reply(self, event: AstrMessageEvent):
        if not self.plugin._is_private(event):
            yield event.plain_result("❌ 邮件命令只能在私聊中使用。")
            return
        try:
            payload = command_payload(event.message_str, ("reply", "回复"))
            account_name, uid, body = parse_reply_payload(payload)
        except ValueError as exc:
            yield event.plain_result(
                f"❌ {exc}\n用法：/email reply <账户> <UID> <正文>"
            )
            return
        selected, error = self.plugin._resolve_for_event(event, account_name)
        if not selected:
            yield event.plain_result(f"❌ {error}")
            return
        if not selected.get("send_enabled", True):
            yield event.plain_result("❌ 该邮箱的发送功能已关闭。")
            return
        if not selected.get("query_enabled", True):
            yield event.plain_result("❌ 回复前需要启用该邮箱的查询功能。")
            return
        try:
            self.plugin._log_mail_operation("reply", selected, uid=uid)
            original = await self.plugin.sync_service.fetch_remote_detail(selected, uid)
            await asyncio.to_thread(
                send_reply,
                selected,
                original,
                body,
                self.plugin.sync_service.timeout(),
            )
        except Exception as exc:
            yield event.plain_result(f"❌ 回复失败：{one_line(exc)}")
            return
        self.plugin._log_mail_operation("reply_success", selected, uid=uid)
        reply_subject = (
            original.subject
            if original.subject.lower().startswith("re:")
            else f"Re: {original.subject}"
        )
        yield event.plain_result(
            f"✅ 回复已发送\n收件人：{original.reply_to or original.from_addr}\n主题：{reply_subject}"
        )
