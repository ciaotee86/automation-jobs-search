"""Headless VPS Gmail REST API OAuth2 client with Fernet-encrypted refresh token."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any, Protocol, runtime_checkable

import httpx

from backend.core.config import Settings, get_settings
from backend.core.errors import PolicyViolationError, ServiceUnavailableError
from backend.core.logging import get_logger
from backend.core.security import decrypt_secret, encrypt_secret

logger = get_logger(__name__)

_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105
_GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
_PLACEHOLDER_PREFIX = "replace_with_"


@dataclass(slots=True)
class GmailSendRequest:
    """Validated outbound email payload for Gmail API transmission."""

    to_email: str
    subject: str
    body_text: str
    sender_email: str
    thread_id: str | None = None
    in_reply_to: str | None = None
    idempotency_key: str | None = None


@dataclass(slots=True)
class GmailSendResult:
    """Provider message and thread identifiers returned after Gmail send."""

    provider_message_id: str
    provider_thread_id: str
    sent_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(slots=True)
class GmailThreadMessage:
    """Normalized message inside a Gmail thread for reply synchronization."""

    message_id: str
    thread_id: str
    sender_email: str
    subject: str = ""
    snippet: str = ""
    body_text: str = ""
    received_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@runtime_checkable
class GmailClient(Protocol):
    """Protocol implemented by GoogleGmailClient and MockGmailClient."""

    async def send_message(self, req: GmailSendRequest) -> GmailSendResult:
        """Send an email via Gmail and return provider IDs."""
        ...

    async def list_thread_messages(self, thread_id: str) -> list[GmailThreadMessage]:
        """List messages belonging to a Gmail thread."""
        ...

    async def health_check(self) -> bool:
        """Verify Gmail OAuth2 authorization is healthy without sending email."""
        ...


def encrypt_gmail_refresh_token(
    plaintext_refresh_token: str,
    *,
    encryption_key: str | None = None,
) -> str:
    """Encrypt a Gmail OAuth2 refresh token using Fernet."""
    return encrypt_secret(plaintext_refresh_token, encryption_key=encryption_key)


def decrypt_gmail_refresh_token(
    stored_token: str,
    *,
    encryption_key: str | None = None,
    allow_plaintext_local: bool = False,
) -> str:
    """Decrypt a Fernet-encrypted Gmail refresh token; fails closed on invalid/unencrypted secrets."""
    cleaned = (stored_token or "").strip()
    if not cleaned or cleaned.startswith(_PLACEHOLDER_PREFIX):
        raise PolicyViolationError(
            "GMAIL_REFRESH_TOKEN is missing or contains a template placeholder.",
            code="GMAIL_AUTH_UNCONFIGURED",
        )
    if allow_plaintext_local and cleaned.startswith("1//"):
        return cleaned
    return decrypt_secret(cleaned, encryption_key=encryption_key)


def _decode_b64url(data: str) -> str:
    if not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")


def _extract_body_from_payload(payload: dict[str, Any]) -> str:
    body = payload.get("body")
    if isinstance(body, dict) and isinstance(body.get("data"), str):
        mime = str(payload.get("mimeType") or "").lower()
        if not mime or mime.startswith("text/plain"):
            return _decode_b64url(body["data"])

    parts = payload.get("parts")
    if isinstance(parts, list):
        for part in parts:
            if isinstance(part, dict):
                extracted = _extract_body_from_payload(part)
                if extracted:
                    return extracted
    return ""


class GoogleGmailClient:
    """Headless VPS Gmail REST API client using Fernet-decrypted OAuth2 refresh token."""

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        encrypted_refresh_token: str,
        sender_email: str,
        token_encryption_key: str | None = None,
        allow_plaintext_local: bool = False,
        timeout_seconds: float = 20.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client_id = (client_id or "").strip()
        self._client_secret = (client_secret or "").strip()
        self._encrypted_refresh_token = (encrypted_refresh_token or "").strip()
        self._sender_email = (sender_email or "").strip()
        self._token_encryption_key = token_encryption_key
        self._allow_plaintext_local = allow_plaintext_local
        self._timeout_seconds = timeout_seconds
        self._external_client = http_client

        if (
            not self._client_id
            or self._client_id.startswith(_PLACEHOLDER_PREFIX)
            or not self._client_secret
            or self._client_secret.startswith(_PLACEHOLDER_PREFIX)
            or not self._sender_email
        ):
            raise PolicyViolationError(
                "Gmail OAuth2 client credentials or sender identity are not configured.",
                code="GMAIL_AUTH_UNCONFIGURED",
            )
        # Validate decryption eagerly (fail closed) without retaining plaintext longer than needed.
        self._decrypt_refresh_token()

    @classmethod
    def from_settings(
        cls,
        settings: Settings | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> GoogleGmailClient:
        cfg = settings or get_settings()
        return cls(
            client_id=cfg.gmail_client_id,
            client_secret=cfg.gmail_client_secret,
            encrypted_refresh_token=cfg.gmail_refresh_token,
            sender_email=cfg.gmail_sender_email,
            token_encryption_key=cfg.token_encryption_key,
            allow_plaintext_local=False,
            http_client=http_client,
        )

    def _decrypt_refresh_token(self) -> str:
        return decrypt_gmail_refresh_token(
            self._encrypted_refresh_token,
            encryption_key=self._token_encryption_key,
            allow_plaintext_local=self._allow_plaintext_local,
        )

    async def _fetch_access_token(self, client: httpx.AsyncClient) -> str:
        refresh_token = self._decrypt_refresh_token()
        resp = await client.post(
            _GOOGLE_TOKEN_URL,
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=self._timeout_seconds,
        )
        if resp.status_code != 200:
            raise ServiceUnavailableError(
                f"Gmail OAuth2 token refresh failed with status {resp.status_code}.",
                code="GMAIL_AUTH_FAILED",
            )
        payload = resp.json()
        access_token = str(payload.get("access_token") or "").strip()
        if not access_token:
            raise ServiceUnavailableError(
                "Gmail OAuth2 token response missing access_token.",
                code="GMAIL_AUTH_FAILED",
            )
        return access_token

    async def health_check(self) -> bool:
        """Verify refresh token can exchange for a short-lived Gmail access token."""
        try:
            if self._external_client is not None:
                await self._fetch_access_token(self._external_client)
            else:
                async with httpx.AsyncClient() as client:
                    await self._fetch_access_token(client)
            return True
        except Exception as exc:
            logger.warning(
                "Gmail OAuth2 health check failed",
                extra={"error_type": type(exc).__name__},
            )
            return False

    async def send_message(self, req: GmailSendRequest) -> GmailSendResult:
        """Send an RFC 2822 email through Gmail REST API."""
        msg = EmailMessage()
        msg["To"] = req.to_email
        msg["From"] = req.sender_email or self._sender_email
        msg["Subject"] = req.subject
        if req.in_reply_to:
            msg["In-Reply-To"] = req.in_reply_to
            msg["References"] = req.in_reply_to
        msg.set_content(req.body_text)

        raw_encoded = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        body: dict[str, Any] = {"raw": raw_encoded}
        if req.thread_id:
            body["threadId"] = req.thread_id

        async def _do_send(client: httpx.AsyncClient) -> GmailSendResult:
            access_token = await self._fetch_access_token(client)
            resp = await client.post(
                f"{_GMAIL_API_BASE}/messages/send",
                headers={"Authorization": f"Bearer {access_token}"},
                json=body,
                timeout=self._timeout_seconds,
            )
            if resp.status_code not in {200, 201}:
                raise ServiceUnavailableError(
                    f"Gmail send failed with HTTP {resp.status_code}.",
                    code="GMAIL_SEND_FAILED",
                )
            data = resp.json()
            msg_id = str(data.get("id") or "").strip()
            thread_id = str(data.get("threadId") or "").strip()
            if not msg_id or not thread_id:
                raise ServiceUnavailableError(
                    "Gmail send response missing message or thread identifier.",
                    code="GMAIL_SEND_INVALID_RESPONSE",
                )
            return GmailSendResult(
                provider_message_id=msg_id,
                provider_thread_id=thread_id,
                sent_at=datetime.now(timezone.utc),
            )

        if self._external_client is not None:
            return await _do_send(self._external_client)
        async with httpx.AsyncClient() as client:
            return await _do_send(client)

    async def list_thread_messages(self, thread_id: str) -> list[GmailThreadMessage]:
        """Fetch normalized messages for a given Gmail thread ID."""
        cleaned_thread = (thread_id or "").strip()
        if not cleaned_thread:
            return []

        async def _do_fetch(client: httpx.AsyncClient) -> list[GmailThreadMessage]:
            access_token = await self._fetch_access_token(client)
            resp = await client.get(
                f"{_GMAIL_API_BASE}/threads/{cleaned_thread}",
                headers={"Authorization": f"Bearer {access_token}"},
                params={"format": "full"},
                timeout=self._timeout_seconds,
            )
            if resp.status_code == 404:
                return []
            if resp.status_code != 200:
                raise ServiceUnavailableError(
                    f"Gmail thread fetch failed with HTTP {resp.status_code}.",
                    code="GMAIL_THREAD_FETCH_FAILED",
                )
            data = resp.json()
            raw_messages = data.get("messages") or []
            parsed: list[GmailThreadMessage] = []
            for raw_msg in raw_messages:
                if not isinstance(raw_msg, dict):
                    continue
                payload = raw_msg.get("payload") if isinstance(raw_msg.get("payload"), dict) else {}
                headers_list = payload.get("headers") if isinstance(payload.get("headers"), list) else []
                header_map = {
                    str(h.get("name") or "").strip().lower(): str(h.get("value") or "")
                    for h in headers_list
                    if isinstance(h, dict)
                }
                _, from_email = parseaddr(header_map.get("from", ""))
                received_at = datetime.now(timezone.utc)
                if "date" in header_map:
                    try:
                        dt = parsedate_to_datetime(header_map["date"])
                        received_at = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
                    except (TypeError, ValueError):
                        received_at = datetime.now(timezone.utc)

                parsed.append(
                    GmailThreadMessage(
                        message_id=str(raw_msg.get("id") or ""),
                        thread_id=str(raw_msg.get("threadId") or cleaned_thread),
                        sender_email=from_email.strip().lower(),
                        subject=header_map.get("subject", ""),
                        snippet=str(raw_msg.get("snippet") or ""),
                        body_text=_extract_body_from_payload(payload) or str(raw_msg.get("snippet") or ""),
                        received_at=received_at,
                    )
                )
            return parsed

        if self._external_client is not None:
            return await _do_fetch(self._external_client)
        async with httpx.AsyncClient() as client:
            return await _do_fetch(client)


class MockGmailClient:
    """Deterministic in-memory GmailClient test double."""

    def __init__(self, *, healthy: bool = True, sender_email: str = "ops@example.org") -> None:
        self.healthy = healthy
        self.sender_email = sender_email
        self.sent_requests: list[GmailSendRequest] = []
        self._threads: dict[str, list[GmailThreadMessage]] = {}
        self._counter = 0
        self.fail_on_send_error: Exception | None = None

    async def health_check(self) -> bool:
        return self.healthy

    async def send_message(self, req: GmailSendRequest) -> GmailSendResult:
        if self.fail_on_send_error is not None:
            raise self.fail_on_send_error
        self._counter += 1
        msg_id = f"mock-msg-{self._counter:04d}"
        thread_id = req.thread_id or f"mock-thread-{self._counter:04d}"
        now = datetime.now(timezone.utc)
        self.sent_requests.append(req)
        self._threads.setdefault(thread_id, []).append(
            GmailThreadMessage(
                message_id=msg_id,
                thread_id=thread_id,
                sender_email=(req.sender_email or self.sender_email).strip().lower(),
                subject=req.subject,
                snippet=req.body_text[:120],
                body_text=req.body_text,
                received_at=now,
            )
        )
        return GmailSendResult(
            provider_message_id=msg_id,
            provider_thread_id=thread_id,
            sent_at=now,
        )

    def add_thread_reply(
        self,
        thread_id: str,
        *,
        sender_email: str,
        subject: str = "Re: Proposal",
        body_text: str = "",
        message_id: str | None = None,
        received_at: datetime | None = None,
    ) -> GmailThreadMessage:
        self._counter += 1
        msg = GmailThreadMessage(
            message_id=message_id or f"mock-reply-{self._counter:04d}",
            thread_id=thread_id,
            sender_email=sender_email.strip().lower(),
            subject=subject,
            snippet=body_text[:120],
            body_text=body_text,
            received_at=received_at or datetime.now(timezone.utc),
        )
        self._threads.setdefault(thread_id, []).append(msg)
        return msg

    async def list_thread_messages(self, thread_id: str) -> list[GmailThreadMessage]:
        return list(self._threads.get(thread_id, []))
