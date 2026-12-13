# 08 — Contact Discovery & Gmail Outreach

## 1. Contact policy

Gmail is the only outreach channel.

Statuses:
- `GMAIL_READY`: a public, permitted and evidence-backed email address is available.
- `PLATFORM_ONLY`: no eligible email; platform contact exists but the system does not message through it.
- `REJECTED`: contact is invalid, prohibited, suppressed or otherwise unusable.

Never guess email addresses. Do not generate likely addresses from names/domains. Do not bypass platform messaging.

## 2. Contact evidence requirements

For every extracted email, store:
- exact email string;
- evidence URL;
- visible context or section;
- retrieval timestamp;
- source and source policy approval;
- whether it appears to be a business/general contact or personal address;
- validation result and method.

Syntax validation is not proof of deliverability. Do not send test messages merely to verify an address.

## 3. Draft generation

Draft requirements:
- English or Vietnamese.
- Personalized only with verified facts.
- Concise, relevant and professional.
- No unsupported claim about lost revenue, business performance or urgency.
- Do not claim commissioned work or client experience that does not exist.
- Do not imply an existing relationship.
- Avoid making price, milestone or delivery commitments unless user supplies/approves them.
- Respect the user's actual capability matrix.

Each draft should store the evidence IDs used for personalization and the prompt/template version.

## 4. Sending modes

### Shadow Mode — default
- Generate and store drafts.
- No send operation can be invoked.
- `GMAIL_MCP_ALLOW_SEND=false`.
- Used for initial validation.

### Approval Mode
- User reviews the exact recipient, subject and body.
- Approval applies only to that immutable draft version.
- Any edit invalidates previous approval.
- Send only after explicit approval and all policy gates pass.

### Controlled Auto Mode
May be enabled only after separate approval and successful test period. Auto-send requires:
- approved source and permitted contact extraction;
- `GMAIL_READY`;
- evidence-backed recipient;
- no active suppression/opt-out;
- allowed geography and outreach purpose;
- low-risk job classification;
- no price, milestone or timeline commitment;
- sender identity and signature approved;
- applicable legal policy configured;
- daily/domain limits not exceeded;
- global send switch enabled;
- Gmail authorization healthy;
- idempotency key unused.

If any check fails, block and route to manual approval.

## 5. Initial conservative controls

Exact numeric limits are OPEN. Begin with conservative configurable limits. Do not copy prior suggested daily/domain quotas as approved settings.

Provide:
- per-day send cap;
- per-domain cap and cooldown;
- per-contact cooldown;
- maximum follow-up count;
- follow-up delay;
- global kill switch;
- per-source disable switch;
- suppression list;
- duplicate-recipient detection.

## 6. Reply and follow-up handling

- Sync Gmail threads and correlate by provider thread/message IDs.
- On any reply, stop scheduled follow-ups until classified.
- On negative response, stop outreach for the thread/contact.
- On opt-out/stop request, add suppression entry immediately.
- Do not send follow-ups if thread correlation is uncertain.
- Keep human review for ambiguous replies.

## 7. Audit requirements

Record:
- draft created/edited;
- approval/rejection actor and time;
- sending mode;
- each gate result;
- send attempt and provider response;
- message ID/thread ID;
- reply detected;
- follow-up scheduled/cancelled;
- suppression changes.

Never log OAuth refresh tokens or full sensitive credentials.
