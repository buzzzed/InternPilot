// REST response shapes (internpilot/dashboard/queries.py, manage.py, app.py).

export type JobStatus =
  | "new" | "queued_auto" | "queued_review" | "skipped" | "rejected" | "applying" | "submitted" | "dry_run_ok"
  | "needs_input" | "needs_human" | "needs_login" | "failed" | "expired" | "duplicate" | "submit_uncertain"
  | "retry_scheduled";

export type LifecycleState =
  | "DISCOVERED" | "NORMALIZED" | "FILTERED" | "SCORED" | "QUEUED" | "IN_PROGRESS" | "AUTHENTICATION_REQUIRED"
  | "HUMAN_VERIFICATION_REQUIRED" | "FORM_ANALYSIS" | "FORM_COMPLETION" | "REVIEW_REQUIRED" | "READY_TO_SUBMIT"
  | "SUBMITTED" | "VERIFIED" | "FAILED" | "RETRY_SCHEDULED" | "SKIPPED";

export interface Overview {
  discovered: number;
  eligible: number;
  verified: number;
  in_progress: number;
  awaiting_verification: number;
  failed: number;
  retry_scheduled: number;
  review_queue: number;
  dry_run_ready: number;
  avg_match_score: number | null;
  applications_last_24h: number;
  applications_per_hour: number;
  avg_application_s: number | null;
  application_samples: number;
  total_usd: number;
  total_tokens: number;
  usd_per_verified: number | null;
  agent_alive: boolean;
  uptime_s: number | null;
  daily: Array<{ day: string } & Record<string, number | string>>;
  live_submissions: boolean;
  mode: string;
  activity: string;
  discover_pending?: boolean;
  last_discovery?: number | null;
  budget_usd: number;
  today_usd: number;
}

export interface JobRow {
  id: string;
  company: string;
  title: string;
  location: string | null;
  remote: number | null;
  score: number | null;
  posted_at: string | null;
  discovered_at: string | null;
  status: JobStatus;
  lifecycle: LifecycleState | null;
  ats: string | null;
  apply_url: string | null;
  url: string | null;
  retry_count: number | null;
  source: string;
  cancelling?: boolean; // being filled, and cancelled: it stops before Submit
  season?: string | null;
  workplace?: string | null;
  compensation?: string | null;
  last_seen_at?: string | null;
  updated_at?: string | null;
  closed_at?: string | null;
  matched: string[];
  missing: string[];
  rejections: string[];
  priority: boolean;
  kind?: string | null;
  source_confidence?: string | null;
  conflicts?: string[];
  uncertain?: string[];
  related?: string[];
  eligibility?: "eligible" | "uncertain" | "ineligible" | null;
}

export interface Page<T> {
  total: number;
  offset?: number;
  limit?: number;
  items: T[];
  facets?: { status: Record<string, number>; ats: Record<string, number>; season?: Record<string, number> };
  search?: SearchScope;
}

/** What a search matched beyond the current filters (GET /api/explorer with q). */
export interface SearchScope {
  terms: string[];
  matched: number;
  hidden: number;
  by_status: Record<string, number>;
  employers: Array<{ name: string; ats: string; token: string; enabled: number; last_success_at: string | null;
    last_attempt_at: string | null; failures: number | null; last_error: string | null; internships: number | null;
    next_sync_at: string | null }>;
  companies?: Array<{ name: string; status: string; open: number; last_verified_at: string | null; careers_url: string;
    university_url: string; limitations: string; platform: string }>;
}

/** Is discovery current? From GET /api/discovery. */
export interface Discovery {
  interval_minutes: number;
  last_success: number | null;
  last_run: { ok: boolean; finished: number; seconds: number; new: number; boards: number; board_errors: number;
              errors: number; fetched: number; expired: number; changed: number } | null;
  progress: { running: boolean; phase: string; done: number; total: number; new: number; started: number } | null;
  pending: boolean;
  mode: string;
  directory: { employers: number; failing: number; disabled: number; with_internships: number; never_read: number;
               by_ats: Record<string, number> };
  community: { enabled: boolean; last_read: number | null; error: string | null;
               stats: { listings: number; boards: number; postings: number; unresolved: number } | null };
  new_since?: number;
}

export interface Employer {
  id: number; name: string; ats: string; token: string; origin: string | null; enabled: number;
  last_success_at: string | null; last_attempt_at: string | null; next_sync_at: string | null; failures: number | null;
  last_error: string | null; postings: number | null; internships: number | null;
}

export interface Explain {
  components: Array<{ name: string; points: number; max: number }>;
  matched: string[];
  missing: string[];
  closest_experience: string | null;
  interest: string | null;
  location: string | null;
  rejections: string[];
  priority: boolean;
  notes: string[];
  version?: string;
  eligibility?: "eligible" | "uncertain" | "ineligible" | null;
  uncertain?: string[];
  conflicts?: string[];
  related?: string[];
  preferred_have?: string[];
  confidence?: number | null;
}

export interface CompanyRow {
  name: string; domain: string; industry: string; disciplines: string[]; tier: string; careers_url: string;
  university_url: string; platform: string; open: number; newest: string | null;
  status: "monitored" | "verified_none" | "unavailable" | "pending" | "unsupported" | "supplemental";
  last_verified_at: string | null; limitations: string;
}

export interface CompaniesPage {
  total: number; items: CompanyRow[]; as_of: string;
  facets: { status: Record<string, number>; industry: Record<string, number> };
}

export interface Transition {
  id: number;
  ts: string;
  job_id: string;
  application_id: number | null;
  kind: "status" | "checkpoint";
  from_status: string | null;
  to_status: string | null;
  from_state: string | null;
  to_state: string;
  actor: string | null;
  reason: string | null;
}

export interface ApplicationView {
  id: number;
  job_id: string;
  status: string;
  started_at: string;
  finished_at: string | null;
  attempt: number;
  ats: string;
  confirmation: string | null;
  error: string | null;
  dry_run: boolean;
  checkpoint: string | null;
  answers: Record<string, unknown>;
  answer_sources?: Record<string, string>;
  duration_s: number | null;
  fields_completed: number;
  screenshot_urls: string[];
  receipt_url: string | null;
  evidence?: SubmitEvidence;
}

export interface AnswerConfidence {
  question: string;
  level: "high" | "medium" | "low" | "not_scored";
  score: number | null;
  reasons: string[];
  required: boolean;
  /** What enforce mode does with it: fill, mark "Check this", ask you, or leave blank. */
  action: "fill" | "check" | "ask" | "blank";
}

/** Auto Submit's record for one attempt: who authorized it, the pre-submit checks, and what confirmed it. */
export interface SubmitEvidence {
  /** How sure InternPilot was of each answer. `level` ranks answers; the score is never shown as a percentage. */
  confidence?: { mode: "shadow" | "auto" | "enforce"; answers: AnswerConfidence[] };
  authorization?: { batch_id: string; source: string; authorized_at: string };
  posting?: { ok?: boolean; role_on_page?: boolean; company_on_page?: boolean; same_site?: boolean; url?: string };
  checks?: { at: string; passed: boolean; problems: { kind: string; message: string }[] };
  verification?: { verdict: "confirmed" | "uncertain"; kinds: string[]; message?: string; confirmation?: string | null; url?: string; at?: string };
}

export interface Question {
  id: number;
  job_id: string;
  question: string;
  field_type: string;
  options: string[];
  reason: string;
  answer: string | null;
  status: string;
}

export interface Usage {
  calls: number;
  usd: number;
  input_tokens: number;
  output_tokens: number;
  cached: number;
  by_purpose: Record<string, { calls: number; usd: number }>;
}

export interface Job {
  id: string;
  company: string;
  title: string;
  location: string;
  description: string;
  apply_url: string;
  url: string;
  posted_at: string | null;
  discovered_at: string;
  ats: string;
  status: JobStatus;
  score: number | null;
  explanation: string;
  lifecycle: LifecycleState | "";
  retry_count: number;
  cancelling?: boolean;
  next_attempt_at: string | null;
  flags: string[];
  source: string;
  season: string;
  workplace: string;
  compensation: string;
  last_seen_at: string | null;
  updated_at: string | null;
  closed_at: string | null;
}

export interface JobDetail {
  job: Job;
  explain: Explain;
  applications: ApplicationView[];
  transitions: Transition[];
  questions: Question[];
  usage: Usage;
  application?: ApplicationView;
  application_transitions?: Transition[];
  emails?: MailEmail[];
  stop?: StopReason;
}

export interface PipelineData {
  states: Array<{ state: LifecycleState; count: number; checkpoint: boolean }>;
  edges: Array<{ from_state: string; to_state: string; n: number }>;
  status_map: Record<string, LifecycleState>;
}

export interface AppRow {
  workplace?: string | null;
  location?: string | null;
  remote?: number | boolean | null;
  id: number;
  job_id: string;
  status: string;
  started_at: string;
  finished_at: string | null;
  attempt: number;
  ats: string;
  error: string | null;
  dry_run: number | boolean;
  checkpoint: string | null;
  company: string | null;
  title: string | null;
  lifecycle: string | null;
  score: number | null;
  duration_s: number | null;
  job_status?: string | null;
  cancelling?: boolean;
  confirmation?: string | null;
  email?: { id: number; kind: MailKind; subject: string | null; received_at: string; match: string } | null;
}

/** Why an application stopped, in the student's words (server: internpilot/dashboard/stops.py). `need` is empty
 * when nothing waits on the person. */
export interface StopReason {
  kind: string;
  title: string;
  why: string;
  need: string;
  next: string;
}

export interface AttentionJob {
  id: string;
  company: string;
  title: string;
  status: JobStatus;
  lifecycle: string | null;
  apply_url: string | null;
  score: number | null;
  retry_count: number | null;
  next_attempt_at: string | null;
  ats: string | null;
  last_application?: ApplicationView | null;
  code_email?: MailEmail | null;
  stop?: StopReason;
}

export interface QuestionGroup {
  job_id: string;
  company: string;
  title: string;
  status: JobStatus;
  questions: Array<{ id: number; question: string; field_type: string; options: string[]; reason: string; sensitive: boolean; suggestion?: string;
    /** reason "check": the answer InternPilot has, and why it wants you to look at it. */
    proposed?: string; why?: string[] }>;
  /** Answers InternPilot wrote from verified facts for this application (labelled as written by AI). */
  written?: Array<{ id: number; question: string; answer: string; source: "ai" }>;
  /** Every open question waits on the AI writer (an outage): nothing for the person to do. */
  waiting_on_writer?: boolean;
  stop?: StopReason;
}

export interface Attention {
  authentication: AttentionJob[];
  verification: AttentionJob[];
  questions: QuestionGroup[];
  uncertain: AttentionJob[];
  failed: AttentionJob[];
  retries: AttentionJob[];
  emails?: MailEmail[];
  /** false: only checks, sign-ins and unconfirmed submissions wait here. Absent on servers before decision 083. */
  asks?: boolean;
  counts: Record<string, number>;
}

export type MailKind = "confirmation" | "interview" | "recruiter_response" | "assessment" | "rejection" | "status_update"
  | "needs_attention";

/** An employer email InternPilot read (read-only) from Outlook and linked to an application. */
export interface MailEmail {
  id: number;
  received_at: string;
  sender_name: string | null;
  sender_address: string | null;
  subject: string | null;
  snippet: string | null;
  kind: MailKind;
  code: string | null;
  classified_by: "rules" | "llm" | "default";
  company: string | null;
  job_id: string | null;
  application_id: number | null;
  match: "exact" | "company" | "ambiguous" | "none";
  action: string | null;
  web_link: string | null;
  title: string | null;
  job_status: string | null;
  job_company: string | null;
  dismissed: number;
}

export interface EventRow {
  id: number;
  ts: string;
  level: string;
  agent: string;
  job_id: string | null;
  message: string;
}

export interface Analytics {
  applications_over_time: Array<{ day: string } & Record<string, number | string>>;
  by_role: Array<{ role: string; count: number }>;
  by_company: Array<{ company: string; count: number }>;
  score_distribution: Array<{ bin: string; eligible: number; ineligible: number }>;
  outcomes: Array<{ status: string; count: number }>;
  completion_times: Array<{ bin: string; count: number }>;
  spend_over_time: Array<{ day: string; usd: number; calls: number; input: number; output: number }>;
  tokens_by_model: Array<{ model: string; calls: number; input_tokens: number; output_tokens: number; usd: number }>;
  cache: { hit_rate: number; by_purpose: Array<{ purpose: string; calls: number; usd: number; cache_hits: number }> };
  by_platform: Array<{ platform: string; attempts: number; ok: number; needs_you: number; failed: number; avg_s: number | null; success_rate: number | null }>;
  concurrency_benchmarks: Array<{ run: string; label: string; jobs: number; wall_s: number; apps_per_hour: number; peak_rss_mb: number }>;
}

export interface ConfigView {
  settings: Record<string, Record<string, unknown>>;
  readonly: { llm_provider: string; dashboard_host: string; config_path: string | null; forced: Record<string, unknown> };
  live: boolean;
  live_gate: string[];
  live_phrase: string;
}

export interface Language { name: string; proficiency: string }
export interface Personal {
  first_name: string; middle_name: string; last_name: string; preferred_name: string; email: string; phone: string;
  current_location: string; links: Record<string, string>; languages: Language[];
  address: { street: string; city: string; state: string; state_abbr: string; zip: string; country: string };
}
export interface Education {
  school: string; degree: string; major: string; minor: string; concentration: string; start: string; end: string;
  grad_month: string; grad_year: number | null; status: string; standing: string; gpa: string | null; gpa_scale: string;
  gpa_status: string; current: boolean; honors: string[]; notes: string[]; coursework: string[];
}
export interface Experience {
  title: string; company: string; employment_type: string; location: string; start: string; end: string; current: boolean;
  bullets: string[]; reason_for_leaving: string;
}
export interface Project { name: string; tech: string[]; dates: string; url: string; bullets: string[]; source: string }
export interface WorkAuth {
  authorized_us: boolean | null; us_citizen: boolean | null; status: string; countries: string[];
  needs_sponsorship: boolean | null; needs_sponsorship_future: boolean | null; has_clearance: boolean | null;
  clearance_level: string; willing_to_relocate: boolean | null; over_18: boolean | null;
  willing_to_obtain_clearance: boolean | null; willing_onsite: boolean | null;
}
export interface Preferences {
  start_date: string; end_date: string; duration: string; hear_about: string; degree_level: string; target_terms: string[];
  roles: string[]; titles: string[]; industries: string[]; companies: string[]; excluded_companies: string[];
  locations: string[]; workplace: string[]; compensation: string; travel: string; schedule: string;
}
export interface Writing { voice: string; tone: string; avoid: string[]; samples: string[]; max_words: number | null }
export interface ProfileDoc {
  personal: Personal; work_authorization: WorkAuth; education: Education[]; experience: Experience[];
  projects: Project[]; skills: Record<string, string[]>; certifications: string[]; achievements: string[];
  interests: string[]; summary: string; preferences: Preferences; writing: Writing;
  referrals?: Referral[];
  answers: Array<{ q: string; a: string }>;
}
export interface Referral { company: string; name: string; email?: string; relationship?: string }
export type SelfIdPolicy = "answer" | "decline" | "ask";
export interface SelfIdItem { value: string | boolean | null; policy: SelfIdPolicy }
export interface CheckItem { id: string; section: string; label: string; done: boolean; hint: string }
export type OpenQuestion = QuestionGroup["questions"][number] & {
  applications: number; companies: string[];
  category: string; scope: string;
}
export interface Completeness {
  score: number; ready: boolean; required: CheckItem[]; recommended: CheckItem[]; missing_required: CheckItem[];
  voluntary: Array<{ id: string; status: string }>; recurring_questions: OpenQuestion[];
}
export interface ResumeVersion {
  id: number; filename: string; bytes: number; uploaded_at: string; active: number; sha256: string;
  extracted_at: string | null; extract_model: string | null; extract_error: string | null;
}
export interface SavedAnswer {
  key: string; question: string; normalized: string; answer: string; category: string; scope: string; company: string;
  reusable: boolean; sensitive: boolean; enabled: boolean; source: string; verified_at: string | null;
  expires_at: string | null;
}
export interface StatedFact { topic: string; text: string; source: string }
export interface Profile {
  profile: ProfileDoc;
  editable: string[];
  self_id: Partial<Record<string, SelfIdItem>>;
  facts: StatedFact[];
  encrypted: boolean;
  resume: {
    exists: boolean; name: string; bytes: number; modified: number | null; sha256?: string | null;
    check?: { readable: boolean; checked: number; missing: Array<{ kind: string; item: string }> } | null;
  };
  resumes: ResumeVersion[];
  completeness: Completeness;
  rescore_pending: boolean;
  kb: Array<{ qkey: string; question: string; answer: string; source: string; updated_at: string }>;
  invalidated?: Record<string, number | boolean>;
  uploaded?: number;
}
export interface ResumeReview {
  id: number; model: string | null; error: string | null;
  sections: Record<string, { current: unknown; proposed: unknown; changed: boolean }>;
}

export interface ApplyResult {
  auto_submit?: boolean;
  batch_id?: string | null;
  count: number;
  already_queued: number;
  excluded: Record<string, number>;
  live: boolean;
  mode: string;
  agent_alive: boolean;
  started?: string | null;
  profile_missing?: Array<{ id: string; label: string; section: string }>;
}

/** What Cancel did, by job id. `too_late`: Submit had already been clicked, so nothing was changed. */
export interface CancelResult {
  cancelled: string[];
  stopping: string[];
  too_late: string[];
  not_active: string[];
}

export interface Batch {
  total: number;
  done: number;
  active: number;
  submitted: number;
  filled: number;
  needs_you: number;
  failed: number;
  cancelled?: number;
  cancelling?: number; // of `active`: stopping before Submit
  other: number;
  live: boolean;
  mode: string;
  agent_alive: boolean;
  started?: string | null;
}
