"""Cryptographic helpers: scrypt password hashing, PyJWT tokens, and Fernet secret encryption."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import math
import secrets
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from cryptography.fernet import Fernet, InvalidToken
from redis.exceptions import RedisError

from backend.core.config import get_settings
from backend.core.errors import AuthenticationError, PolicyViolationError, ValidationFailedError

_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_SCRYPT_MAXMEM = 32 * 1024 * 1024


def hash_password(password: str) -> str:
    """Hash a plaintext password using hashlib.scrypt with a random 16-byte salt."""
    if not isinstance(password, str) or len(password) == 0:
        raise ValidationFailedError("Password must not be empty.")
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        maxmem=_SCRYPT_MAXMEM,
        dklen=_SCRYPT_DKLEN,
    )
    salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii")
    dk_b64 = base64.urlsafe_b64encode(derived).decode("ascii")
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_b64}${dk_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify plaintext password against stored scrypt hash in constant time."""
    if not password or not stored_hash:
        return False
    try:
        scheme, n_str, r_str, p_str, salt_b64, dk_b64 = stored_hash.split("$")
        if scheme != "scrypt":
            return False
        n = int(n_str)
        r = int(r_str)
        p = int(p_str)
        if n <= 1 or r <= 0 or p <= 0:
            return False
        salt = base64.urlsafe_b64decode(salt_b64.encode("ascii"))
        expected_dk = base64.urlsafe_b64decode(dk_b64.encode("ascii"))
        computed_dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            maxmem=_SCRYPT_MAXMEM,
            dklen=len(expected_dk),
        )
        return hmac.compare_digest(computed_dk, expected_dk)
    except Exception:
        return False


def _validate_jwt_secret(raw_key: str, *, for_verification: bool = False) -> str:
    key = (raw_key or "").strip()
    invalid = (
        not key
        or key.lower().startswith("replace_with_")
        or len(key.encode("utf-8")) < 32
    )
    if invalid:
        if for_verification:
            raise AuthenticationError(
                "Authentication secret is missing, placeholder, or shorter than 32 bytes."
            )
        raise PolicyViolationError(
            "AUTH_SECRET_KEY must be configured with at least 32 bytes and must not be a placeholder."
        )
    return key


def create_access_token(
    subject: str,
    *,
    role: str = "operator",
    expires_minutes: int | None = None,
    extra_claims: dict[str, Any] | None = None,
    secret_key: str | None = None,
    algorithm: str | None = None,
) -> str:
    """Create a signed JWT access token; fails closed if AUTH_SECRET_KEY is unset or weak."""
    settings = get_settings()
    key = _validate_jwt_secret(
        secret_key if secret_key is not None else settings.auth_secret_key,
        for_verification=False,
    )
    if not subject or not subject.strip():
        raise ValidationFailedError("JWT subject must not be empty.")

    alg = algorithm or settings.auth_algorithm
    ttl_minutes = expires_minutes if expires_minutes is not None else settings.access_token_expire_minutes
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": subject.strip(),
        "role": role,
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl_minutes)).timestamp()),
    }
    if extra_claims:
        for k, v in extra_claims.items():
            if k not in {"sub", "role", "jti", "iat", "exp"}:
                payload[k] = v

    token = jwt.encode(payload, key, algorithm=alg)
    return token if isinstance(token, str) else token.decode("utf-8")


def verify_access_token(
    token: str,
    *,
    secret_key: str | None = None,
    algorithms: list[str] | None = None,
) -> dict[str, Any]:
    """Verify a signed JWT access token and return decoded claims."""
    if not token or not token.strip():
        raise AuthenticationError("Missing bearer token.")

    settings = get_settings()
    key = _validate_jwt_secret(
        secret_key if secret_key is not None else settings.auth_secret_key,
        for_verification=True,
    )

    algs = algorithms or [settings.auth_algorithm]
    try:
        payload = jwt.decode(
            token.strip(),
            key,
            algorithms=algs,
            options={"require": ["sub", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationError("Access token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthenticationError("Invalid access token.") from exc

    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        raise AuthenticationError("Access token missing valid subject.")
    return payload


def derive_fernet_key(raw_key: str, *, app_env: str | None = None) -> bytes:
    """Derive a valid 32-byte URL-safe base64 Fernet key from TOKEN_ENCRYPTION_KEY."""
    cleaned = (raw_key or "").strip()
    if not cleaned or cleaned.lower().startswith("replace_with_"):
        raise PolicyViolationError("TOKEN_ENCRYPTION_KEY is not configured or uses a placeholder.")

    raw_bytes = cleaned.encode("utf-8")
    try:
        Fernet(raw_bytes)
        return raw_bytes
    except Exception as exc:
        resolved_env = (app_env or get_settings().app_env or "local").strip().lower()
        if resolved_env in {"staging", "production"}:
            raise PolicyViolationError(
                "TOKEN_ENCRYPTION_KEY must be a valid 32-byte URL-safe base64 Fernet key in staging/production."
            ) from exc
        digest = hashlib.sha256(raw_bytes).digest()
        return base64.urlsafe_b64encode(digest)


def _get_fernet(encryption_key: str | None = None) -> Fernet:
    settings = get_settings()
    raw = encryption_key if encryption_key is not None else settings.token_encryption_key
    return Fernet(derive_fernet_key(raw, app_env=settings.app_env))


def encrypt_secret(plaintext: str, *, encryption_key: str | None = None) -> str:
    """Encrypt a sensitive string using Fernet symmetric encryption."""
    if not isinstance(plaintext, str) or plaintext == "":
        raise ValidationFailedError("Plaintext secret must not be empty.")
    token_bytes = _get_fernet(encryption_key).encrypt(plaintext.encode("utf-8"))
    return token_bytes.decode("ascii")


def decrypt_secret(ciphertext: str, *, encryption_key: str | None = None) -> str:
    """Decrypt a Fernet-encrypted string; fails closed on invalid ciphertext or key."""
    if not isinstance(ciphertext, str) or ciphertext.strip() == "":
        raise ValidationFailedError("Ciphertext must not be empty.")
    try:
        plain_bytes = _get_fernet(encryption_key).decrypt(ciphertext.strip().encode("ascii"))
        return plain_bytes.decode("utf-8")
    except InvalidToken as exc:
        raise PolicyViolationError("Failed to decrypt protected secret.") from exc


encrypt_token = encrypt_secret
decrypt_token = decrypt_secret


_RATE_LIMIT_REDIS_LOCK = threading.Lock()
_RATE_LIMIT_REDIS_CACHE: dict[tuple[str, float, float], Any] = {}


def _get_rate_limit_redis_wrapper(redis_url: str) -> Any:
    """Return a process-cached RedisClientWrapper for login rate-limiting."""
    from backend.modules.queueing.redis_client import RedisClientWrapper

    cache_key = (redis_url, 0.2, 0.2)
    with _RATE_LIMIT_REDIS_LOCK:
        wrapper = _RATE_LIMIT_REDIS_CACHE.get(cache_key)
        if wrapper is None:
            wrapper = RedisClientWrapper(redis_url, connect_timeout=0.2, socket_timeout=0.2)
            _RATE_LIMIT_REDIS_CACHE[cache_key] = wrapper
        return wrapper


async def aclose_rate_limit_redis_clients() -> None:
    """Close and clear all process-cached RedisClientWrapper instances for rate-limiting."""
    with _RATE_LIMIT_REDIS_LOCK:
        wrappers = list(_RATE_LIMIT_REDIS_CACHE.values())
        _RATE_LIMIT_REDIS_CACHE.clear()
    for wrapper in wrappers:
        try:
            await wrapper.close()
        except Exception:
            pass


class LoginRateLimiter:
    """Sliding-window failed-login rate limiter backed by Redis with in-memory fallback."""

    def __init__(
        self,
        *,
        max_attempts: int = 5,
        window_seconds: int = 900,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.window_seconds = max(1, int(window_seconds))
        self._lock = threading.Lock()
        self._memory_failures: dict[str, deque[float]] = {}
        self._redis_down_until: float = 0.0

    def _check_memory(self, client_key: str) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._memory_failures.get(client_key)
            if not bucket:
                return True, 0
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_attempts:
                retry_after = max(1, int(math.ceil((bucket[0] + self.window_seconds) - now)))
                return False, retry_after
            return True, 0

    def _record_memory(self, client_key: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._memory_failures.setdefault(client_key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            bucket.append(now)

    def _clear_memory(self, client_key: str) -> None:
        with self._lock:
            self._memory_failures.pop(client_key, None)

    async def check_allowed(self, client_key: str, *, redis_url: str | None = None) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds) for the given client IP/key."""
        if time.monotonic() >= self._redis_down_until and redis_url:
            wrapper = _get_rate_limit_redis_wrapper(redis_url)
            try:
                now = time.time()
                cutoff = now - self.window_seconds
                redis_key = f"auth:login_fail:{client_key}"
                client = wrapper.get_client()
                pipe = client.pipeline(transaction=True)
                pipe.zremrangebyscore(redis_key, "-inf", cutoff)
                pipe.zrange(redis_key, 0, -1, withscores=True)
                _, entries = await asyncio.wait_for(pipe.execute(), timeout=0.25)
                if len(entries) >= self.max_attempts:
                    oldest_ts = float(entries[0][1])
                    retry_after = max(1, int(math.ceil((oldest_ts + self.window_seconds) - now)))
                    return False, retry_after
                return True, 0
            except (RedisError, OSError, TimeoutError):
                self._redis_down_until = time.monotonic() + 30.0

        return self._check_memory(client_key)

    async def record_failure(self, client_key: str, *, redis_url: str | None = None) -> None:
        """Record a failed authentication attempt in the sliding window."""
        self._record_memory(client_key)
        if time.monotonic() >= self._redis_down_until and redis_url:
            wrapper = _get_rate_limit_redis_wrapper(redis_url)
            try:
                now = time.time()
                cutoff = now - self.window_seconds
                redis_key = f"auth:login_fail:{client_key}"
                member = f"{now}:{uuid.uuid4().hex[:8]}"
                client = wrapper.get_client()
                pipe = client.pipeline(transaction=True)
                pipe.zremrangebyscore(redis_key, "-inf", cutoff)
                pipe.zadd(redis_key, {member: now})
                pipe.expire(redis_key, self.window_seconds)
                await asyncio.wait_for(pipe.execute(), timeout=0.25)
            except (RedisError, OSError, TimeoutError):
                self._redis_down_until = time.monotonic() + 30.0

    async def reset(self, client_key: str, *, redis_url: str | None = None) -> None:
        """Clear failed login counter on successful authentication."""
        self._clear_memory(client_key)
        if time.monotonic() >= self._redis_down_until and redis_url:
            wrapper = _get_rate_limit_redis_wrapper(redis_url)
            try:
                await asyncio.wait_for(wrapper.delete(f"auth:login_fail:{client_key}"), timeout=0.25)
            except (RedisError, OSError, TimeoutError):
                self._redis_down_until = time.monotonic() + 30.0


class TokenRevocationStore:
    """JWT jti revocation denylist backed by Redis with in-memory TTL fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._revoked_until: dict[str, float] = {}
        self._redis_down_until: float = 0.0

    def _prune_memory(self, now: float) -> None:
        expired = [jti for jti, exp in self._revoked_until.items() if exp <= now]
        for jti in expired:
            del self._revoked_until[jti]

    async def revoke(
        self,
        jti: str,
        exp_epoch: int | float | None = None,
        *,
        redis_url: str | None = None,
    ) -> None:
        if not jti:
            return
        now = time.time()
        exp_ts = float(exp_epoch) if exp_epoch is not None else (now + 3600.0)
        ttl = max(1, int(math.ceil(exp_ts - now)))
        with self._lock:
            self._prune_memory(now)
            self._revoked_until[jti] = exp_ts

        if time.monotonic() >= self._redis_down_until and redis_url:
            from backend.modules.queueing.redis_client import RedisClientWrapper

            wrapper = RedisClientWrapper(redis_url, connect_timeout=0.2, socket_timeout=0.2)
            try:
                await asyncio.wait_for(
                    wrapper.set(f"auth:revoked_jti:{jti}", "1", ex=ttl),
                    timeout=0.25,
                )
            except (RedisError, OSError, TimeoutError):
                self._redis_down_until = time.monotonic() + 30.0
            finally:
                try:
                    await wrapper.close()
                except Exception:
                    pass

    async def is_revoked(self, jti: str | None, *, redis_url: str | None = None) -> bool:
        if not jti:
            return False
        now = time.time()
        with self._lock:
            self._prune_memory(now)
            if jti in self._revoked_until:
                return True

        if time.monotonic() >= self._redis_down_until and redis_url:
            from backend.modules.queueing.redis_client import RedisClientWrapper

            wrapper = RedisClientWrapper(redis_url, connect_timeout=0.2, socket_timeout=0.2)
            try:
                val = await asyncio.wait_for(
                    wrapper.get(f"auth:revoked_jti:{jti}"),
                    timeout=0.25,
                )
                return val is not None
            except (RedisError, OSError, TimeoutError):
                self._redis_down_until = time.monotonic() + 30.0
            finally:
                try:
                    await wrapper.close()
                except Exception:
                    pass

        return False
