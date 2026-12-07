from __future__ import annotations

from .attachment_store import AttachmentQuotaError, AttachmentRecord, AttachmentStore
from .db_version import DatabaseVersionError, MailDatabaseVersion
from .draft_store import DraftStoreMixin
from .index_store import MailHeaderIndex, attachment_storage_lock
from .models import (
    CachedMailBody,
    IndexApplyResult,
    IndexedMailFolder,
    IndexedMailHeader,
    MailboxState,
    MailDraft,
    mail_content_hash,
    mail_identity,
)

__all__ = [
    "AttachmentQuotaError",
    "AttachmentRecord",
    "AttachmentStore",
    "CachedMailBody",
    "DatabaseVersionError",
    "DraftStoreMixin",
    "IndexApplyResult",
    "IndexedMailFolder",
    "IndexedMailHeader",
    "MailDatabaseVersion",
    "MailDraft",
    "MailHeaderIndex",
    "MailboxState",
    "attachment_storage_lock",
    "mail_content_hash",
    "mail_identity",
]
