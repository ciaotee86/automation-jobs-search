"""Gmail OAuth2 integration client and mock test double."""

from backend.integrations.gmail.client import (
    GmailClient,
    GmailSendRequest,
    GmailSendResult,
    GmailThreadMessage,
    GoogleGmailClient,
    MockGmailClient,
    decrypt_gmail_refresh_token,
    encrypt_gmail_refresh_token,
)

__all__ = [
    "GmailClient",
    "GmailSendRequest",
    "GmailSendResult",
    "GmailThreadMessage",
    "GoogleGmailClient",
    "MockGmailClient",
    "decrypt_gmail_refresh_token",
    "encrypt_gmail_refresh_token",
]
