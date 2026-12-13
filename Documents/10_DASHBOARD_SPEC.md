# 10 — Web Dashboard Specification

## 1. Product behavior

The dashboard is a separate browser client. It is a control and visibility layer, not the runtime engine. Closing the browser must not stop scanning or workers.

## 2. Navigation

1. Overview
2. Jobs
3. Priority Queue
4. Outreach
5. Sources
6. Analytics
7. Capability Matrix
8. Settings & Operations
9. Audit Log

## 3. Overview

Show:
- discovered jobs;
- unique jobs;
- qualified jobs;
- Gmail Ready;
- Platform Only;
- drafts created;
- emails sent;
- replies;
- positive replies;
- projects won.

Every metric must have a defined time range and denominator. Drafts and sent messages must be separate values.

Also show:
- current sending mode;
- send gate state;
- discovery/AI/outreach pause state;
- worker and source health;
- recent failures requiring action.

## 4. Jobs list

Columns:
- title;
- source;
- country;
- demand type;
- remote/engagement type;
- duration;
- budget status;
- score/disposition;
- hiring status/freshness;
- contact status;
- discovered date.

Filters and sorting must be server-side. Do not load all records into the browser.

## 5. Job detail

Sections:
- source summary and original link;
- normalized job details;
- evidence for important fields;
- AI analysis and confidence;
- capability matches and gaps;
- score breakdown;
- freshness and availability;
- contact evidence;
- audit/history;
- actions: mark priority/review/reject, add note, reanalyze, archive.

A user must be able to inspect why a job was scored or rejected.

## 6. Outreach screen

- Tabs: Drafts, Pending Approval, Approved, Sent, Replies, Blocked.
- Preview recipient, subject and complete body.
- Show evidence used for personalization.
- Show sending mode and all policy gate outcomes.
- Approve/reject/edit actions.
- Any edit invalidates previous approval.
- In Shadow Mode, no send button/action should be offered.
- In Approval Mode, send action is available only after explicit approval.
- In Controlled Auto Mode, show the active policy and limits.

## 7. Sources screen

Show:
- policy status and evidence;
- enabled/paused state;
- access method;
- last attempt/success;
- next scan;
- discovery and qualification rates;
- noise and failure rates;
- recent run errors.

A source cannot be enabled from the UI unless its policy status is approved.

## 8. Capability matrix

Allow editing service/capability records with version history. Require evidence/limitations for L1 and L2. Do not silently upgrade capability levels based on AI output.

## 9. Settings and operations

Controls:
- sending mode;
- global send pause;
- discovery pause;
- AI pause;
- per-source pause;
- quota and rate limits;
- language preference;
- timezone;
- retention policy.

High-risk settings require confirmation and audit events.

## 10. UX and accessibility

- Clear empty/loading/error states.
- Confirm destructive or consequential actions.
- Use accessible labels, keyboard navigation and adequate contrast.
- Do not rely on color alone for status.
- Keep evidence and uncertainty visible rather than burying them in AI summaries.
