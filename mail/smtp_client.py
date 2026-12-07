from __future__ import annotations

import hashlib
import re
import smtplib
import ssl
from collections.abc import Iterable
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from typing import Any

from ..core.oauth import is_oauth, xoauth2_string
from ..core.proxy import ProxyConfig, create_connection, proxy_config_from_account
from .parser import ParsedMail, safe_attachment_filename


class _ProxySMTP(smtplib.SMTP):
    def __init__(
        self, host: str, port: int, *, timeout: int, proxy: ProxyConfig
    ) -> None:
        self._mail_proxy = proxy
        super().__init__(host, port, timeout=timeout)

    def _get_socket(self, host, port, timeout):
        return create_connection(
            (host, port), proxy=self._mail_proxy, timeout=timeout
        )


class _ProxySMTPSSL(smtplib.SMTP_SSL):
    def __init__(
        self,
        host: str,
        port: int,
        *,
        timeout: int,
        context: ssl.SSLContext,
        proxy: ProxyConfig,
    ) -> None:
        self._mail_proxy = proxy
        super().__init__(host, port, timeout=timeout, context=context)

    def _get_socket(self, host, port, timeout):
        raw_socket = create_connection(
            (host, port), proxy=self._mail_proxy, timeout=timeout
        )
        return self.context.wrap_socket(raw_socket, server_hostname=host)


def _smtp_identity(account: dict[str, Any]) -> tuple[str, str, str]:
    email_addr = str(account.get("email") or "").strip()
    username = str(
        account.get("smtp_username") or account.get("username") or email_addr
    ).strip()
    password = str(account.get("smtp_password") or account.get("password") or "")
    if not email_addr or "@" not in parseaddr(email_addr)[1]:
        raise ValueError("发件邮箱地址无效。")
    if not username or (not password and not is_oauth(account)):
        raise ValueError("SMTP 用户名或授权码未配置。")
    return email_addr, username, password


def _login(client: smtplib.SMTP, account: dict[str, Any], timeout: int) -> None:
    _, username, password = _smtp_identity(account)
    if is_oauth(account):
        auth_string = xoauth2_string(account, username, timeout)
        client.ehlo_or_helo_if_needed()
        # 认证失败时服务器会发来错误详情作为质询，按规范回空行结束
        client.auth(
            "XOAUTH2",
            lambda challenge=None: auth_string if challenge is None else "",
            initial_response_ok=True,
        )
    else:
        client.login(username, password)


def _validate_header(value: str, label: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        raise ValueError(f"{label}不能为空。")
    if "\r" in cleaned or "\n" in cleaned:
        raise ValueError(f"{label}不能包含换行。")
    return cleaned


def _set_origin_headers(message: EmailMessage, from_addr: str) -> None:
    """RFC 5322 要求 Date；缺少 Date / Message-ID 的邮件常被判为垃圾邮件。"""
    message["Date"] = formatdate(localtime=True)
    domain = from_addr.rsplit("@", 1)[-1].strip() or None
    message["Message-ID"] = make_msgid(domain=domain)


def _connect(account: dict[str, Any], timeout: int):
    host = str(account.get("smtp_host") or "").strip()
    try:
        port = int(account.get("smtp_port") or 465)
    except (TypeError, ValueError):
        port = 465
    security = str(account.get("smtp_security") or "ssl").lower()
    if not host or port <= 0:
        raise ValueError("SMTP 服务器或端口配置无效。")
    context = ssl.create_default_context()
    proxy = proxy_config_from_account(account)
    if security == "ssl":
        if proxy.enabled:
            return _ProxySMTPSSL(
                host, port, timeout=timeout, context=context, proxy=proxy
            )
        return smtplib.SMTP_SSL(host, port, timeout=timeout, context=context)
    if security == "starttls":
        client = (
            _ProxySMTP(host, port, timeout=timeout, proxy=proxy)
            if proxy.enabled
            else smtplib.SMTP(host, port, timeout=timeout)
        )
        try:
            client.ehlo()
            client.starttls(context=context)
            client.ehlo()
        except BaseException:
            client.close()
            raise
        return client
    raise ValueError("SMTP 安全模式仅支持 ssl 或 starttls。")


def build_message(
    account: dict[str, Any],
    recipient: str,
    subject: str,
    body: str,
    *,
    original: ParsedMail | None = None,
) -> EmailMessage:
    from_addr, _, _ = _smtp_identity(account)
    _, to_addr = parseaddr(_validate_header(recipient, "收件人"))
    if not to_addr or "@" not in to_addr:
        raise ValueError("收件人邮箱地址无效。")
    subject = _validate_header(subject, "主题")
    if not subject.strip():
        raise ValueError("主题不能为空。")
    body = str(body or "").strip()
    if not body:
        raise ValueError("正文不能为空。")
    message = EmailMessage()
    sender_name = str(account.get("sender_name") or "AstrBot").strip()
    message["From"] = formataddr((sender_name, from_addr))
    _set_origin_headers(message, from_addr)
    message["To"] = to_addr
    message["Subject"] = subject
    if original and original.message_id:
        message["In-Reply-To"] = original.message_id
        references = " ".join(
            part for part in (original.references, original.message_id) if part
        ).strip()
        if references:
            message["References"] = references
    message.set_content(body)
    return message


def _validated_addresses(values: Iterable[str], label: str) -> list[str]:
    addresses: list[str] = []
    for value in values:
        _, address = parseaddr(_validate_header(str(value), label))
        if not address or "@" not in address:
            raise ValueError(f"{label}邮箱地址无效：{value}")
        addresses.append(address)
    return addresses


def build_draft_message(
    account: dict[str, Any],
    to_addrs: Iterable[str],
    cc_addrs: Iterable[str],
    bcc_addrs: Iterable[str],
    subject: str,
    body: str,
    *,
    original: ParsedMail | None = None,
    attachments: Iterable[Any] = (),
) -> EmailMessage:
    """构造带受控附件和可选回复线程头的 MIME 邮件。"""
    from_addr, _, _ = _smtp_identity(account)
    to_values = _validated_addresses(to_addrs, "收件人")
    cc_values = _validated_addresses(cc_addrs, "抄送")
    bcc_values = _validated_addresses(bcc_addrs, "密送")
    if not to_values:
        raise ValueError("至少需要一个收件人。")
    subject = _validate_header(subject, "主题")
    if not subject.strip():
        raise ValueError("主题不能为空。")
    body = str(body or "").strip()
    if not body:
        raise ValueError("正文不能为空。")
    message = EmailMessage()
    sender_name = str(account.get("sender_name") or "AstrBot").strip()
    message["From"] = formataddr((sender_name, from_addr))
    _set_origin_headers(message, from_addr)
    message["To"] = ", ".join(to_values)
    if cc_values:
        message["Cc"] = ", ".join(cc_values)
    if bcc_values:
        message["Bcc"] = ", ".join(bcc_values)
    message["Subject"] = subject
    if original and original.message_id:
        message["In-Reply-To"] = original.message_id
        references = " ".join(
            part for part in (original.references, original.message_id) if part
        ).strip()
        if references:
            message["References"] = references
    message.set_content(body)
    for attachment in attachments:
        expected_size = int(attachment.size_bytes)
        if expected_size < 0:
            raise ValueError("附件大小无效。")
        with attachment.path.open("rb") as source:
            payload = source.read(expected_size + 1)
        if (
            len(payload) != expected_size
            or hashlib.sha256(payload).hexdigest() != attachment.sha256
        ):
            raise ValueError("附件内容缺失或已改变，请重新添加附件。")
        content_type = str(
            attachment.content_type or "application/octet-stream"
        ).lower()
        if not re.fullmatch(
            r"[a-z0-9!#$&^_.+-]+/[a-z0-9!#$&^_.+-]+", content_type
        ):
            content_type = "application/octet-stream"
        maintype, subtype = content_type.split("/", 1)
        message.add_attachment(
            payload,
            maintype=maintype,
            subtype=subtype,
            filename=safe_attachment_filename(attachment.filename, content_type),
        )
    return message


def send_message(
    account: dict[str, Any], message: EmailMessage, timeout: int = 20
) -> None:
    _smtp_identity(account)
    client = _connect(account, timeout)
    try:
        _login(client, account, timeout)
        refused = client.send_message(message)
        if refused:
            raise RuntimeError("SMTP 服务器拒收了部分或全部收件人。")
    finally:
        try:
            client.quit()
        except Exception:
            try:
                client.close()
            except Exception:
                pass


def send_mail(
    account: dict[str, Any],
    recipient: str,
    subject: str,
    body: str,
    timeout: int = 20,
) -> None:
    send_message(account, build_message(account, recipient, subject, body), timeout)


def send_draft_message(
    account: dict[str, Any],
    to_addrs: Iterable[str],
    cc_addrs: Iterable[str],
    bcc_addrs: Iterable[str],
    subject: str,
    body: str,
    timeout: int = 20,
    *,
    original: ParsedMail | None = None,
    attachments: Iterable[Any] = (),
) -> None:
    message = build_draft_message(
        account,
        to_addrs,
        cc_addrs,
        bcc_addrs,
        subject,
        body,
        original=original,
        attachments=attachments,
    )
    send_message(account, message, timeout)


def send_reply(
    account: dict[str, Any],
    original: ParsedMail,
    body: str,
    timeout: int = 20,
) -> None:
    recipient = original.reply_to or original.from_addr
    if not recipient:
        raise ValueError("原邮件没有可用的回复地址。")
    subject = original.subject.strip() or "(无主题)"
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    send_message(
        account,
        build_message(account, recipient, subject, body, original=original),
        timeout,
    )


def test_smtp(account: dict[str, Any], timeout: int = 20) -> None:
    _smtp_identity(account)
    client = _connect(account, timeout)
    try:
        _login(client, account, timeout)
        code, _ = client.noop()
        if int(code) >= 400:
            raise RuntimeError("SMTP NOOP 测试失败。")
    finally:
        try:
            client.quit()
        except Exception:
            try:
                client.close()
            except Exception:
                pass
