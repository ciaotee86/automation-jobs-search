"""PeoplePerHour public freelance-jobs HTML adapter with strict SSRF and policy guards."""

from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx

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
    create_ssrf_safe_async_client,
    validate_outbound_url_strict,
)

_DEFAULT_PPH_IT_URL = "https://www.peopleperhour.com/freelance-jobs/technology-programming"
_DEFAULT_USER_AGENT = "ITFreelanceJobHunter/1.0"

_JOB_ID_SUFFIX_RE = re.compile(r"-(\d+)(?:[/?#].*)?$")
_RELATIVE_AGE_RE = re.compile(
    r"(?i)(\d+)\s+(minute|minutes|hour|hours|day|days|week|weeks|month|months)\s+ago"
)
_PRICE_RE = re.compile(
    r"(?i)(US\$|\$|£|€|USD|GBP|EUR)\s*(\d[\d,]*(?:\.\d+)?)"
    r"(?:\s*[-–]\s*(?:US\$|\$|£|€|USD|GBP|EUR)?\s*(\d[\d,]*(?:\.\d+)?))?"
)
_CURRENCY_MAP = {
    "$": "USD",
    "US$": "USD",
    "USD": "USD",
    "£": "GBP",
    "GBP": "GBP",
    "€": "EUR",
    "EUR": "EUR",
}


def _parse_relative_age(text: str | None, *, now: datetime | None = None) -> datetime | None:
    if not text:
        return None
    m = _RELATIVE_AGE_RE.search(text)
    if not m:
        return None
    qty = int(m.group(1))
    unit = m.group(2).lower()
    ref = now or datetime.now(timezone.utc)
    if unit.startswith("minute"):
        return ref - timedelta(minutes=qty)
    if unit.startswith("hour"):
        return ref - timedelta(hours=qty)
    if unit.startswith("day"):
        return ref - timedelta(days=qty)
    if unit.startswith("week"):
        return ref - timedelta(weeks=qty)
    if unit.startswith("month"):
        return ref - timedelta(days=qty * 30)
    return None


def _parse_budget_from_price(price_text: str | None) -> dict[str, Any]:
    if not price_text:
        return {}
    cleaned = " ".join(price_text.split())
    if not cleaned:
        return {}
    if "/hr" in cleaned.lower() or "per hour" in cleaned.lower() or "hourly" in cleaned.lower():
        return {"hourly_rate_label": cleaned}

    m = _PRICE_RE.search(cleaned)
    if not m:
        return {}
    sym = m.group(1).upper()
    currency = _CURRENCY_MAP.get(sym, "USD")
    try:
        lo = float(m.group(2).replace(",", ""))
        hi = float(m.group(3).replace(",", "")) if m.group(3) else lo
    except ValueError:
        return {}
    if lo <= 0:
        return {}
    if hi < lo:
        lo, hi = hi, lo
    return {
        "budget_min": lo,
        "budget_max": hi,
        "budget_currency": currency,
    }


class _PeoplePerHourListingParser(HTMLParser):
    """Stdlib HTML parser for PeoplePerHour SSR project listing cards."""

    def __init__(self) -> None:
        super().__init__()
        self.items: list[dict[str, Any]] = []
        self._in_li = False
        self._li_depth = 0
        self._cur: dict[str, Any] | None = None
        self._capture_target: str | None = None
        self._capture_depth: int = 0
        self._in_footer_span = False
        self._footer_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        d = dict(attrs)
        cls = d.get("class", "") or ""
        if tag == "li" and "list__item" in cls:
            self._in_li = True
            self._li_depth = 1
            self._cur = {
                "title": "",
                "url": "",
                "description": "",
                "price_text": "",
                "footer_items": [],
            }
            self._capture_target = None
            self._footer_chunks = []
            return

        if not self._in_li or self._cur is None:
            return

        if tag == "li":
            self._li_depth += 1

        if tag == "a" and "item__url" in cls:
            href = (d.get("href") or "").strip()
            if href:
                self._cur["url"] = href
            self._capture_target = "title"
            self._capture_depth = 1
        elif tag == "p" and "item__desc" in cls:
            self._capture_target = "description"
            self._capture_depth = 1
        elif tag == "div" and "card__price" in cls:
            self._capture_target = "price_text"
            self._capture_depth = 1
        elif tag == "div" and "card__footer-left" in cls:
            self._capture_target = "footer"
            self._capture_depth = 1
        elif self._capture_target == "footer" and tag == "span":
            self._in_footer_span = True
            self._footer_chunks = []
            self._capture_depth += 1
        elif self._capture_target is not None:
            self._capture_depth += 1

    def handle_data(self, data: str) -> None:
        if not self._in_li or self._cur is None or not self._capture_target:
            return
        cleaned = " ".join(data.split())
        if not cleaned:
            return
        if self._capture_target in ("title", "description", "price_text"):
            existing = self._cur[self._capture_target]
            self._cur[self._capture_target] = f"{existing} {cleaned}".strip() if existing else cleaned
        elif self._capture_target == "footer" and self._in_footer_span:
            self._footer_chunks.append(cleaned)

    def handle_endtag(self, tag: str) -> None:
        if not self._in_li or self._cur is None:
            return

        if self._capture_target == "footer" and tag == "span" and self._in_footer_span:
            text = " ".join(self._footer_chunks).strip()
            if text:
                self._cur["footer_items"].append(text)
            self._footer_chunks = []
            self._in_footer_span = False

        if self._capture_target is not None:
            self._capture_depth -= 1
            if self._capture_depth <= 0:
                self._capture_target = None
                self._capture_depth = 0

        if tag == "li":
            self._li_depth -= 1
            if self._li_depth <= 0:
                if self._cur.get("url") and self._cur.get("title"):
                    self.items.append(self._cur)
                self._in_li = False
                self._cur = None
                self._capture_target = None


def parse_peopleperhour_listing_html(html_text: str, *, base_url: str) -> list[dict[str, Any]]:
    """Extract raw project dictionaries from PeoplePerHour listing HTML."""
    parser = _PeoplePerHourListingParser()
    parser.feed(html_text)
    results: list[dict[str, Any]] = []
    for item in parser.items:
        full_url = urljoin(base_url, item["url"])
        footer_items: list[str] = item.get("footer_items", [])
        age_text = next((f for f in footer_items if "ago" in f.lower()), None)
        proposals_text = next((f for f in footer_items if "proposal" in f.lower()), None)
        location_text = next(
            (
                f
                for f in footer_items
                if f != age_text and f != proposals_text and "proposal" not in f.lower()
            ),
            None,
        )
        results.append(
            {
                "title": item["title"],
                "url": full_url,
                "description": item["description"],
                "price_text": item["price_text"],
                "age_text": age_text,
                "proposals_text": proposals_text,
                "location_text": location_text,
            }
        )
    return results


class PeoplePerHourAdapter(SourceAdapter):
    """Public web adapter for PeoplePerHour IT/Programming freelance projects."""

    def __init__(
        self,
        *,
        source_id: str | uuid.UUID | None = None,
        base_url: str = _DEFAULT_PPH_IT_URL,
        config: dict[str, Any] | None = None,
        http_client: httpx.AsyncClient | None = None,
        rate_limit_rpm: int = 20,
    ) -> None:
        super().__init__(source_id=source_id, base_url=base_url, config=config)
        self._http_client = http_client
        self._owned_client: httpx.AsyncClient | None = None
        self._rate_limit_rpm = max(1, int(self.config.get("rate_limit_rpm", rate_limit_rpm)))
        self._requests_made = 0
        self._closed = False

    def _effective_url(self) -> str:
        raw = (self.base_url or "").strip()
        if not raw:
            return _DEFAULT_PPH_IT_URL
        parsed = urlsplit(raw)
        if parsed.path.rstrip("/") == "/freelance-jobs" and not self.config.get("preserve_base_url"):
            return _DEFAULT_PPH_IT_URL
        return raw

    def _page_url(self, page_num: int) -> str:
        base = self._effective_url()
        if page_num <= 1:
            return base
        parsed = urlsplit(base)
        params = dict(parse_qsl(parsed.query, keep_blank_values=True))
        params["page"] = str(page_num)
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(params), ""))

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client
        if self._owned_client is None:
            self._owned_client = create_ssrf_safe_async_client(
                timeout=20.0,
                allow_http=False,
                headers={"User-Agent": _DEFAULT_USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
            )
        return self._owned_client

    async def validate_config(self) -> None:
        validate_outbound_url_strict(self._effective_url(), allow_http=False)

    async def health_check(self) -> SourceHealthCheckResult:
        if self._closed:
            return SourceHealthCheckResult(healthy=False, status="closed", detail="Adapter closed.")
        try:
            await self.validate_config()
            resp = await self._get_client().get(self._effective_url())
            resp.raise_for_status()
            return SourceHealthCheckResult(
                healthy=True,
                status="healthy",
                detail=f"PeoplePerHour reachable (HTTP {resp.status_code})",
            )
        except Exception as exc:
            return SourceHealthCheckResult(
                healthy=False,
                status="unhealthy",
                detail=f"{type(exc).__name__}: {exc}",
            )

    def normalize(self, raw_item: dict[str, Any]) -> AdapterItemDTO:
        raw_url = str(raw_item.get("url") or raw_item.get("source_url") or "").strip()
        if not raw_url:
            raise ValueError("PeoplePerHour item is missing 'url'.")
        validated_url = validate_outbound_url_strict(raw_url, allow_http=False)

        title = str(raw_item.get("title") or "").strip()
        if not title:
            raise ValueError("PeoplePerHour item is missing 'title'.")

        m = _JOB_ID_SUFFIX_RE.search(validated_url)
        source_key = (
            f"pph-{m.group(1)}"
            if m
            else f"pph-{hashlib.sha256(validated_url.encode('utf-8')).hexdigest()[:20]}"
        )

        price_text = str(raw_item.get("price_text") or "").strip()
        proposals_text = str(raw_item.get("proposals_text") or "").strip()
        age_text = str(raw_item.get("age_text") or "").strip()
        location_raw = raw_item.get("location_text")
        location_text = str(location_raw).strip() if location_raw else None

        desc_parts = [str(raw_item.get("description") or "").strip()]
        if price_text:
            desc_parts.append(f"Budget: {price_text}")
        if location_text:
            desc_parts.append(f"Location: {location_text}")
        if proposals_text:
            desc_parts.append(f"Proposals: {proposals_text}")
        description = " | ".join(part for part in desc_parts if part)

        metadata: dict[str, Any] = {
            "access_method": "PUBLIC_WEB_APPROVED",
            "platform_messaging_only": True,
        }
        metadata.update(_parse_budget_from_price(price_text))
        if proposals_text:
            metadata["proposals_text"] = proposals_text

        return AdapterItemDTO(
            source_key=source_key,
            source_url=validated_url,
            retrieved_at=datetime.now(timezone.utc),
            title=title,
            description=description,
            location_text=location_text,
            published_at=_parse_relative_age(age_text),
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
            raise ValidationFailedError("PeoplePerHourAdapter is closed.")
        await self.validate_config()
        if limit < 1:
            raise ValidationFailedError("Pagination limit must be >= 1.")

        page_num = 1
        if cursor is not None and cursor.strip():
            try:
                page_num = int(cursor.strip())
            except ValueError as exc:
                raise ValidationFailedError(f"Invalid PeoplePerHour cursor '{cursor}'.") from exc
            if page_num < 1:
                raise ValidationFailedError("PeoplePerHour page cursor must be >= 1.")

        target_url = self._page_url(page_num)
        resp = await self._get_client().get(target_url)
        self._requests_made += 1
        resp.raise_for_status()

        html_text = resp.text
        if "Just a moment" in html_text or "cf-browser-verification" in html_text:
            raise ValidationFailedError("PeoplePerHour returned an anti-bot challenge page.")

        parsed_rows = parse_peopleperhour_listing_html(html_text, base_url=target_url)
        if since is not None:
            since_utc = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
            filtered: list[dict[str, Any]] = []
            for row in parsed_rows:
                pub = _parse_relative_age(row.get("age_text"))
                if pub is None or pub >= since_utc:
                    filtered.append(row)
            parsed_rows = filtered

        normalized: list[AdapterItemDTO] = []
        errors: list[FetchPageError] = []
        for idx, row in enumerate(parsed_rows[:limit]):
            try:
                normalized.append(self.normalize(row))
            except Exception as exc:
                errors.append(
                    FetchPageError(
                        item_key=str(row.get("url") or f"pph-{page_num}-{idx}"),
                        error_code="ITEM_NORMALIZE_ERROR",
                        message=str(exc),
                        retryable=False,
                    )
                )

        has_more = f"page={page_num + 1}" in html_text and len(parsed_rows) > 0
        next_cursor = str(page_num + 1) if has_more else None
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
        if self._owned_client is not None:
            await self._owned_client.aclose()
            self._owned_client = None
