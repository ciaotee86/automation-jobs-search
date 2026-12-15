"""freelancermap public projects HTML adapter with strict SSRF and policy guards."""

from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import re
import uuid
from datetime import datetime, timezone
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

_DEFAULT_FREELANCERMAP_URL = "https://www.freelancermap.com/projects"
_DEFAULT_USER_AGENT = "ITFreelanceJobHunter/1.0"
_PROJECT_ID_RE = re.compile(r"-(\d+)(?:[/?#].*)?$")


class _FreelancermapListingParser(HTMLParser):
    """Depth-tracked stdlib HTML parser for freelancermap `<div class="project-card">` items."""

    def __init__(self) -> None:
        super().__init__()
        self.items: list[dict[str, Any]] = []
        self._in_card = False
        self._depth = 0
        self._cur: dict[str, Any] | None = None
        self._in_title = False
        self._in_company = False
        self._capture_testid: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        d = dict(attrs)
        cls = d.get("class", "") or ""
        cls_tokens = cls.split()
        if tag == "div" and "project-card" in cls_tokens:
            self._in_card = True
            self._depth = 1
            self._cur = {
                "title": "",
                "url": "",
                "company": "",
                "location_text": "",
                "remote_label": "",
                "contract_type": "",
                "duration_text": "",
                "start_text": "",
                "created_text": "",
            }
            self._in_title = False
            self._in_company = False
            self._capture_testid = None
            return

        if not self._in_card or self._cur is None:
            return

        if tag == "div":
            self._depth += 1

        if tag == "a" and d.get("data-id") == "project-card-title":
            href = (d.get("href") or "").strip()
            if href:
                self._cur["url"] = href
            self._in_title = True
        elif tag == "div" and "project-card-company" in cls_tokens:
            self._in_company = True
        elif d.get("data-testid") in {
            "city",
            "remoteInPercent",
            "type",
            "duration",
            "beginningText",
            "created",
        }:
            self._capture_testid = d.get("data-testid")

    def handle_data(self, data: str) -> None:
        if not self._in_card or self._cur is None:
            return
        cleaned = " ".join(data.split())
        if not cleaned:
            return
        if self._in_title:
            self._cur["title"] = f"{self._cur['title']} {cleaned}".strip()
        elif self._in_company:
            self._cur["company"] = f"{self._cur['company']} {cleaned}".strip()
        elif self._capture_testid == "city":
            self._cur["location_text"] = f"{self._cur['location_text']} {cleaned}".strip()
        elif self._capture_testid == "remoteInPercent":
            self._cur["remote_label"] = f"{self._cur['remote_label']} {cleaned}".strip()
        elif self._capture_testid == "type":
            self._cur["contract_type"] = f"{self._cur['contract_type']} {cleaned}".strip()
        elif self._capture_testid == "duration":
            self._cur["duration_text"] = f"{self._cur['duration_text']} {cleaned}".strip()
        elif self._capture_testid == "beginningText":
            self._cur["start_text"] = f"{self._cur['start_text']} {cleaned}".strip()
        elif self._capture_testid == "created":
            self._cur["created_text"] = f"{self._cur['created_text']} {cleaned}".strip()

    def handle_endtag(self, tag: str) -> None:
        if not self._in_card or self._cur is None:
            return
        if tag == "a" and self._in_title:
            self._in_title = False
        if tag == "span" and self._capture_testid == "created":
            self._capture_testid = None
        if tag == "div":
            self._in_company = False
            self._capture_testid = None
            self._depth -= 1
            if self._depth <= 0:
                if self._cur.get("url") and self._cur.get("title"):
                    self.items.append(self._cur)
                self._in_card = False
                self._cur = None


def parse_freelancermap_listing_html(html_text: str, *, base_url: str) -> list[dict[str, Any]]:
    """Extract raw project dictionaries from freelancermap listing HTML."""
    parser = _FreelancermapListingParser()
    parser.feed(html_text)
    results: list[dict[str, Any]] = []
    for item in parser.items:
        row = dict(item)
        row["url"] = urljoin(base_url, row["url"])
        results.append(row)
    return results


class FreelancermapAdapter(SourceAdapter):
    """Public web adapter for freelancermap IT projects."""

    def __init__(
        self,
        *,
        source_id: str | uuid.UUID | None = None,
        base_url: str = _DEFAULT_FREELANCERMAP_URL,
        config: dict[str, Any] | None = None,
        http_client: httpx.AsyncClient | None = None,
        rate_limit_rpm: int = 15,
    ) -> None:
        super().__init__(source_id=source_id, base_url=base_url, config=config)
        self._http_client = http_client
        self._owned_client: httpx.AsyncClient | None = None
        self._rate_limit_rpm = max(1, int(self.config.get("rate_limit_rpm", rate_limit_rpm)))
        self._requests_made = 0
        self._closed = False

    def _effective_url(self) -> str:
        return (self.base_url or "").strip() or _DEFAULT_FREELANCERMAP_URL

    def _page_url(self, page_num: int) -> str:
        base = self._effective_url()
        if page_num <= 1:
            return base
        parsed = urlsplit(base)
        params = dict(parse_qsl(parsed.query, keep_blank_values=True))
        params["pagenr"] = str(page_num)
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(params), ""))

    def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client
        if self._owned_client is None:
            self._owned_client = create_ssrf_safe_async_client(
                timeout=45.0,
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
                detail=f"freelancermap reachable (HTTP {resp.status_code})",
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
            raise ValueError("freelancermap item is missing 'url'.")
        validated_url = validate_outbound_url_strict(raw_url, allow_http=False)

        title = str(raw_item.get("title") or "").strip()
        if not title:
            raise ValueError("freelancermap item is missing 'title'.")

        m = _PROJECT_ID_RE.search(validated_url)
        source_key = (
            f"fmap-{m.group(1)}"
            if m
            else f"fmap-{hashlib.sha256(validated_url.encode('utf-8')).hexdigest()[:20]}"
        )

        company = str(raw_item.get("company") or "").strip()
        location_raw = raw_item.get("location_text")
        location_text = str(location_raw).strip() if location_raw else None
        remote_label = str(raw_item.get("remote_label") or "").strip()
        contract_type = str(raw_item.get("contract_type") or "").strip()
        duration_text = str(raw_item.get("duration_text") or "").strip()
        start_text = str(raw_item.get("start_text") or "").strip()

        desc_parts = [title]
        if company:
            desc_parts.append(f"Company: {company}")
        if contract_type:
            desc_parts.append(f"Contract: {contract_type}")
        if remote_label:
            desc_parts.append(f"Work mode: {remote_label}")
        if duration_text:
            desc_parts.append(f"Duration: {duration_text}")
        if start_text:
            desc_parts.append(f"Start: {start_text}")
        if location_text:
            desc_parts.append(f"Location: {location_text}")
        description = " | ".join(desc_parts)

        metadata: dict[str, Any] = {
            "access_method": "PUBLIC_WEB_APPROVED",
        }
        if company:
            metadata["company"] = company
        if remote_label:
            metadata["remote_label"] = remote_label
        if contract_type:
            metadata["contract_type"] = contract_type
        if duration_text:
            metadata["duration_text"] = duration_text

        return AdapterItemDTO(
            source_key=source_key,
            source_url=validated_url,
            retrieved_at=datetime.now(timezone.utc),
            title=title,
            description=description,
            location_text=location_text,
            published_at=None,
            metadata=metadata,
            raw_payload=dict(raw_item),
        )

    async def fetch_page(
        self,
        cursor: str | None = None,
        since: datetime | None = None,
        limit: int = 25,
    ) -> FetchPageResult:
        del since
        if self._closed:
            raise ValidationFailedError("FreelancermapAdapter is closed.")
        await self.validate_config()
        if limit < 1:
            raise ValidationFailedError("Pagination limit must be >= 1.")

        page_num = 1
        if cursor is not None and cursor.strip():
            try:
                page_num = int(cursor.strip())
            except ValueError as exc:
                raise ValidationFailedError(f"Invalid freelancermap cursor '{cursor}'.") from exc
            if page_num < 1:
                raise ValidationFailedError("freelancermap page cursor must be >= 1.")

        target_url = self._page_url(page_num)
        resp = await self._get_client().get(target_url)
        self._requests_made += 1
        resp.raise_for_status()

        html_text = resp.text
        if "Just a moment" in html_text or "cf-browser-verification" in html_text:
            raise ValidationFailedError("freelancermap returned an anti-bot challenge page.")

        parsed_rows = parse_freelancermap_listing_html(html_text, base_url=target_url)
        normalized: list[AdapterItemDTO] = []
        errors: list[FetchPageError] = []
        for idx, row in enumerate(parsed_rows[:limit]):
            try:
                normalized.append(self.normalize(row))
            except Exception as exc:
                errors.append(
                    FetchPageError(
                        item_key=str(row.get("url") or f"fmap-{page_num}-{idx}"),
                        error_code="ITEM_NORMALIZE_ERROR",
                        message=str(exc),
                        retryable=False,
                    )
                )

        has_more = f"pagenr={page_num + 1}" in html_text and len(parsed_rows) > 0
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
