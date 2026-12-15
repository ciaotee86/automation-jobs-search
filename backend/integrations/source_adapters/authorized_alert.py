"""AuthorizedAlertAdapter for project-first alert feeds (PeoplePerHour, freelancermap, Workana, Guru)."""

from __future__ import annotations

import asyncio
import email
from email import policy as email_policy
from email.utils import parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin

from backend.core.errors import ValidationFailedError
from backend.integrations.source_adapters.base import (
    AdapterItemDTO,
    FetchPageError,
    FetchPageResult,
    RateLimitState,
    SourceAdapter,
    SourceHealthCheckResult,
)
from backend.integrations.source_adapters.ssrf import (
    SSRFBlockedError,
    validate_outbound_url,
    validate_outbound_url_strict,
)


def _parse_alert_datetime(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    iso_candidate = cleaned[:-1] + "+00:00" if cleaned.endswith(("Z", "z")) else cleaned
    try:
        parsed = datetime.fromisoformat(iso_candidate)
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except ValueError:
        pass
    try:
        parsed_rfc = parsedate_to_datetime(cleaned)
        return (
            parsed_rfc.replace(tzinfo=timezone.utc)
            if parsed_rfc.tzinfo is None
            else parsed_rfc.astimezone(timezone.utc)
        )
    except (TypeError, ValueError):
        return None

_BUDGET_RANGE_RE = re.compile(
    r"(?i)(US\$|\$|€|EUR|£|GBP|USD|CAD|AUD|VND|₫)\s*"
    r"(\d[\d,]*(?:\.\d+)?)\s*(?:[-–to]+\s*(?:US\$|\$|€|EUR|£|GBP|USD|CAD|AUD|VND|₫)?\s*(\d[\d,]*(?:\.\d+)?))?"
)
_DURATION_LINE_RE = re.compile(
    r"(?i)(?:duration|timeline|timeframe|term)\s*[:\-]\s*([^\r\n;]+)"
)
_LOCATION_LINE_RE = re.compile(
    r"(?i)(?:location|country|market|region)\s*[:\-]\s*([^\r\n;]+)"
)
_DELIVERABLES_LINE_RE = re.compile(
    r"(?i)(?:deliverables?|scope)\s*[:\-]\s*([^\r\n]+)"
)
_URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)

_SYMBOL_CURRENCY = {
    "$": "USD",
    "US$": "USD",
    "€": "EUR",
    "EUR": "EUR",
    "£": "GBP",
    "GBP": "GBP",
    "USD": "USD",
    "CAD": "CAD",
    "AUD": "AUD",
    "VND": "VND",
    "₫": "VND",
}


_BLOCK_TAGS = frozenset({"tr", "li", "article", "section", "p", "div", "td"})


class _AnchorTextExtractor(HTMLParser):
    """Lightweight stdlib HTML anchor + text extractor with per-link block context."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[dict[str, Any]] = []
        self.text_chunks: list[str] = []
        self._current_href: str | None = None
        self._current_link_text: list[str] = []
        self._current_link_start: int = 0
        self._block_stack: list[tuple[str, int]] = []
        self._closed_blocks: list[tuple[int, int]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        if lowered in _BLOCK_TAGS:
            self._block_stack.append((lowered, len(self.text_chunks)))
        if lowered == "a":
            href = dict(attrs).get("href")
            if href:
                self._current_href = href.strip()
                self._current_link_text = []
                self._current_link_start = len(self.text_chunks)

    def handle_data(self, data: str) -> None:
        cleaned = " ".join(data.split())
        if cleaned:
            self.text_chunks.append(cleaned)
            if self._current_href is not None:
                self._current_link_text.append(cleaned)

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered == "a" and self._current_href is not None:
            label = " ".join(self._current_link_text).strip()
            self.links.append(
                {
                    "href": self._current_href,
                    "label": label,
                    "start_idx": self._current_link_start,
                    "end_idx": len(self.text_chunks),
                }
            )
            self._current_href = None
            self._current_link_text = []
        if lowered in _BLOCK_TAGS and self._block_stack:
            for idx in range(len(self._block_stack) - 1, -1, -1):
                if self._block_stack[idx][0] == lowered:
                    _, start_idx = self._block_stack.pop(idx)
                    end_idx = len(self.text_chunks)
                    if end_idx > start_idx:
                        self._closed_blocks.append((start_idx, end_idx))
                    break


def _parse_budget_fields(text: str) -> dict[str, Any]:
    """Extract explicit project budget bounds + currency without inventing estimates."""
    match = _BUDGET_RANGE_RE.search(text or "")
    if not match:
        return {}
    raw_curr = match.group(1).upper()
    currency = _SYMBOL_CURRENCY.get(raw_curr, raw_curr)
    try:
        b_min = float(match.group(2).replace(",", ""))
        b_max = float(match.group(3).replace(",", "")) if match.group(3) else b_min
    except ValueError:
        return {}
    if b_max < b_min:
        b_min, b_max = b_max, b_min
    return {
        "budget_min": b_min,
        "budget_max": b_max,
        "budget_currency": currency,
    }


def _extract_email_body_and_meta(raw_text: str) -> tuple[str, str | None, datetime | None, str]:
    """Parse RFC-822 email headers + text/html body if input looks like an email."""
    if "\n" not in raw_text or not any(
        hdr in raw_text[:600].lower() for hdr in ("subject:", "from:", "content-type:", "mime-version:")
    ):
        return raw_text, None, None, "plain_or_html"

    msg = email.message_from_string(raw_text, policy=email_policy.default)
    subject = str(msg.get("Subject") or "").strip() or None
    published_at = _parse_alert_datetime(str(msg.get("Date") or "").strip() or None)

    plain_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            if ctype == "text/plain":
                payload = part.get_content()
                if isinstance(payload, str):
                    plain_parts.append(payload)
            elif ctype == "text/html":
                payload = part.get_content()
                if isinstance(payload, str):
                    html_parts.append(payload)
    else:
        payload = msg.get_content()
        if isinstance(payload, str):
            if (msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(payload)
            else:
                plain_parts.append(payload)

    if html_parts:
        return "\n".join(html_parts), subject, published_at, "rfc822_html"
    return "\n".join(plain_parts) or raw_text, subject, published_at, "rfc822_text"


def _parse_html_alert_items(
    html_text: str,
    *,
    base_url: str | None,
    subject: str | None,
    published_at: datetime | None,
    resolve_dns: bool = False,
) -> list[dict[str, Any]]:
    parser = _AnchorTextExtractor()
    parser.feed(html_text)
    full_text = "\n".join(parser.text_chunks)

    candidates: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for link in parser.links:
        href = link["href"]
        label = link["label"]
        resolved = urljoin(base_url, href) if base_url and href.startswith("/") else href
        if not resolved.lower().startswith(("http://", "https://")):
            continue
        try:
            validated = validate_outbound_url(
                resolved,
                resolve_dns=resolve_dns,
                strict_dns=resolve_dns,
            )
        except SSRFBlockedError:
            continue
        if validated in seen_urls:
            continue
        title = label or subject or ""
        if len(title) < 4:
            continue
        seen_urls.add(validated)
        candidates.append(
            {
                "url": validated,
                "title": title,
                "start_idx": int(link["start_idx"]),
                "end_idx": int(link["end_idx"]),
            }
        )

    items: list[dict[str, Any]] = []
    total_chunks = len(parser.text_chunks)
    for idx, cand in enumerate(candidates):
        if len(candidates) == 1:
            snippet_text = full_text
        else:
            c_start = cand["start_idx"]
            c_end = cand["end_idx"]
            prev_end = candidates[idx - 1]["end_idx"] if idx > 0 else 0
            next_start = (
                candidates[idx + 1]["start_idx"] if idx + 1 < len(candidates) else total_chunks
            )
            isolated_blocks = [
                (b_start, b_end)
                for b_start, b_end in parser._closed_blocks
                if b_start <= c_start
                and b_end >= c_end
                and not any(
                    o_idx != idx
                    and (
                        (b_start <= other["start_idx"] < b_end)
                        or (b_start < other["end_idx"] <= b_end)
                    )
                    for o_idx, other in enumerate(candidates)
                )
            ]
            tight_block = (
                min(isolated_blocks, key=lambda b: b[1] - b[0]) if isolated_blocks else None
            )
            if tight_block is not None and tight_block[1] > c_end:
                slice_start, slice_end = tight_block
            else:
                slice_start = max(
                    prev_end,
                    tight_block[0] if tight_block is not None else max(0, c_start - 3),
                )
                slice_end = min(next_start, c_end + 25)
                if slice_end <= slice_start:
                    slice_start, slice_end = c_start, max(c_end, c_start + 1)
            snippet_text = "\n".join(parser.text_chunks[slice_start:slice_end]) or cand["title"]

        item: dict[str, Any] = {
            "url": cand["url"],
            "title": cand["title"],
            "description": snippet_text[:4000],
            "published_at": published_at.isoformat() if published_at else None,
        }
        item.update(_parse_budget_fields(f"{cand['title']}\n{snippet_text}"))
        dur_m = _DURATION_LINE_RE.search(snippet_text)
        if dur_m:
            item["duration_text"] = dur_m.group(1).strip()
        loc_m = _LOCATION_LINE_RE.search(snippet_text)
        if loc_m:
            item["location_text"] = loc_m.group(1).strip()
        deliv_m = _DELIVERABLES_LINE_RE.search(snippet_text)
        if deliv_m:
            item["deliverables"] = [
                part.strip() for part in deliv_m.group(1).split(",") if part.strip()
            ]
        items.append(item)

    return items


def _parse_plain_text_alert_items(
    plain_text: str,
    *,
    base_url: str | None,
    subject: str | None,
    published_at: datetime | None,
    resolve_dns: bool = False,
) -> list[dict[str, Any]]:
    blocks = [blk.strip() for blk in re.split(r"\n\s*---+\s*\n|\n{2,}", plain_text) if blk.strip()]
    items: list[dict[str, Any]] = []

    for block in blocks:
        validated: str | None = None
        for url_m in _URL_RE.finditer(block):
            raw_url = url_m.group(0).rstrip(".,;)")
            resolved = (
                urljoin(base_url, raw_url)
                if base_url and raw_url.startswith("/")
                else raw_url
            )
            try:
                validated = validate_outbound_url(
                    resolved,
                    resolve_dns=resolve_dns,
                    strict_dns=resolve_dns,
                )
                break
            except SSRFBlockedError:
                continue
        if not validated:
            continue

        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        title_line = next(
            (
                re.sub(r"(?i)^(?:title|project)\s*[:\-]\s*", "", ln).strip()
                for ln in lines
                if not ln.lower().startswith(("http://", "https://", "url:", "link:"))
            ),
            subject or "",
        )
        if not title_line:
            continue

        item: dict[str, Any] = {
            "url": validated,
            "title": title_line,
            "description": block,
            "published_at": published_at.isoformat() if published_at else None,
        }
        item.update(_parse_budget_fields(block))
        dur_m = _DURATION_LINE_RE.search(block)
        if dur_m:
            item["duration_text"] = dur_m.group(1).strip()
        loc_m = _LOCATION_LINE_RE.search(block)
        if loc_m:
            item["location_text"] = loc_m.group(1).strip()
        deliv_m = _DELIVERABLES_LINE_RE.search(block)
        if deliv_m:
            item["deliverables"] = [
                part.strip() for part in deliv_m.group(1).split(",") if part.strip()
            ]
        items.append(item)

    return items


def parse_alert_email_payload(
    payload: str | bytes | dict[str, Any] | list[Any],
    *,
    base_url: str | None = None,
    source_name: str | None = None,
    resolve_dns: bool = False,
) -> list[dict[str, Any]]:
    """Parse authorized JSON, RFC-822 email, HTML, or text alert payloads without guessing facts."""
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8", errors="replace")

    items: list[dict[str, Any]]
    if isinstance(payload, list):
        items = [dict(row) for row in payload if isinstance(row, dict) and row]
    elif isinstance(payload, dict):
        if not payload:
            items = []
        elif "items" in payload or "alert_items" in payload:
            nested = payload.get("items")
            if nested is None:
                nested = payload.get("alert_items")
            if isinstance(nested, list):
                items = [dict(row) for row in nested if isinstance(row, dict) and row]
            else:
                items = []
        else:
            items = [dict(payload)]
    elif not isinstance(payload, str) or not payload.strip():
        return []
    else:
        cleaned = payload.strip()
        if cleaned.startswith("{") or cleaned.startswith("["):
            try:
                decoded = json.loads(cleaned)
                return parse_alert_email_payload(
                    decoded,
                    base_url=base_url,
                    source_name=source_name,
                    resolve_dns=resolve_dns,
                )
            except json.JSONDecodeError:
                pass

        body, subject, published_at, kind = _extract_email_body_and_meta(cleaned)
        if kind == "rfc822_html" or ("<a " in body.lower() and "</a>" in body.lower()):
            items = _parse_html_alert_items(
                body,
                base_url=base_url,
                subject=subject,
                published_at=published_at,
                resolve_dns=resolve_dns,
            )
        else:
            items = _parse_plain_text_alert_items(
                body,
                base_url=base_url,
                subject=subject,
                published_at=published_at,
                resolve_dns=resolve_dns,
            )

    if source_name:
        for item in items:
            item.setdefault("source_name", source_name)
    return items


class AuthorizedAlertAdapter(SourceAdapter):
    """Adapter ingesting authorized saved-search / email alert items for project-first sources.

    Supports ``config_json["items"]`` / ``config_json["alert_items"]`` as well as
    optional ``config_json["raw_alert_payload"]`` or ``config_json["alert_emails"]``.
    Never bypasses logins, CAPTCHAs, or anti-bot protections.
    """

    def __init__(
        self,
        *,
        source_id: str | uuid.UUID | None = None,
        base_url: str = "",
        config: dict[str, Any] | None = None,
        items: list[dict[str, Any]] | None = None,
        rate_limit_rpm: int = 30,
    ) -> None:
        super().__init__(source_id=source_id, base_url=base_url, config=config)
        cfg = self.config
        resolved_items: list[dict[str, Any]] = []
        if items is not None:
            resolved_items.extend(dict(row) for row in items if isinstance(row, dict))
        else:
            direct = cfg.get("items") or cfg.get("alert_items")
            if isinstance(direct, list):
                resolved_items.extend(dict(row) for row in direct if isinstance(row, dict))

            raw_payload = cfg.get("raw_alert_payload")
            if raw_payload:
                resolved_items.extend(
                    parse_alert_email_payload(raw_payload, base_url=self.base_url or None)
                )

            alert_emails = cfg.get("alert_emails")
            if isinstance(alert_emails, list):
                for email_payload in alert_emails:
                    resolved_items.extend(
                        parse_alert_email_payload(email_payload, base_url=self.base_url or None)
                    )

        self._items = resolved_items
        self._rate_limit_rpm = max(1, int(cfg.get("rate_limit_rpm", rate_limit_rpm)))
        self._requests_made = 0
        self._closed = False

    async def validate_config(self) -> None:
        if self.base_url and self.base_url.strip():
            await asyncio.to_thread(validate_outbound_url_strict, self.base_url.strip())
        if not isinstance(self._items, list):
            raise ValidationFailedError("AuthorizedAlertAdapter items must be a list.")

    async def health_check(self) -> SourceHealthCheckResult:
        return SourceHealthCheckResult(
            healthy=not self._closed,
            status="healthy" if not self._closed else "closed",
            detail=f"{len(self._items)} authorized alert item(s) loaded",
        )

    def normalize(self, raw_item: dict[str, Any]) -> AdapterItemDTO:
        raw_url = str(raw_item.get("source_url") or raw_item.get("url") or "").strip()
        if not raw_url:
            raise ValueError("Authorized alert item is missing required 'url' or 'source_url'.")
        if raw_url.startswith("/") and self.base_url:
            raw_url = urljoin(self.base_url, raw_url)
        validated_url = validate_outbound_url_strict(raw_url)

        title = str(raw_item.get("title") or raw_item.get("subject") or "").strip()
        if not title:
            raise ValueError("Authorized alert item is missing required 'title'.")

        source_key = str(
            raw_item.get("source_key")
            or raw_item.get("id")
            or raw_item.get("external_id")
            or ""
        ).strip()
        if not source_key:
            digest = hashlib.sha256(f"{validated_url}\n{title}".encode("utf-8")).hexdigest()[:24]
            source_key = f"alert-{digest}"

        description = str(raw_item.get("description") or raw_item.get("body") or "")
        location_raw = (
            raw_item.get("location_text")
            if "location_text" in raw_item
            else raw_item.get("location")
        )
        location_text = (
            str(location_raw).strip() or None if location_raw is not None else None
        )

        published_at = _parse_alert_datetime(raw_item.get("published_at") or raw_item.get("date"))
        retrieved_at = _parse_alert_datetime(raw_item.get("retrieved_at")) or datetime.now(timezone.utc)

        raw_meta = raw_item.get("metadata")
        metadata: dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, dict) else {}
        metadata.setdefault("access_method", "AUTHORIZED_ALERT")

        for field in (
            "budget_min",
            "budget_max",
            "budget_currency",
            "duration_text",
            "deliverables",
            "country_code",
            "query_term",
            "alert_name",
        ):
            if raw_item.get(field) is not None and field not in metadata:
                metadata[field] = raw_item[field]

        if isinstance(raw_item.get("budget"), str) and (
            "budget_min" not in metadata and "budget_max" not in metadata
        ):
            metadata.update(_parse_budget_fields(raw_item["budget"]))

        if self.config.get("platform_messaging_only") is True:
            metadata["platform_messaging_only"] = True

        return AdapterItemDTO(
            source_key=source_key,
            source_url=validated_url,
            retrieved_at=retrieved_at,
            title=title,
            description=description,
            location_text=location_text,
            published_at=published_at,
            metadata=metadata,
            raw_payload=dict(raw_item),
        )

    async def fetch_page(
        self,
        cursor: str | None = None,
        since: datetime | None = None,
        limit: int = 25,
    ) -> FetchPageResult:
        if self._closed:
            raise ValidationFailedError("AuthorizedAlertAdapter is closed.")
        await self.validate_config()
        if limit < 1:
            raise ValidationFailedError("Pagination limit must be >= 1.")

        offset = 0
        if cursor is not None and cursor.strip() != "":
            try:
                offset = int(cursor.strip())
            except ValueError as exc:
                raise ValidationFailedError(f"Invalid alert cursor '{cursor}'.") from exc
            if offset < 0:
                raise ValidationFailedError("Alert cursor must be non-negative.")

        self._requests_made += 1

        filtered_items = self._items
        if since is not None:
            since_utc = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
            kept: list[dict[str, Any]] = []
            for row in self._items:
                pub_dt = _parse_alert_datetime(row.get("published_at") or row.get("date"))
                if pub_dt is None or pub_dt >= since_utc:
                    kept.append(row)
            filtered_items = kept

        slice_items = filtered_items[offset : offset + limit]
        normalized: list[AdapterItemDTO] = []
        errors: list[FetchPageError] = []

        for idx, raw_item in enumerate(slice_items):
            item_key = str(
                raw_item.get("source_key")
                or raw_item.get("id")
                or raw_item.get("external_id")
                or f"index-{offset + idx}"
            )
            try:
                normalized.append(await asyncio.to_thread(self.normalize, raw_item))
            except Exception as exc:
                errors.append(
                    FetchPageError(
                        item_key=item_key,
                        error_code="ITEM_NORMALIZE_ERROR",
                        message=str(exc),
                        retryable=False,
                    )
                )

        next_offset = offset + len(slice_items)
        has_more = next_offset < len(filtered_items)
        next_cursor = str(next_offset) if has_more else None

        return FetchPageResult(
            items=normalized,
            next_cursor=next_cursor,
            has_more=has_more,
            errors=errors,
            rate_limit=await self.get_rate_limit_state(),
        )

    async def get_rate_limit_state(self) -> RateLimitState:
        remaining = max(0, self._rate_limit_rpm - self._requests_made)
        return RateLimitState(
            requests_per_minute=self._rate_limit_rpm,
            remaining=remaining,
            throttled=remaining == 0,
        )

    async def close(self) -> None:
        self._closed = True
