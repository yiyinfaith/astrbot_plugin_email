from __future__ import annotations

import mimetypes
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from email import policy
from email.header import decode_header
from email.message import Message
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        lowered = tag.lower()
        if lowered in {"script", "style"}:
            self._ignored_depth += 1
        elif lowered in {"br", "p", "div", "li", "tr"} and not self._ignored_depth:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"} and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth and data.strip():
            self.parts.append(data.strip())

    def text(self) -> str:
        joined = " ".join(self.parts)
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in joined.splitlines()]
        return "\n".join(line for line in lines if line).strip()


def decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    decoded: list[str] = []
    for part, charset in decode_header(value):
        if isinstance(part, bytes):
            for encoding in (charset, "utf-8", "gb18030", "latin-1"):
                if not encoding:
                    continue
                try:
                    decoded.append(part.decode(encoding))
                    break
                except (LookupError, UnicodeDecodeError):
                    continue
            else:
                decoded.append(part.decode("utf-8", errors="replace"))
        else:
            decoded.append(str(part))
    return "".join(decoded).strip()


def safe_attachment_filename(
    value: str | None, content_type: str = "application/octet-stream"
) -> str:
    """保留附件展示名，同时剔除目录路径与控制字符。"""
    decoded = decode_mime_header(value).replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(char for char in decoded if ord(char) >= 32 and ord(char) != 127)
    cleaned = cleaned.strip().strip(".")[:240]
    return cleaned or "attachment" + (mimetypes.guess_extension(content_type) or ".bin")


def _html_to_text(html: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(html)
    parser.close()
    return parser.text()


def _part_text(part: Message) -> str:
    try:
        content = part.get_content()
        return content if isinstance(content, str) else str(content or "")
    except Exception:
        payload = part.get_payload(decode=True)
        if not payload:
            return ""
        charset = part.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace")


def extract_text_body(message: Message) -> tuple[str, bool]:
    plain: list[str] = []
    html: list[str] = []
    has_attachments = False
    parts = message.walk() if message.is_multipart() else [message]
    for part in parts:
        if part.is_multipart():
            continue
        disposition = (part.get_content_disposition() or "").lower()
        filename = part.get_filename()
        if (
            disposition == "attachment"
            or filename
            or part.get_content_maintype() == "image"
        ):
            has_attachments = True
            continue
        content_type = part.get_content_type().lower()
        if content_type == "text/plain":
            text = _part_text(part).strip()
            if text:
                plain.append(text)
        elif content_type == "text/html":
            text = _html_to_text(_part_text(part))
            if text:
                html.append(text)
    body = "\n\n".join(plain or html)
    return re.sub(r"\r\n?", "\n", body).strip(), has_attachments


# 超过此长度的 HTML 正文不提供排版视图，只显示纯文本
HTML_BODY_MAX_CHARS = 512 * 1024

_HTML_DROP_BLOCKS = re.compile(
    r"<(script|iframe|frame|frameset|object|embed|applet|noscript|template)\b[^>]*>.*?</\1\s*>",
    re.I | re.S,
)
_HTML_DROP_TAGS = re.compile(
    r"<(?:script|iframe|frame|frameset|object|embed|applet|base|link|meta|form|input"
    r"|button|textarea|select)\b[^>]*>",
    re.I,
)
_HTML_EVENT_ATTRS = re.compile(
    r"""\s+on[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.I
)
_HTML_SCRIPT_URLS = re.compile(
    r"""(\s(?:href|src|action|formaction|background|xlink:href)\s*=\s*["']?)\s*"""
    r"""(?:javascript|vbscript|data:text/html)[^"'\s>]*""",
    re.I,
)


def sanitize_email_html(html: str) -> str:
    """移除脚本、内嵌框架、自动跳转、表单与事件属性。

    这只是第二道防线：前端还会把 HTML 放进禁止脚本的沙箱 iframe，并用 CSP 拦截远程资源。
    """
    text = str(html or "")
    if not text.strip() or len(text) > HTML_BODY_MAX_CHARS:
        return ""
    text = _HTML_DROP_BLOCKS.sub("", text)
    text = _HTML_DROP_TAGS.sub("", text)
    text = _HTML_EVENT_ATTRS.sub("", text)
    text = _HTML_SCRIPT_URLS.sub(r"\1#", text)
    return text.strip()


def extract_html_body(message: Message) -> str:
    """返回第一个非附件 text/html 段的 HTML（已做基础清理）。"""
    parts = message.walk() if message.is_multipart() else [message]
    for part in parts:
        if part.is_multipart():
            continue
        if (part.get_content_disposition() or "").lower() == "attachment":
            continue
        if part.get_content_type().lower() == "text/html":
            return sanitize_email_html(_part_text(part))
    return ""


def _format_date(value: str | None) -> tuple[str, float]:
    if not value:
        return "未知时间", 0.0
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return parsed.strftime("%Y-%m-%d %H:%M:%S"), parsed.timestamp()
    except (TypeError, ValueError, OverflowError):
        return decode_mime_header(value), 0.0


@dataclass(slots=True)
class ParsedMail:
    uid: int
    subject: str
    from_name: str
    from_addr: str
    reply_to: str
    date: str
    timestamp: float
    body: str
    has_attachments: bool
    message_id: str
    references: str
    gmail_msgid: str = ""
    html: str = ""
    # None 表示本次读取没有拿到已读状态（例如只取了邮件头）
    seen: bool | None = None

    def body_preview(self, limit: int) -> str:
        if limit <= 0 or len(self.body) <= limit:
            return self.body
        return self.body[:limit].rstrip() + "…"


def parse_mail(raw: bytes, uid: int) -> ParsedMail:
    message = BytesParser(policy=policy.default).parsebytes(raw)
    subject = decode_mime_header(message.get("Subject")) or "(无主题)"
    from_name_raw, from_addr = parseaddr(decode_mime_header(message.get("From")))
    _, reply_addr = parseaddr(decode_mime_header(message.get("Reply-To")))
    date_text, timestamp = _format_date(message.get("Date"))
    body, has_attachments = extract_text_body(message)
    return ParsedMail(
        uid=int(uid),
        subject=subject,
        from_name=decode_mime_header(from_name_raw),
        from_addr=from_addr.strip(),
        reply_to=(reply_addr or from_addr).strip(),
        date=date_text,
        timestamp=timestamp,
        body=body,
        has_attachments=has_attachments,
        message_id=str(message.get("Message-ID") or "").strip(),
        references=str(message.get("References") or "").strip(),
        html=extract_html_body(message),
    )


def parse_since_date(value: str | None, *, default_days: int = 7) -> datetime:
    if value:
        return datetime.strptime(value, "%Y-%m-%d")
    return datetime.now().replace(microsecond=0) - timedelta(days=default_days)
