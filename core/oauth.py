"""Gmail / Outlook 的 OAuth2 登录（IMAP / SMTP 使用 XOAUTH2）。

授权流程：WebUI 生成带 PKCE 的授权链接 → 用户在浏览器授权 → 浏览器跳转到
http://localhost/?code=...（页面打不开属于正常现象）→ 用户把地址栏网址粘回 WebUI
→ 插件换取刷新令牌并保存到插件数据目录。令牌永不下发到浏览器。
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import secrets
import ssl
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from .proxy import create_connection, proxy_config_from_account

REDIRECT_URI = "http://localhost"
AUTH_TYPES = {"password", "oauth2_google", "oauth2_microsoft"}
_PENDING_TTL_SECONDS = 15 * 60
_REFRESH_MARGIN_SECONDS = 120

PROVIDERS: dict[str, dict[str, Any]] = {
    "oauth2_google": {
        "label": "Google",
        "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "scope": "https://mail.google.com/",
        "extra": {"access_type": "offline", "prompt": "consent"},
    },
    "oauth2_microsoft": {
        "label": "Microsoft",
        "auth_url": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "token_url": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "scope": (
            "https://outlook.office.com/IMAP.AccessAsUser.All "
            "https://outlook.office.com/SMTP.Send offline_access"
        ),
        "extra": {"prompt": "select_account"},
    },
}


class OAuthError(RuntimeError):
    pass


def auth_type(account: dict[str, Any]) -> str:
    value = str(account.get("auth_type") or "password").strip().lower()
    return value if value in AUTH_TYPES else "password"


def is_oauth(account: dict[str, Any]) -> bool:
    return auth_type(account) != "password"


def _account_id(account: dict[str, Any]) -> str:
    return str(account.get("account_id") or "").strip()


def _client(account: dict[str, Any]) -> tuple[dict[str, Any], str, str]:
    kind = auth_type(account)
    provider = PROVIDERS.get(kind)
    if provider is None:
        raise OAuthError("该账户没有启用 OAuth2 登录。")
    client_id = str(account.get("oauth_client_id") or "").strip()
    if not client_id:
        raise OAuthError("请先在账户配置中填写 OAuth 客户端 ID。")
    return provider, client_id, str(account.get("oauth_client_secret") or "").strip()


def _post_form(account: dict[str, Any], url: str, fields: dict[str, str], timeout: int) -> dict[str, Any]:
    """经账户代理（如有）向令牌端点 POST 表单。"""
    parsed = urllib.parse.urlsplit(url)
    host, port = parsed.hostname or "", parsed.port or 443
    proxy = proxy_config_from_account(account)
    context = ssl.create_default_context()

    class _Connection(http.client.HTTPSConnection):
        def connect(self) -> None:
            raw = create_connection((host, port), proxy=proxy, timeout=timeout)
            self.sock = context.wrap_socket(raw, server_hostname=host)

    body = urllib.parse.urlencode(fields)
    connection = _Connection(host, port, timeout=timeout, context=context)
    try:
        connection.request(
            "POST",
            parsed.path + (f"?{parsed.query}" if parsed.query else ""),
            body=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
        )
        response = connection.getresponse()
        raw = response.read(1024 * 1024)
    finally:
        connection.close()
    try:
        data = json.loads(raw.decode("utf-8", errors="replace") or "{}")
    except json.JSONDecodeError as exc:
        raise OAuthError(f"令牌端点返回了无法解析的内容（HTTP {response.status}）。") from exc
    if response.status >= 400 or "error" in data:
        detail = data.get("error_description") or data.get("error") or f"HTTP {response.status}"
        raise OAuthError(f"OAuth 令牌请求失败：{str(detail)[:200]}")
    return data


class OAuthTokenStore:
    """把 OAuth 令牌保存在插件数据目录的 JSON 文件中（权限 600）。"""

    def __init__(self) -> None:
        self.path: Path | None = None
        self._lock = threading.RLock()
        self._pending: dict[str, dict[str, Any]] = {}

    def configure(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / "oauth_tokens.json"

    def _load(self) -> dict[str, Any]:
        if self.path is None or not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict[str, Any]) -> None:
        if self.path is None:
            raise OAuthError("插件数据目录尚未初始化，无法保存 OAuth 令牌。")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(temp, 0o600)
        except OSError:
            pass
        temp.replace(self.path)

    def status(self, account: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            entry = self._load().get(_account_id(account)) or {}
        authorized = bool(entry.get("refresh_token")) and entry.get("auth_type") == auth_type(account)
        return {
            "authorized": authorized,
            "authorized_at": float(entry.get("authorized_at") or 0) if authorized else 0,
        }

    def revoke(self, account: dict[str, Any]) -> None:
        with self._lock:
            data = self._load()
            if data.pop(_account_id(account), None) is not None:
                self._save(data)

    def start(self, account: dict[str, Any]) -> dict[str, str]:
        provider, client_id, _ = _client(account)
        verifier = secrets.token_urlsafe(64)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        state = secrets.token_urlsafe(24)
        params = {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": REDIRECT_URI,
            "scope": provider["scope"],
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            **provider["extra"],
        }
        login_hint = str(account.get("email") or "").strip()
        if login_hint:
            params["login_hint"] = login_hint
        now = time.time()
        with self._lock:
            self._pending = {
                key: value
                for key, value in self._pending.items()
                if now - value["created_at"] < _PENDING_TTL_SECONDS
            }
            self._pending[state] = {
                "account_id": _account_id(account),
                "auth_type": auth_type(account),
                "verifier": verifier,
                "created_at": now,
            }
        return {
            "auth_url": f"{provider['auth_url']}?{urllib.parse.urlencode(params)}",
            "redirect_uri": REDIRECT_URI,
            "state": state,
        }

    def complete(self, account: dict[str, Any], redirected_url: str, timeout: int = 20) -> None:
        text = str(redirected_url or "").strip()
        if not text:
            raise OAuthError("请粘贴授权后浏览器地址栏中的完整网址。")
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(text).query)
        if "error" in query:
            raise OAuthError(f"授权被拒绝：{query.get('error_description', query['error'])[0][:200]}")
        code = (query.get("code") or [""])[0]
        state = (query.get("state") or [""])[0]
        if not code or not state:
            raise OAuthError("网址中没有找到授权码，请确认粘贴的是授权完成后跳转的地址。")
        with self._lock:
            pending = self._pending.pop(state, None)
        if (
            pending is None
            or time.time() - pending["created_at"] > _PENDING_TTL_SECONDS
            or pending["account_id"] != _account_id(account)
            or pending["auth_type"] != auth_type(account)
        ):
            raise OAuthError("授权请求已过期或不属于该账户，请重新点击“OAuth 授权”。")
        provider, client_id, client_secret = _client(account)
        fields = {
            "client_id": client_id,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
            "code_verifier": pending["verifier"],
        }
        if client_secret:
            fields["client_secret"] = client_secret
        data = _post_form(account, provider["token_url"], fields, timeout)
        refresh_token = str(data.get("refresh_token") or "")
        if not refresh_token:
            raise OAuthError("服务商没有返回刷新令牌，请确认申请了离线访问权限后重试。")
        now = time.time()
        with self._lock:
            tokens = self._load()
            tokens[_account_id(account)] = {
                "auth_type": auth_type(account),
                "refresh_token": refresh_token,
                "access_token": str(data.get("access_token") or ""),
                "expires_at": now + float(data.get("expires_in") or 0),
                "authorized_at": now,
            }
            self._save(tokens)

    def access_token(self, account: dict[str, Any], timeout: int = 20) -> str:
        aid = _account_id(account)
        with self._lock:
            entry = self._load().get(aid) or {}
            if not entry.get("refresh_token") or entry.get("auth_type") != auth_type(account):
                raise OAuthError("该账户尚未完成 OAuth 授权，请在邮件中心“账户概览”中点击“OAuth 授权”。")
            if entry.get("access_token") and float(entry.get("expires_at") or 0) - time.time() > _REFRESH_MARGIN_SECONDS:
                return str(entry["access_token"])
            provider, client_id, client_secret = _client(account)
            fields = {
                "client_id": client_id,
                "grant_type": "refresh_token",
                "refresh_token": str(entry["refresh_token"]),
            }
            if client_secret:
                fields["client_secret"] = client_secret
            data = _post_form(account, provider["token_url"], fields, timeout)
            token = str(data.get("access_token") or "")
            if not token:
                raise OAuthError("服务商没有返回访问令牌。")
            tokens = self._load()
            current = tokens.get(aid) or entry
            current.update(
                access_token=token,
                expires_at=time.time() + float(data.get("expires_in") or 3600),
            )
            # Microsoft 会轮换刷新令牌
            if data.get("refresh_token"):
                current["refresh_token"] = str(data["refresh_token"])
            tokens[aid] = current
            self._save(tokens)
            return token


TOKEN_STORE = OAuthTokenStore()


def xoauth2_string(account: dict[str, Any], username: str, timeout: int = 20) -> str:
    token = TOKEN_STORE.access_token(account, timeout)
    return f"user={username}\x01auth=Bearer {token}\x01\x01"
