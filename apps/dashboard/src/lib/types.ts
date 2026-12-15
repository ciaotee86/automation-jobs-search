/**
 * Shared TypeScript contracts aligned with Documents/09_API_CONTRACT.md,
 * Documents/10_DASHBOARD_SPEC.md, backend/apps/api/schemas.py, and
 * specs/001-it-freelance-job-hunter/plan.md.
 */

export interface ApiMeta {
  request_id: string;
  timestamp?: string;
  page?: number;
  page_size?: number;
  total?: number;
  total_pages?: number;
}

export interface ApiSuccessEnvelope<T> {
  data: T;
  meta: ApiMeta;
}

export interface ApiErrorDetail {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

export interface ApiErrorEnvelope {
  error: ApiErrorDetail;
  meta: ApiMeta;
}

export type SendingMode = "SHADOW" | "APPROVAL" | "CONTROLLED_AUTO";
export type BackendOutreachMode = "shadow" | "approval" | "auto";
export type TimeRangeKey = "24h" | "7d" | "30d" | "90d";

export interface PauseSwitches {
  discovery_paused: boolean;
  ai_paused: boolean;
  outreach_paused: boolean;
  global_send_pause: boolean;
}

export interface OperatorProfile {
  id?: string;
  username: string;
  email?: string | null;
  role: string;
  outreach_mode?: BackendOutreachMode;
  outreach_global_pause?: boolean;
  gmail_mcp_allow_send?: boolean;
}

export interface AuthSession {
  access_token: string;
  token_type: string;
  expires_at?: string | null;
  expires_in_seconds?: number;
  operator: OperatorProfile;
}

export interface HealthDependencyCheck {
  status: "ok" | "failed" | "stale_or_absent";
  detail?: string | null;
}

export interface HealthCheckResponse {
  status: "ok" | "live" | "ready" | "not_ready" | "degraded" | "error";
  service?: string;
  version?: string;
  outreach_mode?: BackendOutreachMode;
  outreach_global_pause?: boolean;
  timestamp?: string;
  checks?: Record<string, string | HealthDependencyCheck>;
}

export type GeminiPoolSlotState =
  | "active"
  | "cooldown"
  | "disabled"
  | "unconfigured";

export type GeminiRotationStrategy = "sticky" | "round_robin" | string;

export interface GeminiPoolSlotStatus {
  slot_id: string;
  masked_key: string;
  model: string;
  status: GeminiPoolSlotState;
  cooldown_remaining_seconds: number;
  last_error_code: string | null;
}

export interface SystemSettingsSnapshot {
  sending_mode: SendingMode;
  outreach_mode: BackendOutreachMode;
  gmail_mcp_allow_send: boolean;
  effective_send_enabled: boolean;
  pauses: PauseSwitches;
  outreach_global_pause: boolean;
  discovery_pause: boolean;
  ai_pause: boolean;
  deep_analysis_daily_quota: number;
  outreach_daily_cap?: number | null;
  source_default_rate_limit_rpm: number;
  preferred_language: "en" | "vi" | string;
  language_preference: "en" | "vi" | string;
  timezone: string;
  raw_retention_days: number;
  gemini_rotation_strategy: GeminiRotationStrategy;
  ai_key_pool: GeminiPoolSlotStatus[];
  updated_at?: string | null;
  persisted_overrides?: Record<string, unknown>;
}

export interface SystemSettingsPatchInput {
  outreach_mode?: BackendOutreachMode;
  outreach_global_pause?: boolean;
  discovery_pause?: boolean;
  ai_pause?: boolean;
  deep_analysis_daily_quota?: number;
  source_default_rate_limit_rpm?: number;
  raw_retention_days?: number;
  timezone?: string;
  language_preference?: "en" | "vi";
  reason: string;
  confirm_high_risk?: boolean;
  extra_settings?: Record<string, unknown>;
}

export interface WorkerHealthItem {
  name: string;
  status: "OK" | "DEGRADED" | "DOWN" | "PAUSED";
  last_heartbeat_at?: string | null;
  queue_depth?: number;
  processed_today?: number;
  dlq_pending?: number;
  detail?: string | null;
}

export interface ActionAlertItem {
  id: string;
  severity: "INFO" | "WARNING" | "DANGER";
  code: string;
  message: string;
  href?: string | null;
  created_at?: string | null;
}

export interface DashboardSummary {
  time_range: string;
  range_start_utc: string;
  range_end_utc: string;
  discovered_jobs: number;
  unique_jobs: number;
  qualified_jobs: number;
  gmail_ready_jobs: number;
  platform_only_jobs: number;
  drafts_created: number;
  emails_sent: number;
  replies_total: number;
  positive_replies: number;
  projects_won: number;
  sending_mode: SendingMode;
  gmail_mcp_allow_send: boolean;
  pauses: PauseSwitches;
  workers: WorkerHealthItem[];
  alerts: ActionAlertItem[];
}

export interface FunnelStageMetric {
  key: string;
  label: string;
  count: number;
  denominator_count: number;
  denominator_label: string;
  conversion_rate_pct: number;
  note?: string | null;
}

export interface DashboardFunnelData {
  time_range: string;
  range_start_utc: string;
  range_end_utc: string;
  stages: FunnelStageMetric[];
  drafts_created: number;
  emails_sent: number;
  gmail_ready_jobs: number;
  platform_only_jobs: number;
}

export type SourcePolicyStatus =
  | "PENDING_REVIEW"
  | "APPROVED"
  | "BLOCKED"
  | "REVIEW_DUE";

export type SourceType =
  | "PROJECT_MARKETPLACE"
  | "SHORT_TERM_CONTRACT_BOARD"
  | "RFP_RFQ"
  | "COMPANY_PROJECT_PAGE"
  | "COMMUNITY"
  | "OTHER"
  | "MARKETPLACE"
  | "JOB_BOARD"
  | "COMPANY_SITE"
  | "RFP";

export type AccessMethod =
  | "AUTHORIZED_ALERT"
  | "OFFICIAL_API"
  | "RSS"
  | "PUBLIC_WEB_APPROVED"
  | "MANUAL_IMPORT"
  | "MOCK_FIXTURE"
  | "PUBLIC_WEB";

export type SourceFitStatus =
  | "UNKNOWN"
  | "HIGH_FIT"
  | "LOW_FIT"
  | "EMPLOYMENT_HEAVY";

export type SourceHealthStatus = "HEALTHY" | "DEGRADED" | "FAILED" | "PAUSED";

export interface SourceHealthItem {
  source_id: string;
  name: string;
  source_type?: SourceType | string;
  access_method?: AccessMethod | string;
  policy_status: SourcePolicyStatus;
  enabled: boolean;
  health_status: SourceHealthStatus | string;
  source_fit_status?: SourceFitStatus | string;
  target_markets?: string[];
  languages?: string[];
  project_types_supported?: string[];
  last_attempt_at?: string | null;
  last_success_at?: string | null;
  next_scan_at?: string | null;
  discovered_count: number;
  qualified_count: number;
  rejected_count: number;
  qualification_rate_pct: number;
  noise_rate_pct: number;
  failure_rate_pct: number;
  employee_rejection_rate_pct?: number | null;
  estimated_cost_usd?: number | null;
  recent_error?: string | null;
}

export type JobLifecycleStatus =
  | "DISCOVERED"
  | "PREFILTERED"
  | "ANALYSIS_PENDING"
  | "ANALYZED"
  | "AI_FAILED"
  | "QUALIFIED"
  | "DEEP_ANALYSIS_PENDING"
  | "DEEP_ANALYZED"
  | "CONTACT_PENDING"
  | "CONTACT_READY"
  | "REJECTED"
  | "ARCHIVED";

export type DemandType = "ACTIVE" | "POTENTIAL" | "UNKNOWN";
export type RemoteStatus = "REMOTE" | "HYBRID" | "ONSITE" | "UNKNOWN";
export type EngagementType =
  | "FREELANCE"
  | "CONTRACT"
  | "PROJECT"
  | "PART_TIME"
  | "FULL_TIME"
  | "UNKNOWN";
export type BudgetStatus = "KNOWN" | "UNKNOWN" | "NOT_APPLICABLE";
export type HiringStatus =
  | "OPEN"
  | "CLOSED"
  | "FILLED"
  | "AWARDED"
  | "DELISTED"
  | "UNKNOWN";
export type JobDisposition = "PRIORITY" | "REVIEW" | "REJECT";
export type ContactStatus = "GMAIL_READY" | "PLATFORM_ONLY" | "REJECTED" | "UNKNOWN";

export interface JobSummary {
  id: string;
  title: string;
  source_id?: string;
  source_name: string;
  canonical_url?: string;
  country_code?: string | null;
  demand_type: DemandType | string;
  remote_status: RemoteStatus | string;
  engagement_type: EngagementType | string;
  engagement_model?: string | null;
  employment_term?: string | null;
  delivery_mode?: string | null;
  scope_type?: string | null;
  duration_bucket?: string | null;
  eligibility_status?: string | null;
  eligibility_reason_codes?: string[];
  classification_confidence?: number | null;
  classification_reason?: string | null;
  duration_label?: string | null;
  budget_status: BudgetStatus | string;
  budget_label?: string | null;
  total_score?: number | null;
  disposition?: JobDisposition | null;
  hiring_status: HiringStatus | string;
  last_verified_at?: string | null;
  contact_status: ContactStatus | string;
  lifecycle_status: JobLifecycleStatus | string;
  discovered_at: string;
}

export interface JobListFilters {
  q?: string;
  status?: string;
  disposition?: string;
  demand_type?: string;
  country?: string;
  remote_status?: string;
  engagement_type?: string;
  engagement_model?: string;
  eligibility_status?: string;
  duration_bucket?: string;
  contact_status?: string;
  source_id?: string;
  min_score?: number | string;
  max_score?: number | string;
  sort_by?: string;
  sort_dir?: "asc" | "desc";
  page?: number;
  page_size?: number;
}

export interface JobEvidenceItem {
  id: string;
  evidence_type: string;
  field_name: string;
  quoted_text: string;
  source_url: string;
  observed_at: string;
  confidence: number;
}

export interface RequiredSkillItem {
  name: string;
  importance: "required" | "preferred" | "nice_to_have" | string;
  evidence_ids: string[];
}

export interface CapabilityMatchItem {
  capability_id: string;
  fit: "strong" | "partial" | "weak" | "none" | "unknown" | string;
  reason: string;
}

export interface AnalysisRiskItem {
  type: string;
  severity: "low" | "medium" | "high" | "critical" | string;
  evidence_ids: string[];
}

export interface InitialBatchAnalysisResult {
  job_id?: string;
  demand_type?: DemandType | string;
  scope_summary?: string;
  required_skills?: RequiredSkillItem[];
  deliverables?: string[];
  engagement_type?: EngagementType | string;
  remote_status?: RemoteStatus | string;
  engagement_model?: string;
  employment_term?: string;
  delivery_mode?: string;
  scope_type?: string;
  duration_bucket?: string;
  freelance_evidence?: string[];
  employment_evidence?: string[];
  onsite_travel_evidence?: string[];
  location_evidence?: string[];
  ongoing_responsibilities?: string[];
  classification_reason?: string;
  capability_matches?: CapabilityMatchItem[];
  risks?: AnalysisRiskItem[];
  missing_information?: string[];
  confidence?: number;
  evidence_ids?: string[];
}

export interface DeepAnalysisResult {
  schema_version?: string;
  deliverables_summary?: string;
  implementation_scope?: string;
  skill_gaps?: string[];
  delivery_risks?: string[];
  clarification_questions?: string[];
  recommended_action?: "pursue" | "review" | "reject" | string;
  proposal_outline?: string;
  confidence?: number;
  evidence_ids?: string[];
}

export interface JobAnalysisItem {
  id: string;
  analysis_kind: "INITIAL_BATCH" | "DEEP_ANALYSIS" | string;
  analysis_version: string;
  provider: string;
  model: string;
  prompt_version: string;
  schema_version: string;
  confidence: number;
  status: string;
  result_json: Record<string, unknown>;
  created_at: string;
}

export interface JobScoreBreakdown {
  id: string;
  score_version: string;
  total_score: number;
  skill_fit_score: number;
  scope_score: number;
  demand_score: number;
  budget_score: number;
  contact_score: number;
  delivery_fit_score: number;
  disposition: JobDisposition;
  is_manual_override: boolean;
  override_reason?: string | null;
  overridden_by?: string | null;
  reason_json: Record<string, unknown>;
  created_at: string;
}

export interface JobContactItem {
  id: string;
  job_id: string;
  email_address?: string | null;
  email_normalized?: string | null;
  contact_name?: string | null;
  contact_role?: string | null;
  contact_type?: string | null;
  contact_status: ContactStatus | string;
  evidence_url?: string | null;
  evidence_text?: string | null;
  verified_at?: string | null;
  verification_method?: string | null;
}

export interface JobNoteItem {
  id: string;
  job_id: string;
  author: string;
  note_text: string;
  created_at: string;
  updated_at?: string | null;
}

export interface JobDetail extends JobSummary {
  external_id?: string | null;
  canonical_url: string;
  description: string;
  location_text?: string | null;
  duration_min_days?: number | null;
  duration_max_days?: number | null;
  budget_min?: number | null;
  budget_max?: number | null;
  budget_currency?: string | null;
  posted_at?: string | null;
  last_activity_at?: string | null;
  last_verified_at?: string | null;
  next_check_at?: string | null;
  availability_confidence: number;
  application_count?: number | null;
  evidences: JobEvidenceItem[];
  analyses: JobAnalysisItem[];
  latest_score?: JobScoreBreakdown | null;
  scores?: JobScoreBreakdown[];
  contacts: JobContactItem[];
  notes: JobNoteItem[];
  audit_events?: AuditEventRecord[];
}

export interface PriorityQueueItem {
  id: string;
  job_id: string;
  job_title: string;
  source_name?: string | null;
  priority_rank: number;
  score_snapshot: number;
  evidence_confidence: number;
  freshness_at?: string | null;
  status: string;
  scheduled_at?: string | null;
}

export interface PriorityQueueResponse {
  items: PriorityQueueItem[];
  daily_quota_limit: number;
  daily_quota_used: number;
  daily_quota_remaining: number;
}

export interface SourceRecord {
  id: string;
  name: string;
  source_type: SourceType | string;
  base_url: string;
  access_method: AccessMethod | string;
  policy_status: SourcePolicyStatus;
  policy_evidence_url?: string | null;
  policy_reviewed_by?: string | null;
  policy_reviewed_at?: string | null;
  enabled: boolean;
  scan_interval_seconds: number;
  rate_limit_rpm?: number | null;
  last_attempt_at?: string | null;
  last_success_at?: string | null;
  next_scan_at?: string | null;
  health_status: SourceHealthStatus | string;
  source_fit_status?: SourceFitStatus | string;
  target_markets?: string[];
  languages?: string[];
  project_types_supported?: string[];
  qualification_rate_pct?: number | null;
  noise_rate_pct?: number | null;
  failure_rate_pct?: number | null;
  employee_rejection_rate_pct?: number | null;
  config_json?: Record<string, unknown>;
}

export interface SourceCreateInput {
  name: string;
  source_type: SourceType;
  base_url: string;
  access_method: AccessMethod;
  scan_interval_seconds: number;
  rate_limit_rpm?: number | null;
  policy_evidence_url?: string;
  target_markets?: string[];
  languages?: string[];
  project_types_supported?: string[];
}

export interface SourceUpdateInput {
  name?: string;
  source_type?: SourceType | string;
  base_url?: string;
  access_method?: AccessMethod | string;
  scan_interval_seconds?: number;
  rate_limit_rpm?: number | null;
  policy_evidence_url?: string | null;
  enabled?: boolean;
  source_fit_status?: SourceFitStatus | string;
  target_markets?: string[];
  languages?: string[];
  project_types_supported?: string[];
  config_json?: Record<string, unknown>;
  reason?: string;
}

export interface SourceApproveInput {
  policy_evidence_url: string;
  reason: string;
  enable?: boolean;
}

export interface SourceRunRecord {
  id: string;
  source_id: string;
  started_at: string;
  finished_at?: string | null;
  status: "RUNNING" | "SUCCESS" | "PARTIAL_SUCCESS" | "FAILED" | string;
  records_seen: number;
  records_created: number;
  records_updated: number;
  error_code?: string | null;
  error_summary?: string | null;
  request_metadata_json?: Record<string, unknown>;
  created_at?: string;
}

export type CapabilityLevel =
  | "L1_PROVEN"
  | "L2_AI_ASSISTED"
  | "L3_EXPERIMENTAL"
  | "L4_OUT_OF_SCOPE";

export interface CapabilityRecord {
  id: string;
  service_group: string;
  capability_name: string;
  level: CapabilityLevel;
  evidence_description: string;
  limitations: string;
  active: boolean;
  version: string;
}

export interface CapabilityCreateInput {
  service_group: string;
  capability_name: string;
  level: CapabilityLevel;
  evidence_description: string;
  limitations: string;
  active: boolean;
  version?: string;
  reason?: string;
}

export interface CapabilityUpdateInput {
  service_group?: string;
  capability_name?: string;
  level?: CapabilityLevel;
  evidence_description?: string;
  limitations?: string;
  active?: boolean;
  reason: string;
}

export type DraftStatus =
  | "DRAFT"
  | "PENDING_APPROVAL"
  | "APPROVED"
  | "SENT"
  | "FAILED"
  | "CANCELLED";

export type ReplyStatus = "NONE" | "REPLIED" | "POSITIVE" | "NEGATIVE" | "OPT_OUT";

export interface PolicyGateCheck {
  gate_key: string;
  label: string;
  passed: boolean;
  detail?: string | null;
}

export interface OutreachDraftRecord {
  id: string;
  job_id: string;
  job_title?: string | null;
  contact_id: string;
  recipient_email?: string | null;
  contact_status?: ContactStatus | string | null;
  provider: string;
  language: "en" | "vi" | string;
  subject: string;
  body_text: string;
  draft_status: DraftStatus | string;
  sending_mode_at_creation: SendingMode | string;
  approval_status: string;
  approval_version_hash?: string | null;
  approved_by?: string | null;
  approved_at?: string | null;
  sent_at?: string | null;
  provider_message_id?: string | null;
  provider_thread_id?: string | null;
  reply_status: ReplyStatus | string;
  follow_up_count: number;
  next_follow_up_at?: string | null;
  evidence_ids: string[];
  evidence_snippets?: JobEvidenceItem[];
  template_version?: string | null;
  last_error?: string | null;
  policy_gates?: PolicyGateCheck[];
  created_at: string;
  updated_at?: string | null;
}

export interface OutreachEventRecord {
  id: string;
  draft_id?: string | null;
  job_id?: string | null;
  event_type: string;
  actor_id?: string | null;
  detail?: string | null;
  provider_message_id?: string | null;
  provider_thread_id?: string | null;
  created_at: string;
}

export interface SuppressionEntryRecord {
  id: string;
  email_normalized?: string | null;
  domain?: string | null;
  reason: string;
  source: string;
  active: boolean;
  created_at: string;
  updated_at?: string | null;
}

export interface SuppressionCreateInput {
  email?: string;
  domain?: string;
  reason: string;
  source?: string;
}

export interface AuditEventRecord {
  id: string;
  actor_type: string;
  actor_id?: string | null;
  action: string;
  entity_type: string;
  entity_id?: string | null;
  before_json?: Record<string, unknown> | null;
  after_json?: Record<string, unknown> | null;
  reason?: string | null;
  correlation_id?: string | null;
  created_at: string;
}

export interface AuditEventFilters {
  actor_type?: string;
  actor_id?: string;
  action?: string;
  entity_type?: string;
  entity_id?: string;
  correlation_id?: string;
  created_after?: string;
  created_before?: string;
  page?: number;
  page_size?: number;
}

export interface DlqItemRecord {
  id: string;
  queue_name: string;
  task_name: string;
  entity_type?: string | null;
  entity_id?: string | null;
  idempotency_key?: string | null;
  payload_json: Record<string, unknown>;
  error_code?: string | null;
  error_message?: string | null;
  retry_count: number;
  status: "PENDING" | "RETRYING" | "RESOLVED" | "DISCARDED" | string;
  correlation_id?: string | null;
  created_at?: string | null;
  resolved_at?: string | null;
  resolved_by?: string | null;
}
