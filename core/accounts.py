from __future__ import annotations

import hashlib
import re
import shlex
from collections.abc import Iterable
from typing import Any

from .config import config_get, one_line

_ACCOUNT_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]+")


def split_private_umo(value: Any) -> tuple[str, str]:
    """解析私聊目标字符串，返回 (platform_hint, user_id)。"""
    text = str(value or "").strip()
    marker = ":FriendMessage:"
    if marker in text:
        platform_part, user_part = text.split(marker, 1)
        return platform_part.strip(), user_part.strip()
    return "", text


def private_user_id(value: Any) -> str:
    """标准化私聊用户 ID；误粘贴完整私聊 UMO 时自动提取 FriendMessage 后的 ID。"""
    _, user_id = split_private_umo(value)
    return user_id


def account_owner_user_id(account: dict[str, Any]) -> str:
    return private_user_id(account.get("owner_user_id"))


def account_target_platform(account: dict[str, Any]) -> str:
    configured = str(account.get("target_platform") or "").strip()
    if configured:
        return configured
    umo_platform, _ = split_private_umo(account.get("owner_user_id"))
    return umo_platform or "aiocqhttp"


def account_key(account: dict[str, Any]) -> str:
    aid = one_line(account.get("account_id"), 80)
    if aid:
        return aid
    address = one_line(account.get("email"), 120)
    return hashlib.sha256(address.encode("utf-8")).hexdigest()[:16]


def account_folder(account: dict[str, Any]) -> str:
    return str(account.get("folder") or "INBOX").strip() or "INBOX"


def account_display_name(account: dict[str, Any]) -> str:
    return one_line(
        account.get("name") or account.get("email") or account.get("account_id") or "邮箱",
        80,
    )


def all_accounts(config: Any) -> list[dict[str, Any]]:
    raw = config_get(config, "mail_accounts", [])
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def enabled_accounts(config: Any) -> list[dict[str, Any]]:
    return [item for item in all_accounts(config) if item.get("enabled", True)]


def validate_account(
    account: dict[str, Any],
    accounts: list[dict[str, Any]],
    *,
    require_owner: bool = False,
) -> str:
    aid = one_line(account.get("account_id"), 80)
    if not aid or not _ACCOUNT_ID_PATTERN.fullmatch(aid):
        return "account_id 不能为空，且只能包含字母、数字、下划线和短横线。"
    duplicates = [item for item in accounts if one_line(item.get("account_id"), 80) == aid]
    if len(duplicates) != 1:
        return f"account_id“{aid}”不唯一，请修正配置。"
    if require_owner and not account_owner_user_id(account):
        return "账户未绑定私聊目标用户 ID。"
    return ""


def is_admin(sender_id: str, config: Any) -> bool:
    admins = config_get(config, "admin_uids", [])
    return str(sender_id or "").strip() in {
        str(item).strip() for item in admins if str(item).strip()
    }


def visible_accounts(config: Any, *, sender_id: str) -> list[dict[str, Any]]:
    accounts = enabled_accounts(config)
    if is_admin(sender_id, config):
        return accounts
    normalized_sender = private_user_id(sender_id)
    return [
        item
        for item in accounts
        if account_owner_user_id(item) == normalized_sender
    ]


def resolve_account(
    accounts: list[dict[str, Any]], selector: str
) -> tuple[dict[str, Any] | None, str]:
    selector = str(selector or "").strip()
    if not selector:
        if len(accounts) == 1:
            return accounts[0], ""
        return None, "请指定邮箱账户。"
    id_matches = [
        item for item in accounts if str(item.get("account_id") or "").strip() == selector
    ]
    if len(id_matches) == 1:
        return id_matches[0], ""
    if len(id_matches) > 1:
        return None, "存在重复的 account_id，请先修正插件配置。"
    name_matches = [
        item for item in accounts if str(item.get("name") or "").strip() == selector
    ]
    if len(name_matches) == 1:
        return name_matches[0], ""
    if len(name_matches) > 1:
        return None, "存在同名账户，请改用唯一的 account_id。"
    return None, f"未找到邮箱账户“{selector}”。"


def command_payload(message: str, subcommands: str | Iterable[str]) -> str:
    """提取子命令后的完整文本参数，同时支持英文命令和中文别名。"""
    text = str(message or "").strip()
    if not text:
        return ""
    wanted = (
        {subcommands.lower()}
        if isinstance(subcommands, str)
        else {str(item).lower() for item in subcommands if str(item).strip()}
    )
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    for index, token in enumerate(tokens):
        if token.lower() in wanted:
            return " ".join(tokens[index + 1 :]).strip()
    return ""


def parse_send_payload(payload: str) -> tuple[str, str, str, str]:
    head, separator, body = payload.partition("|")
    if not separator:
        raise ValueError("主题与正文之间缺少 | 分隔符。")
    try:
        parts = shlex.split(head)
    except ValueError as exc:
        raise ValueError("收件人或主题中的引号未正确闭合。") from exc
    if len(parts) < 3:
        raise ValueError("需要账户、收件人和主题。")
    account, recipient = parts[0], parts[1]
    subject = " ".join(parts[2:]).strip()
    if not subject or not body.strip():
        raise ValueError("主题和正文不能为空。")
    return account, recipient, subject, body.strip()


def parse_reply_payload(payload: str) -> tuple[str, int, str]:
    parts = payload.split(maxsplit=2)
    if len(parts) < 3:
        raise ValueError("需要账户、邮件 UID 和回复正文。")
    try:
        uid = int(parts[1])
    except ValueError as exc:
        raise ValueError("邮件 UID 必须是正整数。") from exc
    if uid <= 0 or not parts[2].strip():
        raise ValueError("邮件 UID 和回复正文无效。")
    return parts[0], uid, parts[2].strip()
