from __future__ import annotations

import json
import sqlite3
import time
import uuid

from .models import MailDraft


class DraftStoreMixin:
    """草稿与一次性发送确认码的 SQLite 持久化操作。"""

    @staticmethod
    def _normalize_addresses(values) -> tuple[str, ...]:
        if values is None:
            return ()
        if isinstance(values, str):
            values = [values]
        return tuple(str(value).strip() for value in values if str(value).strip())

    @staticmethod
    def _decode_addresses(value: str) -> tuple[str, ...]:
        try:
            decoded = json.loads(value or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            return ()
        if not isinstance(decoded, list):
            return ()
        return tuple(str(item) for item in decoded if str(item).strip())

    @classmethod
    def _row_to_draft(cls, row: sqlite3.Row) -> MailDraft:
        return MailDraft(
            draft_id=str(row["draft_id"]),
            account_id=str(row["account_id"]),
            to_addrs=cls._decode_addresses(str(row["to_json"])),
            cc_addrs=cls._decode_addresses(str(row["cc_json"])),
            bcc_addrs=cls._decode_addresses(str(row["bcc_json"])),
            subject=str(row["subject"]),
            body_text=str(row["body_text"]),
            body_html=str(row["body_html"]),
            reply_folder=str(row["reply_folder"]),
            reply_uid=(int(row["reply_uid"]) if row["reply_uid"] is not None else None),
            reply_message_id=str(row["reply_message_id"]),
            source=str(row["source"]),
            owner_umo=str(row["owner_umo"]),
            owner_sender_id=str(row["owner_sender_id"]),
            status=str(row["status"]),
            revision=int(row["revision"]),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            sent_at=(float(row["sent_at"]) if row["sent_at"] is not None else None),
            last_error=str(row["last_error"]),
            attachment_ids=cls._decode_addresses(str(row["attachment_ids_json"])),
        )

    def _validate_draft_attachments(
        self,
        connection: sqlite3.Connection,
        attachment_ids,
        account_id: str,
        owner_umo: str,
        owner_sender_id: str,
    ) -> tuple[str, ...]:
        if isinstance(attachment_ids, str):
            raise ValueError("附件必须是附件标识列表。")
        normalized = tuple(dict.fromkeys(str(value) for value in (attachment_ids or ())))
        for attachment_id in normalized:
            row = connection.execute(
                "SELECT * FROM mail_attachments WHERE attachment_id = ? AND account_id = ?",
                (attachment_id, str(account_id)),
            ).fetchone()
            if row is None:
                raise ValueError("附件不存在、已过期或不属于当前邮箱。")
            if owner_umo and row["owner_umo"] and (
                str(row["owner_umo"]) != str(owner_umo)
                or str(row["owner_sender_id"]) != str(owner_sender_id)
            ):
                raise PermissionError("不能使用其他会话的附件。")
            if len(attachment_id) != 32 or any(
                c not in "0123456789abcdef" for c in attachment_id
            ):
                raise ValueError("附件标识无效。")
            path = self.path.parent / "attachments" / attachment_id
            if (
                path.is_symlink()
                or not path.is_file()
                or path.stat().st_size != int(row["size_bytes"])
            ):
                raise ValueError("附件文件缺失或已损坏，请重新添加。")
        return normalized

    def create_draft(
        self,
        account_id: str,
        *,
        to_addrs=(),
        cc_addrs=(),
        bcc_addrs=(),
        subject: str = "",
        body_text: str = "",
        body_html: str = "",
        reply_folder: str = "",
        reply_uid: int | None = None,
        reply_message_id: str = "",
        source: str = "user",
        owner_umo: str = "",
        owner_sender_id: str = "",
        status: str = "editing",
        attachment_ids=(),
    ) -> MailDraft:
        allowed_statuses = {
            "editing",
            "pending_review",
            "approved",
            "sending",
            "sent",
            "failed",
            "cancelled",
        }
        if status not in allowed_statuses:
            raise ValueError("无效的草稿状态。")
        if source not in {"user", "bot"}:
            raise ValueError("草稿来源只能是 user 或 bot。")
        draft_id = uuid.uuid4().hex
        now = time.time()
        normalized_to = self._normalize_addresses(to_addrs)
        normalized_cc = self._normalize_addresses(cc_addrs)
        normalized_bcc = self._normalize_addresses(bcc_addrs)
        with self._storage_lock(), self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            normalized_attachments = self._validate_draft_attachments(
                connection, attachment_ids, account_id, owner_umo, owner_sender_id
            )
            connection.execute(
                """
                INSERT INTO mail_drafts (
                    draft_id, account_id, to_json, cc_json, bcc_json,
                    subject, body_text, body_html, reply_folder, reply_uid,
                    reply_message_id, source, owner_umo, owner_sender_id,
                    status, revision, created_at, updated_at, sent_at, last_error,
                    attachment_ids_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, NULL, '', ?)
                """,
                (
                    draft_id,
                    str(account_id),
                    json.dumps(normalized_to, ensure_ascii=False),
                    json.dumps(normalized_cc, ensure_ascii=False),
                    json.dumps(normalized_bcc, ensure_ascii=False),
                    str(subject or ""),
                    str(body_text or ""),
                    str(body_html or ""),
                    str(reply_folder or ""),
                    int(reply_uid) if reply_uid is not None else None,
                    str(reply_message_id or ""),
                    source,
                    str(owner_umo or ""),
                    str(owner_sender_id or ""),
                    status,
                    now,
                    now,
                    json.dumps(normalized_attachments),
                ),
            )
        draft = self.get_draft(draft_id)
        if draft is None:
            raise RuntimeError("草稿创建后无法读取。")
        return draft

    def get_draft(self, draft_id: str) -> MailDraft | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM mail_drafts WHERE draft_id = ?",
                (str(draft_id),),
            ).fetchone()
        return self._row_to_draft(row) if row is not None else None

    def list_drafts(
        self,
        account_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[MailDraft]:
        clauses = []
        params: list[object] = []
        if account_id:
            clauses.append("account_id = ?")
            params.append(str(account_id))
        if status:
            clauses.append("status = ?")
            params.append(str(status))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(int(limit), 1000)))
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM mail_drafts {where} ORDER BY updated_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_draft(row) for row in rows]

    def has_cancellable_owned_bot_draft(
        self, owner_umo: str, owner_sender_id: str
    ) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM mail_drafts
                WHERE source = 'bot'
                  AND owner_umo = ?
                  AND owner_sender_id = ?
                  AND status NOT IN ('sending', 'sent', 'cancelled')
                LIMIT 1
                """,
                (str(owner_umo), str(owner_sender_id)),
            ).fetchone()
        return row is not None

    def update_draft(
        self,
        draft_id: str,
        expected_revision: int,
        **changes,
    ) -> MailDraft:
        allowed = {
            "to_addrs",
            "cc_addrs",
            "bcc_addrs",
            "subject",
            "body_text",
            "body_html",
            "reply_folder",
            "reply_uid",
            "reply_message_id",
            "owner_umo",
            "owner_sender_id",
            "status",
            "last_error",
            "attachment_ids",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"不支持的草稿字段：{', '.join(sorted(unknown))}")
        if changes.get("status") not in {
            None,
            "editing",
            "pending_review",
            "approved",
            "sending",
            "sent",
            "failed",
            "cancelled",
        }:
            raise ValueError("无效的草稿状态。")
        column_map = {
            "to_addrs": "to_json",
            "cc_addrs": "cc_json",
            "bcc_addrs": "bcc_json",
            "attachment_ids": "attachment_ids_json",
        }
        if "attachment_ids" in changes:
            if isinstance(changes["attachment_ids"], str):
                raise ValueError("附件必须是附件标识列表。")
            changes["attachment_ids"] = tuple(
                dict.fromkeys(str(value) for value in (changes["attachment_ids"] or ()))
            )
        assignments = []
        params: list[object] = []
        for key, value in changes.items():
            column = column_map.get(key, key)
            if key in column_map:
                value = json.dumps(self._normalize_addresses(value), ensure_ascii=False)
            elif key == "reply_uid":
                value = int(value) if value is not None else None
            else:
                value = str(value or "")
            assignments.append(f"{column} = ?")
            params.append(value)
        now = time.time()
        assignments.extend(["revision = revision + 1", "updated_at = ?"])
        params.append(now)
        if changes.get("status") == "sent":
            assignments.append("sent_at = ?")
            params.append(now)
        params.extend([str(draft_id), int(expected_revision)])
        with self._storage_lock(), self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM mail_drafts WHERE draft_id = ?", (str(draft_id),)
            ).fetchone()
            if existing is None:
                raise KeyError("草稿不存在。")
            if int(existing["revision"]) != int(expected_revision):
                raise RuntimeError("草稿已被其他操作修改，请刷新后重试。")
            if "attachment_ids" in changes:
                normalized = self._validate_draft_attachments(
                    connection,
                    changes["attachment_ids"],
                    existing["account_id"],
                    changes.get("owner_umo", existing["owner_umo"]),
                    changes.get("owner_sender_id", existing["owner_sender_id"]),
                )
                if normalized != self._decode_addresses(existing["attachment_ids_json"]):
                    if existing["status"] in {"sending", "sent", "cancelled"}:
                        raise PermissionError("当前草稿状态不允许修改附件。")
                    assignments.append("status = 'editing'")
            cursor = connection.execute(
                f"""
                UPDATE mail_drafts SET {', '.join(assignments)}
                WHERE draft_id = ? AND revision = ?
                """,
                params,
            )
            if cursor.rowcount != 1:
                exists = connection.execute(
                    "SELECT 1 FROM mail_drafts WHERE draft_id = ?",
                    (str(draft_id),),
                ).fetchone()
                if exists is None:
                    raise KeyError("草稿不存在。")
                raise RuntimeError("草稿已被其他操作修改，请刷新后重试。")
        updated = self.get_draft(draft_id)
        if updated is None:
            raise KeyError("草稿不存在。")
        return updated

    def create_draft_confirmation(
        self,
        draft_id: str,
        draft_revision: int,
        token_hash: str,
        owner_umo: str,
        owner_sender_id: str,
        expires_at: float,
    ) -> None:
        now = time.time()
        with self._connection() as connection:
            draft = connection.execute(
                "SELECT revision, status, owner_umo, owner_sender_id "
                "FROM mail_drafts WHERE draft_id = ?",
                (str(draft_id),),
            ).fetchone()
            if draft is None:
                raise KeyError("草稿不存在。")
            if int(draft["revision"]) != int(draft_revision):
                raise RuntimeError("草稿已被其他操作修改，请刷新后重试。")
            if str(draft["status"]) != "pending_review":
                raise PermissionError("只有待确认的 Bot 草稿可以生成确认码。")
            if (
                str(draft["owner_umo"]) != str(owner_umo)
                or str(draft["owner_sender_id"]) != str(owner_sender_id)
            ):
                raise PermissionError("不能为其他用户的草稿生成确认码。")
            connection.execute(
                "DELETE FROM mail_send_confirmations "
                "WHERE draft_id = ? AND consumed_at IS NULL",
                (str(draft_id),),
            )
            connection.execute(
                """
                INSERT INTO mail_send_confirmations (
                    confirmation_id, token_hash, draft_id, draft_revision,
                    owner_umo, owner_sender_id, expires_at, consumed_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (
                    uuid.uuid4().hex,
                    str(token_hash),
                    str(draft_id),
                    int(draft_revision),
                    str(owner_umo),
                    str(owner_sender_id),
                    float(expires_at),
                    now,
                ),
            )

    def claim_confirmed_draft_send(
        self,
        draft_id: str,
        token_hash: str,
        owner_umo: str,
        owner_sender_id: str,
        now: float | None = None,
    ) -> MailDraft:
        claimed_at = float(now if now is not None else time.time())
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT drafts.*, confirmations.confirmation_id,
                       confirmations.draft_revision AS confirmation_revision,
                       confirmations.expires_at, confirmations.consumed_at
                FROM mail_drafts AS drafts
                JOIN mail_send_confirmations AS confirmations
                  ON confirmations.draft_id = drafts.draft_id
                WHERE drafts.draft_id = ? AND confirmations.token_hash = ?
                """,
                (str(draft_id), str(token_hash)),
            ).fetchone()
            if row is None:
                raise PermissionError("确认码无效。")
            if (
                str(row["owner_umo"]) != str(owner_umo)
                or str(row["owner_sender_id"]) != str(owner_sender_id)
            ):
                raise PermissionError("确认码不属于当前私聊用户。")
            if row["consumed_at"] is not None:
                raise PermissionError("确认码已经使用。")
            if float(row["expires_at"]) < claimed_at:
                raise PermissionError("确认码已经过期，请重新创建草稿。")
            if int(row["confirmation_revision"]) != int(row["revision"]):
                raise RuntimeError("草稿已被修改，旧确认码已经失效。")
            if str(row["status"]) != "pending_review":
                raise PermissionError("草稿当前状态不允许确认发送。")
            cursor = connection.execute(
                """
                UPDATE mail_drafts
                SET status = 'sending', revision = revision + 1, updated_at = ?
                WHERE draft_id = ? AND revision = ? AND status = 'pending_review'
                """,
                (claimed_at, str(draft_id), int(row["revision"])),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("草稿正被其他操作处理，请勿重复发送。")
            connection.execute(
                "UPDATE mail_send_confirmations SET consumed_at = ? "
                "WHERE draft_id = ? AND consumed_at IS NULL",
                (claimed_at, str(draft_id)),
            )
        claimed = self.get_draft(draft_id)
        if claimed is None:
            raise KeyError("草稿不存在。")
        return claimed

    def claim_approved_draft_send(
        self, draft_id: str, expected_revision: int
    ) -> MailDraft:
        now = time.time()
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE mail_drafts
                SET status = 'sending', revision = revision + 1, updated_at = ?
                WHERE draft_id = ? AND revision = ? AND status = 'approved'
                """,
                (now, str(draft_id), int(expected_revision)),
            )
            if cursor.rowcount != 1:
                row = connection.execute(
                    "SELECT status, revision FROM mail_drafts WHERE draft_id = ?",
                    (str(draft_id),),
                ).fetchone()
                if row is None:
                    raise KeyError("草稿不存在。")
                if int(row["revision"]) != int(expected_revision):
                    raise RuntimeError("草稿已被其他操作修改，请刷新后重试。")
                raise PermissionError("草稿必须先审核通过且未被其他操作发送。")
        claimed = self.get_draft(draft_id)
        if claimed is None:
            raise KeyError("草稿不存在。")
        return claimed

    def finish_draft_send(
        self,
        draft_id: str,
        expected_revision: int,
        *,
        success: bool,
        error: str = "",
    ) -> MailDraft:
        now = time.time()
        status = "sent" if success else "failed"
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE mail_drafts
                SET status = ?, revision = revision + 1, updated_at = ?,
                    sent_at = CASE WHEN ? = 'sent' THEN ? ELSE sent_at END,
                    last_error = ?
                WHERE draft_id = ? AND revision = ? AND status = 'sending'
                """,
                (
                    status,
                    now,
                    status,
                    now,
                    "" if success else str(error or "")[:300],
                    str(draft_id),
                    int(expected_revision),
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("草稿发送状态已改变，无法更新发送结果。")
        finished = self.get_draft(draft_id)
        if finished is None:
            raise KeyError("草稿不存在。")
        return finished

    def recover_interrupted_draft_sends(self) -> int:
        now = time.time()
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE mail_drafts
                SET status = 'failed', revision = revision + 1, updated_at = ?,
                    last_error = ?
                WHERE status = 'sending'
                """,
                (
                    now,
                    "插件在发送状态落库前中断，投递结果不确定；"
                    "系统不会自动重试，请检查已发送文件夹。",
                ),
            )
            return max(0, int(cursor.rowcount))

    def cancel_owned_draft(
        self,
        draft_id: str,
        owner_umo: str,
        owner_sender_id: str,
    ) -> MailDraft:
        now = time.time()
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM mail_drafts WHERE draft_id = ?",
                (str(draft_id),),
            ).fetchone()
            if row is None:
                raise KeyError("草稿不存在。")
            if (
                str(row["owner_umo"]) != str(owner_umo)
                or str(row["owner_sender_id"]) != str(owner_sender_id)
            ):
                raise PermissionError("不能取消其他用户的草稿。")
            if str(row["status"]) in {"sending", "sent", "cancelled"}:
                raise PermissionError("草稿当前状态不能取消。")
            connection.execute(
                """
                UPDATE mail_drafts
                SET status = 'cancelled', revision = revision + 1, updated_at = ?
                WHERE draft_id = ? AND revision = ?
                """,
                (now, str(draft_id), int(row["revision"])),
            )
            connection.execute(
                "DELETE FROM mail_send_confirmations WHERE draft_id = ?",
                (str(draft_id),),
            )
        cancelled = self.get_draft(draft_id)
        if cancelled is None:
            raise KeyError("草稿不存在。")
        return cancelled

    def delete_draft(
        self, draft_id: str, expected_revision: int | None = None
    ) -> bool:
        params: list[object] = [str(draft_id)]
        revision_clause = ""
        if expected_revision is not None:
            revision_clause = " AND revision = ?"
            params.append(int(expected_revision))
        with self._connection() as connection:
            cursor = connection.execute(
                f"DELETE FROM mail_drafts WHERE draft_id = ?{revision_clause}",
                params,
            )
            return cursor.rowcount == 1
