from __future__ import annotations

import hashlib
from dataclasses import dataclass

from ..mail.parser import ParsedMail


def mail_content_hash(mail: ParsedMail) -> str:
    normalized = "\n".join(
        [
            str(mail.subject or ""),
            str(mail.from_name or ""),
            str(mail.from_addr or ""),
            str(mail.reply_to or ""),
            str(mail.date or ""),
            str(mail.body or ""),
        ]
    )
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def mail_identity(mail: ParsedMail) -> tuple[str, str, str]:
    gmail_msgid = str(mail.gmail_msgid or "").strip()
    if gmail_msgid:
        kind = "gmail_msgid"
        value = gmail_msgid
    else:
        message_id = "".join(str(mail.message_id or "").split()).casefold()
        if message_id:
            kind = "message_id"
            value = message_id
        else:
            kind = "header_fingerprint"
            value = "\n".join(
                (
                    str(mail.subject or "").strip(),
                    str(mail.from_addr or "").strip().casefold(),
                    str(mail.reply_to or "").strip().casefold(),
                    str(mail.date or "").strip(),
                    str(mail.references or "").strip(),
                    "1" if mail.has_attachments else "0",
                )
            )
    digest = hashlib.sha256(f"{kind}\0{value}".encode("utf-8")).hexdigest()
    return f"{kind}:{digest}", kind, value


@dataclass(slots=True)
class MailboxState:
    account_id: str
    folder: str
    uidvalidity: int
    last_synced_uid: int
    history_before_uid: int
    history_complete: bool
    last_sync_at: float
    last_reconcile_at: float


@dataclass(frozen=True, slots=True)
class IndexApplyResult:
    uidvalidity_changed: bool
    header_changes: int = 0
    remote_state_changes: int = 0
    history_state_changed: bool = False

    def __bool__(self) -> bool:
        return self.uidvalidity_changed


@dataclass(frozen=True, slots=True)
class CachedMailBody:
    account_id: str
    folder: str
    uidvalidity: int
    uid: int
    body_text: str
    content_hash: str
    size_bytes: int
    truncated: bool
    fetched_at: float
    html_text: str = ""


@dataclass(frozen=True, slots=True)
class IndexedMailFolder:
    account_id: str
    name: str
    display_name: str
    delimiter: str
    attributes: tuple[str, ...]
    selectable: bool
    special_use: str
    remote_state: str
    last_seen_at: float


@dataclass(frozen=True, slots=True)
class MailDraft:
    draft_id: str
    account_id: str
    to_addrs: tuple[str, ...]
    cc_addrs: tuple[str, ...]
    bcc_addrs: tuple[str, ...]
    subject: str
    body_text: str
    body_html: str
    reply_folder: str
    reply_uid: int | None
    reply_message_id: str
    source: str
    owner_umo: str
    owner_sender_id: str
    status: str
    revision: int
    created_at: float
    updated_at: float
    sent_at: float | None
    last_error: str
    attachment_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class IndexedMailHeader:
    account_id: str
    folder: str
    uidvalidity: int
    uid: int
    subject: str
    from_name: str
    from_addr: str
    reply_to: str
    date_text: str
    date_ts: float
    has_attachments: bool
    message_id: str
    references: str
    remote_state: str
    body_cached: bool
    body_truncated: bool
    body_fetched_at: float
    seen: bool = True
    snippet: str = ""
