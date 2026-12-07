from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from ..core.constants import BODY_FORMAT_VERSION
from ..mail.parser import ParsedMail
from .db_version import MailDatabaseVersion
from .draft_store import DraftStoreMixin
from .models import (
    CachedMailBody,
    IndexApplyResult,
    IndexedMailFolder,
    IndexedMailHeader,
    MailboxState,
    mail_identity,
)

MESSAGE_RELOCATION_GRACE_SECONDS = 86400
_ATTACHMENT_LOCKS: dict[str, threading.RLock] = {}
_ATTACHMENT_LOCKS_GUARD = threading.Lock()


def attachment_storage_lock(path: Path) -> threading.RLock:
    key = str(Path(path).resolve())
    with _ATTACHMENT_LOCKS_GUARD:
        return _ATTACHMENT_LOCKS.setdefault(key, threading.RLock())


class MailHeaderIndex(DraftStoreMixin):
    """本地 SQLite 邮件头索引、文件夹目录、正文缓存与安全草稿存储。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _storage_lock(self) -> threading.RLock:
        return attachment_storage_lock(self.path)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            is_new_database = MailDatabaseVersion.verify_or_prepare(connection)
            MailDatabaseVersion.create_version_table(connection)
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS mailboxes (
                    account_id TEXT NOT NULL,
                    folder TEXT NOT NULL,
                    uidvalidity INTEGER NOT NULL,
                    last_synced_uid INTEGER NOT NULL DEFAULT 0,
                    history_before_uid INTEGER NOT NULL DEFAULT 0,
                    history_complete INTEGER NOT NULL DEFAULT 0,
                    last_sync_at REAL NOT NULL DEFAULT 0,
                    last_reconcile_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (account_id, folder)
                );

                CREATE TABLE IF NOT EXISTS mail_messages (
                    account_id TEXT NOT NULL,
                    message_key TEXT NOT NULL,
                    identity_kind TEXT NOT NULL,
                    identity_value TEXT NOT NULL,
                    message_id TEXT NOT NULL DEFAULT '',
                    gmail_msgid TEXT NOT NULL DEFAULT '',
                    first_seen_at REAL NOT NULL DEFAULT 0,
                    last_seen_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (account_id, message_key)
                );

                CREATE INDEX IF NOT EXISTS idx_mail_messages_identity
                ON mail_messages (account_id, identity_kind, identity_value);

                CREATE TABLE IF NOT EXISTS mail_headers (
                    account_id TEXT NOT NULL,
                    folder TEXT NOT NULL,
                    uidvalidity INTEGER NOT NULL,
                    uid INTEGER NOT NULL,
                    message_key TEXT NOT NULL,
                    subject TEXT NOT NULL DEFAULT '',
                    from_name TEXT NOT NULL DEFAULT '',
                    from_addr TEXT NOT NULL DEFAULT '',
                    reply_to TEXT NOT NULL DEFAULT '',
                    date_text TEXT NOT NULL DEFAULT '',
                    date_ts REAL NOT NULL DEFAULT 0,
                    has_attachments INTEGER NOT NULL DEFAULT 0,
                    message_id TEXT NOT NULL DEFAULT '',
                    references_text TEXT NOT NULL DEFAULT '',
                    remote_state TEXT NOT NULL DEFAULT 'active',
                    last_seen_at REAL NOT NULL DEFAULT 0,
                    seen INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (account_id, folder, uidvalidity, uid),
                    FOREIGN KEY (account_id, message_key)
                        REFERENCES mail_messages (account_id, message_key)
                );

                CREATE INDEX IF NOT EXISTS idx_mail_headers_query
                ON mail_headers (
                    account_id, folder, uidvalidity, remote_state, date_ts DESC, uid DESC
                );

                CREATE TABLE IF NOT EXISTS mail_bodies (
                    account_id TEXT NOT NULL,
                    message_key TEXT NOT NULL,
                    body_text TEXT NOT NULL DEFAULT '',
                    html_text TEXT NOT NULL DEFAULT '',
                    format_version INTEGER NOT NULL DEFAULT 0,
                    content_hash TEXT NOT NULL DEFAULT '',
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    truncated INTEGER NOT NULL DEFAULT 0,
                    fetched_at REAL NOT NULL DEFAULT 0,
                    last_accessed_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (account_id, message_key),
                    FOREIGN KEY (account_id, message_key)
                        REFERENCES mail_messages (account_id, message_key)
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_mail_bodies_eviction
                ON mail_bodies (last_accessed_at, fetched_at);

                CREATE TABLE IF NOT EXISTS mail_folders (
                    account_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    delimiter TEXT NOT NULL DEFAULT '',
                    attributes_json TEXT NOT NULL DEFAULT '[]',
                    selectable INTEGER NOT NULL DEFAULT 1,
                    special_use TEXT NOT NULL DEFAULT '',
                    remote_state TEXT NOT NULL DEFAULT 'active',
                    last_seen_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (account_id, name)
                );

                CREATE INDEX IF NOT EXISTS idx_mail_folders_list
                ON mail_folders (account_id, remote_state, special_use, name);

                CREATE TABLE IF NOT EXISTS mail_drafts (
                    draft_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    to_json TEXT NOT NULL DEFAULT '[]',
                    cc_json TEXT NOT NULL DEFAULT '[]',
                    bcc_json TEXT NOT NULL DEFAULT '[]',
                    subject TEXT NOT NULL DEFAULT '',
                    body_text TEXT NOT NULL DEFAULT '',
                    body_html TEXT NOT NULL DEFAULT '',
                    reply_folder TEXT NOT NULL DEFAULT '',
                    reply_uid INTEGER,
                    reply_message_id TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'user'
                        CHECK (source IN ('user', 'bot')),
                    owner_umo TEXT NOT NULL DEFAULT '',
                    owner_sender_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'editing'
                        CHECK (status IN (
                            'editing', 'pending_review', 'approved', 'sending',
                            'sent', 'failed', 'cancelled'
                        )),
                    revision INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    sent_at REAL,
                    last_error TEXT NOT NULL DEFAULT '',
                    attachment_ids_json TEXT NOT NULL DEFAULT '[]'
                );

                CREATE INDEX IF NOT EXISTS idx_mail_drafts_list
                ON mail_drafts (account_id, status, updated_at DESC);
                """
            )
            MailDatabaseVersion.create_attachment_table(connection)
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS mail_send_confirmations (
                    confirmation_id TEXT PRIMARY KEY,
                    token_hash TEXT NOT NULL UNIQUE,
                    draft_id TEXT NOT NULL,
                    draft_revision INTEGER NOT NULL,
                    owner_umo TEXT NOT NULL,
                    owner_sender_id TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    consumed_at REAL,
                    created_at REAL NOT NULL,
                    FOREIGN KEY (draft_id) REFERENCES mail_drafts (draft_id)
                        ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_mail_send_confirmations_draft
                ON mail_send_confirmations (draft_id, consumed_at, expires_at);
                """
            )
            if is_new_database:
                MailDatabaseVersion.record_current_version(connection)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _row_to_folder(row: sqlite3.Row) -> IndexedMailFolder:
        try:
            attributes = json.loads(str(row["attributes_json"] or "[]"))
        except (TypeError, ValueError, json.JSONDecodeError):
            attributes = []
        return IndexedMailFolder(
            account_id=str(row["account_id"]),
            name=str(row["name"]),
            display_name=str(row["display_name"]),
            delimiter=str(row["delimiter"]),
            attributes=tuple(str(item) for item in attributes),
            selectable=bool(row["selectable"]),
            special_use=str(row["special_use"]),
            remote_state=str(row["remote_state"]),
            last_seen_at=float(row["last_seen_at"]),
        )

    def replace_folders(self, account_id: str, folders) -> int:
        now = time.time()
        rows = []
        for folder in folders:
            getter = (
                folder.get
                if isinstance(folder, dict)
                else lambda key, default=None, _f=folder: getattr(_f, key, default)
            )
            name = str(getter("name", "") or "").strip()
            if not name:
                continue
            rows.append(
                (
                    account_id,
                    name,
                    str(getter("display_name", name) or name),
                    str(getter("delimiter", "") or ""),
                    json.dumps(list(getter("attributes", ()) or ()), ensure_ascii=False),
                    1 if getter("selectable", True) else 0,
                    str(getter("special_use", "") or ""),
                    "active",
                    now,
                )
            )
        with self._connection() as connection:
            connection.execute(
                "UPDATE mail_folders SET remote_state = 'remote_missing' WHERE account_id = ?",
                (account_id,),
            )
            if rows:
                connection.executemany(
                    """
                    INSERT INTO mail_folders (
                        account_id, name, display_name, delimiter, attributes_json,
                        selectable, special_use, remote_state, last_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account_id, name) DO UPDATE SET
                        display_name = excluded.display_name,
                        delimiter = excluded.delimiter,
                        attributes_json = excluded.attributes_json,
                        selectable = excluded.selectable,
                        special_use = excluded.special_use,
                        remote_state = 'active',
                        last_seen_at = excluded.last_seen_at
                    """,
                    rows,
                )
        return len(rows)

    def list_folders(
        self, account_id: str, *, active_only: bool = True
    ) -> list[IndexedMailFolder]:
        where = " AND remote_state = 'active'" if active_only else ""
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM mail_folders
                WHERE account_id = ?{where}
                ORDER BY CASE special_use WHEN 'inbox' THEN 0 ELSE 1 END,
                         name COLLATE NOCASE
                """,
                (account_id,),
            ).fetchall()
        return [self._row_to_folder(row) for row in rows]

    def get_state(self, account_id: str, folder: str) -> MailboxState | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT account_id, folder, uidvalidity, last_synced_uid,
                       history_before_uid, history_complete,
                       last_sync_at, last_reconcile_at
                FROM mailboxes WHERE account_id = ? AND folder = ?
                """,
                (account_id, folder),
            ).fetchone()
        if row is None:
            return None
        return MailboxState(
            account_id=str(row["account_id"]),
            folder=str(row["folder"]),
            uidvalidity=int(row["uidvalidity"]),
            last_synced_uid=int(row["last_synced_uid"]),
            history_before_uid=int(row["history_before_uid"]),
            history_complete=bool(row["history_complete"]),
            last_sync_at=float(row["last_sync_at"]),
            last_reconcile_at=float(row["last_reconcile_at"]),
        )

    @staticmethod
    def _upsert_message(
        connection: sqlite3.Connection,
        account_id: str,
        mail: ParsedMail,
        now: float,
    ) -> str:
        message_key, identity_kind, identity_value = mail_identity(mail)
        connection.execute(
            """
            INSERT INTO mail_messages (
                account_id, message_key, identity_kind, identity_value,
                message_id, gmail_msgid, first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id, message_key) DO UPDATE SET
                message_id = CASE
                    WHEN excluded.message_id != '' THEN excluded.message_id
                    ELSE mail_messages.message_id
                END,
                gmail_msgid = CASE
                    WHEN excluded.gmail_msgid != '' THEN excluded.gmail_msgid
                    ELSE mail_messages.gmail_msgid
                END,
                last_seen_at = excluded.last_seen_at
            """,
            (
                account_id,
                message_key,
                identity_kind,
                identity_value,
                str(mail.message_id or ""),
                str(mail.gmail_msgid or ""),
                now,
                now,
            ),
        )
        return message_key

    @staticmethod
    def _message_key_for_location(
        connection: sqlite3.Connection,
        account_id: str,
        folder: str,
        uidvalidity: int,
        uid: int,
        *,
        active_only: bool = False,
    ) -> str | None:
        active_clause = " AND remote_state = 'active'" if active_only else ""
        row = connection.execute(
            f"""
            SELECT message_key FROM mail_headers
            WHERE account_id = ? AND folder = ? AND uidvalidity = ? AND uid = ?
              {active_clause}
            """,
            (account_id, folder, int(uidvalidity), int(uid)),
        ).fetchone()
        return str(row["message_key"]) if row is not None else None

    @staticmethod
    def _header_values(
        account_id: str,
        folder: str,
        uidvalidity: int,
        mail: ParsedMail,
        message_key: str,
        now: float,
    ) -> tuple:
        return (
            account_id,
            folder,
            int(uidvalidity),
            int(mail.uid),
            message_key,
            str(mail.subject or ""),
            str(mail.from_name or ""),
            str(mail.from_addr or ""),
            str(mail.reply_to or ""),
            str(mail.date or ""),
            float(mail.timestamp or 0),
            1 if mail.has_attachments else 0,
            str(mail.message_id or ""),
            str(mail.references or ""),
            "active",
            now,
        )

    def apply_sync(
        self,
        account_id: str,
        folder: str,
        uidvalidity: int,
        scanned_through_uid: int,
        headers: list[ParsedMail],
        remote_uids: set[int] | None = None,
        history_before_uid: int | None = None,
        history_complete: bool | None = None,
        unseen_uids: set[int] | None = None,
    ) -> IndexApplyResult:
        now = time.time()
        header_changes = 0
        remote_state_changes = 0
        with self._connection() as connection:
            previous = connection.execute(
                "SELECT uidvalidity FROM mailboxes WHERE account_id = ? AND folder = ?",
                (account_id, folder),
            ).fetchone()
            changed = previous is not None and int(previous["uidvalidity"]) != int(
                uidvalidity
            )
            if changed:
                connection.execute(
                    """
                    UPDATE mail_headers SET remote_state = 'stale_uidvalidity'
                    WHERE account_id = ? AND folder = ? AND remote_state != 'stale_uidvalidity'
                    """,
                    (account_id, folder),
                )

            previous_synced = 0
            previous_history_before = 0
            previous_history_complete = False
            previous_reconcile = 0.0
            if previous is not None and not changed:
                state = connection.execute(
                    """
                    SELECT last_synced_uid, history_before_uid,
                           history_complete, last_reconcile_at FROM mailboxes
                    WHERE account_id = ? AND folder = ?
                    """,
                    (account_id, folder),
                ).fetchone()
                if state is not None:
                    previous_synced = int(state["last_synced_uid"])
                    previous_history_before = int(state["history_before_uid"])
                    previous_history_complete = bool(state["history_complete"])
                    previous_reconcile = float(state["last_reconcile_at"])

            next_history_before = (
                max(0, int(history_before_uid))
                if history_before_uid is not None
                else previous_history_before
            )
            next_history_complete = (
                bool(history_complete)
                if history_complete is not None
                else previous_history_complete
            )
            history_state_changed = (
                previous is None
                or changed
                or next_history_before != previous_history_before
                or next_history_complete != previous_history_complete
            )

            connection.execute(
                """
                INSERT INTO mailboxes (
                    account_id, folder, uidvalidity, last_synced_uid,
                    history_before_uid, history_complete,
                    last_sync_at, last_reconcile_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, folder) DO UPDATE SET
                    uidvalidity = excluded.uidvalidity,
                    last_synced_uid = excluded.last_synced_uid,
                    history_before_uid = excluded.history_before_uid,
                    history_complete = excluded.history_complete,
                    last_sync_at = excluded.last_sync_at,
                    last_reconcile_at = excluded.last_reconcile_at
                """,
                (
                    account_id,
                    folder,
                    int(uidvalidity),
                    max(previous_synced, int(scanned_through_uid)),
                    next_history_before,
                    1 if next_history_complete else 0,
                    now,
                    now if remote_uids is not None else previous_reconcile,
                ),
            )

            if headers:
                header_values = []
                for mail in headers:
                    message_key = self._upsert_message(
                        connection, account_id, mail, now
                    )
                    header_values.append(
                        self._header_values(
                            account_id,
                            folder,
                            uidvalidity,
                            mail,
                            message_key,
                            now,
                        )
                    )
                content_changed_message_keys: set[str] = set()
                for values in header_values:
                    existing = connection.execute(
                        """
                        SELECT message_key, subject, from_name, from_addr,
                               reply_to, date_text, date_ts, has_attachments, message_id,
                               references_text, remote_state
                        FROM mail_headers
                        WHERE account_id = ? AND folder = ?
                          AND uidvalidity = ? AND uid = ?
                        """,
                        values[:4],
                    ).fetchone()
                    expected = values[4:15]
                    existing_values = tuple(existing) if existing is not None else ()
                    if existing is None or existing_values != expected:
                        header_changes += 1
                        if (
                            existing is not None
                            and str(existing["message_key"]) == str(values[4])
                            and existing_values[:-1] != expected[:-1]
                        ):
                            content_changed_message_keys.add(str(values[4]))
                connection.executemany(
                    """
                    INSERT INTO mail_headers (
                        account_id, folder, uidvalidity, uid, message_key, subject,
                        from_name, from_addr, reply_to, date_text, date_ts,
                        has_attachments, message_id, references_text,
                        remote_state, last_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(account_id, folder, uidvalidity, uid) DO UPDATE SET
                        message_key = excluded.message_key,
                        subject = excluded.subject,
                        from_name = excluded.from_name,
                        from_addr = excluded.from_addr,
                        reply_to = excluded.reply_to,
                        date_text = excluded.date_text,
                        date_ts = excluded.date_ts,
                        has_attachments = excluded.has_attachments,
                        message_id = excluded.message_id,
                        references_text = excluded.references_text,
                        remote_state = 'active',
                        last_seen_at = excluded.last_seen_at
                    """,
                    header_values,
                )
                seen_values = [
                    (1 if mail.seen else 0, account_id, folder, int(uidvalidity), int(mail.uid))
                    for mail in headers
                    if mail.seen is not None
                ]
                if seen_values:
                    connection.executemany(
                        """
                        UPDATE mail_headers SET seen = ?
                        WHERE account_id = ? AND folder = ? AND uidvalidity = ? AND uid = ?
                        """,
                        seen_values,
                    )
                if content_changed_message_keys:
                    placeholders = ",".join(
                        "?" for _ in content_changed_message_keys
                    )
                    parameters = (
                        account_id,
                        *sorted(content_changed_message_keys),
                    )
                    connection.execute(
                        f"""
                        DELETE FROM mail_bodies
                        WHERE account_id = ? AND message_key IN ({placeholders})
                        """,
                        parameters,
                    )

            if unseen_uids is not None:
                rows = connection.execute(
                    """
                    SELECT uid, seen FROM mail_headers
                    WHERE account_id = ? AND folder = ? AND uidvalidity = ?
                    """,
                    (account_id, folder, int(uidvalidity)),
                ).fetchall()
                seen_updates = [
                    (target, account_id, folder, int(uidvalidity), int(row["uid"]))
                    for row in rows
                    for target in [0 if int(row["uid"]) in unseen_uids else 1]
                    if int(row["seen"]) != target
                ]
                if seen_updates:
                    connection.executemany(
                        """
                        UPDATE mail_headers SET seen = ?
                        WHERE account_id = ? AND folder = ? AND uidvalidity = ? AND uid = ?
                        """,
                        seen_updates,
                    )

            if remote_uids is not None:
                rows = connection.execute(
                    """
                    SELECT uid, remote_state FROM mail_headers
                    WHERE account_id = ? AND folder = ? AND uidvalidity = ?
                    """,
                    (account_id, folder, int(uidvalidity)),
                ).fetchall()
                states = []
                for row in rows:
                    target_state = (
                        "active"
                        if int(row["uid"]) in remote_uids
                        else "remote_missing"
                    )
                    if str(row["remote_state"]) == target_state:
                        continue
                    states.append(
                        (
                            target_state,
                            now,
                            account_id,
                            folder,
                            int(uidvalidity),
                            int(row["uid"]),
                        )
                    )
                remote_state_changes = len(states)
                if states:
                    connection.executemany(
                        """
                        UPDATE mail_headers SET remote_state = ?, last_seen_at = ?
                        WHERE account_id = ? AND folder = ? AND uidvalidity = ? AND uid = ?
                        """,
                        states,
                    )
        return IndexApplyResult(
            changed,
            header_changes,
            remote_state_changes,
            history_state_changed,
        )

    def upsert_header(
        self,
        account_id: str,
        folder: str,
        uidvalidity: int,
        mail: ParsedMail,
    ) -> None:
        state = self.get_state(account_id, folder)
        scanned = max(int(mail.uid), state.last_synced_uid if state else 0)
        self.apply_sync(
            account_id,
            folder,
            uidvalidity,
            scanned,
            [mail],
        )

    def set_seen(
        self, account_id: str, folder: str, uidvalidity: int, uids: list[int], seen: bool
    ) -> None:
        with self._connection() as connection:
            connection.executemany(
                """
                UPDATE mail_headers SET seen = ?
                WHERE account_id = ? AND folder = ? AND uidvalidity = ? AND uid = ?
                """,
                [
                    (1 if seen else 0, account_id, folder, int(uidvalidity), int(uid))
                    for uid in uids
                ],
            )

    def mark_remote_missing(
        self, account_id: str, folder: str, uidvalidity: int, uid: int
    ) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                UPDATE mail_headers
                SET remote_state = 'remote_missing', last_seen_at = ?
                WHERE account_id = ? AND folder = ? AND uidvalidity = ? AND uid = ?
                """,
                (time.time(), account_id, folder, int(uidvalidity), int(uid)),
            )

    def cache_body(
        self,
        account_id: str,
        folder: str,
        uidvalidity: int,
        uid: int,
        body_text: str,
        max_total_bytes: int,
        html_text: str = "",
    ) -> CachedMailBody:
        original = str(body_text or "")
        html = str(html_text or "")
        content_hash = hashlib.sha256(original.encode("utf-8")).hexdigest()
        size_bytes = len(original.encode("utf-8")) + len(html.encode("utf-8"))
        budget = max(0, int(max_total_bytes))
        now = time.time()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            message_key = self._message_key_for_location(
                connection,
                account_id,
                folder,
                uidvalidity,
                uid,
                active_only=True,
            )
            if message_key is None:
                raise KeyError("邮件位置尚未写入本地索引。")
            if size_bytes > budget or budget == 0:
                connection.execute(
                    "DELETE FROM mail_bodies WHERE account_id = ? AND message_key = ?",
                    (account_id, message_key),
                )
                return CachedMailBody(
                    account_id,
                    folder,
                    int(uidvalidity),
                    int(uid),
                    original,
                    content_hash,
                    size_bytes,
                    False,
                    now,
                    html,
                )
            connection.execute(
                """
                INSERT INTO mail_bodies (
                    account_id, message_key, body_text, html_text, format_version,
                    content_hash, size_bytes, truncated,
                    fetched_at, last_accessed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, message_key) DO UPDATE SET
                    body_text = excluded.body_text,
                    html_text = excluded.html_text,
                    format_version = excluded.format_version,
                    content_hash = excluded.content_hash,
                    size_bytes = excluded.size_bytes,
                    truncated = excluded.truncated,
                    fetched_at = excluded.fetched_at,
                    last_accessed_at = excluded.last_accessed_at
                """,
                (
                    account_id,
                    message_key,
                    original,
                    html,
                    BODY_FORMAT_VERSION,
                    content_hash,
                    size_bytes,
                    0,
                    now,
                    now,
                ),
            )
            total = int(
                connection.execute(
                    "SELECT COALESCE(SUM(size_bytes), 0) FROM mail_bodies"
                ).fetchone()[0]
            )
            rows = connection.execute(
                "SELECT account_id, message_key, size_bytes FROM mail_bodies "
                "WHERE NOT (account_id = ? AND message_key = ?) "
                "ORDER BY last_accessed_at, fetched_at",
                (account_id, message_key),
            ).fetchall()
            for row in rows:
                if total <= budget:
                    break
                connection.execute(
                    "DELETE FROM mail_bodies WHERE account_id = ? AND message_key = ?",
                    (row["account_id"], row["message_key"]),
                )
                total -= int(row["size_bytes"])
        return CachedMailBody(
            account_id,
            folder,
            int(uidvalidity),
            int(uid),
            original,
            content_hash,
            size_bytes,
            False,
            now,
            html,
        )

    def get_cached_body(
        self, account_id: str, folder: str, uidvalidity: int, uid: int
    ) -> CachedMailBody | None:
        now = time.time()
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT bodies.* FROM mail_headers AS headers
                INNER JOIN mail_bodies AS bodies
                  ON bodies.account_id = headers.account_id
                 AND bodies.message_key = headers.message_key
                WHERE headers.account_id = ? AND headers.folder = ?
                  AND headers.uidvalidity = ? AND headers.uid = ?
                  AND headers.remote_state = 'active'
                  AND bodies.truncated = 0
                  AND bodies.format_version = ?
                """,
                (account_id, folder, int(uidvalidity), int(uid), BODY_FORMAT_VERSION),
            ).fetchone()
            if row is not None:
                connection.execute(
                    """
                    UPDATE mail_bodies SET last_accessed_at = ?
                    WHERE account_id = ? AND message_key = ?
                    """,
                    (now, account_id, str(row["message_key"])),
                )
        if row is None:
            return None
        return CachedMailBody(
            account_id=account_id,
            folder=folder,
            uidvalidity=int(uidvalidity),
            uid=int(uid),
            body_text=str(row["body_text"]),
            content_hash=str(row["content_hash"]),
            size_bytes=int(row["size_bytes"]),
            truncated=bool(row["truncated"]),
            fetched_at=float(row["fetched_at"]),
            html_text=str(row["html_text"]),
        )

    def get_header(
        self,
        account_id: str,
        folder: str,
        uid: int,
        *,
        active_only: bool = True,
    ) -> IndexedMailHeader | None:
        state = self.get_state(account_id, folder)
        if state is None:
            return None
        active_clause = " AND headers.remote_state = 'active'" if active_only else ""
        with self._connection() as connection:
            row = connection.execute(
                f"""
                SELECT headers.*,
                       CASE WHEN bodies.message_key IS NULL
                            OR bodies.format_version != {BODY_FORMAT_VERSION}
                            THEN 0 ELSE 1 END AS body_cached,
                       COALESCE(bodies.truncated, 0) AS body_truncated,
                       COALESCE(bodies.fetched_at, 0) AS body_fetched_at
                FROM mail_headers AS headers
                LEFT JOIN mail_bodies AS bodies
                  ON bodies.account_id = headers.account_id
                 AND bodies.message_key = headers.message_key
                WHERE headers.account_id = ? AND headers.folder = ?
                  AND headers.uidvalidity = ? AND headers.uid = ?{active_clause}
                """,
                (account_id, folder, state.uidvalidity, int(uid)),
            ).fetchone()
        return self._row_to_indexed_header(row) if row is not None else None

    def delete_cached_body(
        self, account_id: str, folder: str, uidvalidity: int, uid: int
    ) -> None:
        with self._connection() as connection:
            message_key = self._message_key_for_location(
                connection,
                account_id,
                folder,
                uidvalidity,
                uid,
            )
            if message_key is None:
                return
            connection.execute(
                """
                DELETE FROM mail_bodies
                WHERE account_id = ? AND message_key = ?
                """,
                (account_id, message_key),
            )

    def clear_body_cache(self) -> int:
        with self._connection() as connection:
            cursor = connection.execute("DELETE FROM mail_bodies")
            return max(0, int(cursor.rowcount))

    def purge_remote_missing_bodies(
        self,
        account_id: str,
        folder: str,
        grace_seconds: int = MESSAGE_RELOCATION_GRACE_SECONDS,
    ) -> int:
        cutoff = time.time() - max(0, int(grace_seconds))
        with self._connection() as connection:
            cursor = connection.execute(
                """
                DELETE FROM mail_bodies
                WHERE account_id = ? AND message_key IN (
                    SELECT headers.message_key FROM mail_headers AS headers
                    WHERE headers.account_id = ? AND headers.folder = ?
                      AND headers.remote_state != 'active'
                      AND headers.last_seen_at <= ?
                ) AND NOT EXISTS (
                    SELECT 1 FROM mail_headers AS active_headers
                    WHERE active_headers.account_id = mail_bodies.account_id
                      AND active_headers.message_key = mail_bodies.message_key
                      AND active_headers.remote_state = 'active'
                )
                """,
                (account_id, account_id, folder, cutoff),
            )
            return max(0, int(cursor.rowcount))

    def prune_body_cache(self, retention_days: int, max_total_bytes: int) -> int:
        now = time.time()
        removed = 0
        with self._connection() as connection:
            if int(retention_days) > 0:
                cutoff = now - int(retention_days) * 86400
                cursor = connection.execute(
                    "DELETE FROM mail_bodies WHERE last_accessed_at < ?",
                    (cutoff,),
                )
                removed += max(0, int(cursor.rowcount))
            budget = max(0, int(max_total_bytes))
            total = int(
                connection.execute(
                    "SELECT COALESCE(SUM(size_bytes), 0) FROM mail_bodies"
                ).fetchone()[0]
            )
            if budget and total > budget:
                rows = connection.execute(
                    """
                    SELECT account_id, message_key, size_bytes
                    FROM mail_bodies
                    ORDER BY last_accessed_at ASC, fetched_at ASC
                    """
                ).fetchall()
                for row in rows:
                    if total <= budget:
                        break
                    connection.execute(
                        """
                        DELETE FROM mail_bodies
                        WHERE account_id = ? AND message_key = ?
                        """,
                        (row["account_id"], row["message_key"]),
                    )
                    total -= int(row["size_bytes"])
                    removed += 1
        return removed

    @staticmethod
    def _row_to_mail(row: sqlite3.Row) -> ParsedMail:
        return ParsedMail(
            uid=int(row["uid"]),
            subject=str(row["subject"]),
            from_name=str(row["from_name"]),
            from_addr=str(row["from_addr"]),
            reply_to=str(row["reply_to"]),
            date=str(row["date_text"]),
            timestamp=float(row["date_ts"]),
            body="",
            has_attachments=bool(row["has_attachments"]),
            message_id=str(row["message_id"]),
            references=str(row["references_text"]),
            seen=bool(row["seen"]),
        )

    def query_since(
        self,
        account_id: str,
        folder: str,
        since: datetime,
        limit: int,
    ) -> list[ParsedMail]:
        state = self.get_state(account_id, folder)
        if state is None:
            return []
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM mail_headers
                WHERE account_id = ? AND folder = ? AND uidvalidity = ?
                  AND remote_state = 'active' AND date_ts >= ?
                ORDER BY date_ts DESC, uid DESC LIMIT ?
                """,
                (
                    account_id,
                    folder,
                    state.uidvalidity,
                    since.timestamp(),
                    max(1, int(limit)),
                ),
            ).fetchall()
        return [self._row_to_mail(row) for row in rows]

    def latest(
        self, account_id: str, folder: str, since: datetime | None = None
    ) -> ParsedMail | None:
        state = self.get_state(account_id, folder)
        if state is None:
            return None
        params: list[object] = [account_id, folder, state.uidvalidity]
        date_clause = ""
        if since is not None:
            date_clause = " AND date_ts >= ?"
            params.append(since.timestamp())
        with self._connection() as connection:
            row = connection.execute(
                f"""
                SELECT * FROM mail_headers
                WHERE account_id = ? AND folder = ? AND uidvalidity = ?
                  AND remote_state = 'active'{date_clause}
                ORDER BY uid DESC LIMIT 1
                """,
                params,
            ).fetchone()
        return self._row_to_mail(row) if row is not None else None

    @staticmethod
    def _row_to_indexed_header(row: sqlite3.Row) -> IndexedMailHeader:
        return IndexedMailHeader(
            account_id=str(row["account_id"]),
            folder=str(row["folder"]),
            uidvalidity=int(row["uidvalidity"]),
            uid=int(row["uid"]),
            subject=str(row["subject"]),
            from_name=str(row["from_name"]),
            from_addr=str(row["from_addr"]),
            reply_to=str(row["reply_to"]),
            date_text=str(row["date_text"]),
            date_ts=float(row["date_ts"]),
            has_attachments=bool(row["has_attachments"]),
            message_id=str(row["message_id"]),
            references=str(row["references_text"]),
            remote_state=str(row["remote_state"]),
            body_cached=bool(row["body_cached"]),
            body_truncated=bool(row["body_truncated"]),
            body_fetched_at=float(row["body_fetched_at"]),
            seen=bool(row["seen"]),
            snippet=str(row["body_snippet"]) if "body_snippet" in row.keys() else "",
        )

    def list_headers_page(
        self,
        account_id: str,
        folder: str,
        *,
        limit: int = 50,
        keyword: str = "",
        since_ts: float | None = None,
        before_date_ts: float | None = None,
        before_uid: int | None = None,
        unread_only: bool = False,
    ) -> tuple[list[IndexedMailHeader], bool]:
        state = self.get_state(account_id, folder)
        if state is None:
            return [], False
        page_limit = max(1, min(int(limit), 100))
        clauses = [
            "headers.account_id = ?",
            "headers.folder = ?",
            "headers.uidvalidity = ?",
            "headers.remote_state = 'active'",
        ]
        params: list[object] = [account_id, folder, state.uidvalidity]
        normalized_keyword = str(keyword or "").strip()[:200]
        snippet_select = "'' AS body_snippet"
        snippet_params: list[object] = []
        if normalized_keyword:
            escaped = (
                normalized_keyword.replace("\\", "\\\\")
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            pattern = f"%{escaped}%"
            # 同时搜索已缓存的正文（全文检索），命中正文时返回关键字附近的片段
            clauses.append(
                "(headers.subject LIKE ? ESCAPE '\\' "
                "OR headers.from_name LIKE ? ESCAPE '\\' "
                "OR headers.from_addr LIKE ? ESCAPE '\\' "
                f"OR (bodies.format_version = {BODY_FORMAT_VERSION} "
                "AND bodies.body_text LIKE ? ESCAPE '\\'))"
            )
            params.extend([pattern, pattern, pattern, pattern])
            snippet_select = (
                "CASE WHEN bodies.body_text IS NULL "
                f"OR bodies.format_version != {BODY_FORMAT_VERSION} "
                "OR instr(lower(bodies.body_text), lower(?)) = 0 THEN '' "
                "ELSE substr(bodies.body_text, "
                "max(1, instr(lower(bodies.body_text), lower(?)) - 40), 160) "
                "END AS body_snippet"
            )
            snippet_params = [normalized_keyword, normalized_keyword]
        if unread_only:
            clauses.append("headers.seen = 0")
        if since_ts is not None:
            clauses.append("headers.date_ts >= ?")
            params.append(float(since_ts))
        if before_date_ts is not None and before_uid is not None:
            clauses.append(
                "(headers.date_ts < ? OR "
                "(headers.date_ts = ? AND headers.uid < ?))"
            )
            params.extend(
                [float(before_date_ts), float(before_date_ts), int(before_uid)]
            )
        params.append(page_limit + 1)
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT headers.*,
                       CASE WHEN bodies.message_key IS NULL
                            OR bodies.format_version != {BODY_FORMAT_VERSION}
                            THEN 0 ELSE 1 END AS body_cached,
                       COALESCE(bodies.truncated, 0) AS body_truncated,
                       COALESCE(bodies.fetched_at, 0) AS body_fetched_at,
                       {snippet_select}
                FROM mail_headers AS headers
                LEFT JOIN mail_bodies AS bodies
                  ON bodies.account_id = headers.account_id
                 AND bodies.message_key = headers.message_key
                WHERE {' AND '.join(clauses)}
                ORDER BY headers.date_ts DESC, headers.uid DESC
                LIMIT ?
                """,
                [*snippet_params, *params],
            ).fetchall()
        has_more = len(rows) > page_limit
        return [
            self._row_to_indexed_header(row) for row in rows[:page_limit]
        ], has_more

    def stats(self, account_id: str, folder: str) -> dict[str, int | float | bool]:
        state = self.get_state(account_id, folder)
        if state is None:
            return {
                "active": 0,
                "remote_missing": 0,
                "cached_bodies": 0,
                "cached_body_bytes": 0,
                "history_complete": False,
                "history_before_uid": 0,
                "last_sync_at": 0.0,
                "unread": 0,
            }
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT remote_state, COUNT(*) AS count,
                       SUM(CASE WHEN seen = 0 THEN 1 ELSE 0 END) AS unread
                FROM mail_headers
                WHERE account_id = ? AND folder = ? AND uidvalidity = ?
                GROUP BY remote_state
                """,
                (account_id, folder, state.uidvalidity),
            ).fetchall()
            body_stats = connection.execute(
                """
                SELECT COUNT(*) AS count, COALESCE(SUM(bodies.size_bytes), 0) AS bytes
                FROM mail_headers AS headers
                INNER JOIN mail_bodies AS bodies
                  ON bodies.account_id = headers.account_id
                 AND bodies.message_key = headers.message_key
                WHERE headers.account_id = ? AND headers.folder = ?
                  AND headers.uidvalidity = ? AND headers.remote_state = 'active'
                """,
                (account_id, folder, state.uidvalidity),
            ).fetchone()
        counts = {str(row["remote_state"]): int(row["count"]) for row in rows}
        unread = sum(int(row["unread"] or 0) for row in rows if row["remote_state"] == "active")
        return {
            "active": counts.get("active", 0),
            "remote_missing": counts.get("remote_missing", 0),
            "cached_bodies": int(body_stats["count"]),
            "cached_body_bytes": int(body_stats["bytes"]),
            "history_complete": state.history_complete,
            "history_before_uid": state.history_before_uid,
            "last_sync_at": state.last_sync_at,
            "unread": unread,
        }
