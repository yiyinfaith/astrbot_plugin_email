from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any


class DatabaseVersionError(RuntimeError):
    pass


class MailDatabaseVersion:
    """插件独立 SQLite 数据库的 Schema 版本门控。"""

    CURRENT_VERSION = "1"
    VERSION_HISTORY = {
        "1": "多邮箱索引、跨文件夹正文缓存、安全草稿、一次性发送确认与受控附件存储",
    }

    @classmethod
    def normalize_version(cls, value: Any) -> str:
        text = str(value or "").strip().lower()
        if text.startswith("v"):
            text = text[1:]
        parts = text.split(".")
        if not parts or any(not part.isdigit() for part in parts):
            raise DatabaseVersionError(f"无效数据库版本号：{value}")
        normalized = [str(int(part)) for part in parts]
        while len(normalized) > 1 and normalized[-1] == "0":
            normalized.pop()
        return ".".join(normalized)

    @classmethod
    def storage_version(cls, value: Any) -> str:
        return f"v{cls.normalize_version(value)}"

    @staticmethod
    def _application_tables(connection: sqlite3.Connection) -> set[str]:
        rows = connection.execute(
            """
            SELECT name FROM sqlite_master
            WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
            """
        ).fetchall()
        return {str(row[0]) for row in rows}

    @classmethod
    def current_database_version(
        cls, connection: sqlite3.Connection
    ) -> str | None:
        if "db_version" not in cls._application_tables(connection):
            return None
        row = connection.execute(
            "SELECT version FROM db_version ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        return cls.normalize_version(row[0])

    @classmethod
    def verify_or_prepare(cls, connection: sqlite3.Connection) -> bool:
        """新库返回 True；拒绝未受版本管理或不兼容版本的数据库。"""
        tables = cls._application_tables(connection)
        if not tables:
            return True
        if "db_version" not in tables:
            raise DatabaseVersionError(
                "检测到未受版本管理的邮件索引数据库，请先备份或迁移后再启动。"
            )
        version = cls.current_database_version(connection)
        if version is None:
            raise DatabaseVersionError("邮件索引数据库缺少有效的版本记录。")
        if version != cls.CURRENT_VERSION:
            raise DatabaseVersionError(
                f"邮件索引数据库版本为 v{version}，"
                f"当前插件需要 v{cls.CURRENT_VERSION}。"
            )
        return False

    @staticmethod
    def create_attachment_table(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS mail_attachments (
                attachment_id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                content_type TEXT NOT NULL,
                size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
                sha256 TEXT NOT NULL,
                source_key TEXT NOT NULL DEFAULT '',
                owner_umo TEXT NOT NULL DEFAULT '',
                owner_sender_id TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                last_accessed_at REAL NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_mail_attachments_access "
            "ON mail_attachments (last_accessed_at, created_at)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_mail_attachments_source "
            "ON mail_attachments (account_id, source_key)"
        )

    @classmethod
    def create_version_table(cls, connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS db_version (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                version TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                migrated_at TEXT NOT NULL,
                migration_duration_seconds REAL NOT NULL DEFAULT 0
            )
            """
        )

    @classmethod
    def record_current_version(cls, connection: sqlite3.Connection) -> None:
        cls.create_version_table(connection)
        connection.execute(
            """
            INSERT INTO db_version (
                version, description, migrated_at, migration_duration_seconds
            ) VALUES (?, ?, ?, 0)
            """,
            (
                cls.storage_version(cls.CURRENT_VERSION),
                cls.VERSION_HISTORY[cls.CURRENT_VERSION],
                datetime.now(timezone.utc).isoformat(),
            ),
        )
