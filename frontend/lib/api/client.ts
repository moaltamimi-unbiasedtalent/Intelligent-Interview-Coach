import type { PracticeAdmission, PracticeSnapshot, PracticeOperation } from "./types";
import { readAgentStream, type AgentStreamCallbacks } from "./agentStream";
import { config } from "../config";
import { ApiError, apiErrorFromBody, parseRetryAfter, unreachableError } from "./errors";
import {
  isAdminReport, isReportRegistry, isPreviewResult, isSavedList, isSavedReport, isValidateResult, definitionQuery,
  type BuilderDefinition, type ExportFormat, type PreviewResult, type ReportFamily, type ReportRegistry, type SavedList, type SavedReport, type ValidateResult,
} from "@/lib/admin/reportBuilder";
import { runWithRetry } from "./retry";
import {
  checked as checkedShape, isStatusOf, isStepUpStateLike, isTransfer, isTransferList, isTransferPreview, isTransferState, isWorkspaceRef, malformedResponse,
} from "../workspaces/transferGuard";
import { assertCcDefinitions, assertCcSection } from "../admin/commandCenterGuard";
import type { CommandCenterSectionPath } from "../admin/commandCenterSections";
import type {
  AIActivation,
  AdminReport,
  FlagsOverview,
  CapabilityReadiness,
  SpeechConfig,
  SpeechConfigPatch,
  SpeechOverview,
  FlagState,
  PauseOverview,
  PauseState,
  AIApproval,
  AICatalogue,
  AICodeDefined,
  AIConfigInput,
  AIEnvironments,
  AIEvaluation,
  AIOverview,
  AIRuntime,
  AIVersionDetail,
  AIVersionSummary,
  AdminAuditEvent,
  AdminAlert, AlertPage, AuditFilters, AuditPage, Incident, IncidentDetail, IncidentPage, RoleChangePage, RoleChangeRequest, SecurityEventPage, SecuritySummary, StepUpState,
  AdminCommandCenter,
  AdminPage,
  AdminAssignee,
  BillingApproval,
  BillingCustomer,
  BillingInvoice,
  BillingOverview,
  BillingPayment,
  BillingPriceInput,
  BillingRefund,
  JobDetail,
  LegalOverview,
  LegalVersionRow,
  PreparationCoverage,
  PrivacyQuery,
  PrivacyRequestDetail,
  PrivacyRequestRow,
  KnowledgeActiveItem,
  KnowledgeMeta,
  KnowledgeReadiness,
  KnowledgeRetrievalResult,
  KnowledgeQuery,
  KnowledgeRow,
  KnowledgeSourceDetail,
  KnowledgeVersionDetail,
  JobDiagnostics,
  JobQuery,
  JobRow,
  JobTypeInfo,
  IntegrationDetail,
  IntegrationRow,
  IntegrationTestResult,
  BillingProviderReadiness,
  BillingOpsPage,
  BillingOpsOverview,
  BillingOpsReconciliation,
  BillingOpsEventDetail,
  BillingRecoveryResult,
  EmailDeliveryStatus,
  EmailTestResult,
  AssignablePlan,
  PlanDetail,
  PlanVersionRow,
  PlanMatrix,
  PlanComparison,
  PlanSubjectState,
  PlanVersionAssignments,
  PlanExplanation,
  PlanAssignmentPreview,
  AdminProviders,
  AdminTicketDetail,
  AdminTicketQuery,
  AdminTicketSummary,
  AdminInvitationIssued,
  AdminInvitationPage,
  AdminInvitationRow,
  AdminUserDetail,
  AdminUserQuery,
  AdminUserActionBody,
  AdminUserActionName,
  BulkUserActionName,
  AdminUserActionResult,
  AdminUserSummary,
  AdminWorkspaceDetail,
  AdminWorkspaceSummary,
} from "../admin/types";
import type {
  ActiveSessionsResponse,
  PlanResponse,
  CheckoutAvailability,
  BillingSummaryView,
  CheckoutCreated,
  CheckoutStatusView,
  LegalStatus,
  PrivacyRequestList,
  PrivacyRequestView,
  SupportCreateRequest,
  SupportTicketDetail,
  SupportTicketList,
  SupportTicketSummary,
  CapabilitiesResponse,
  SpeechCapabilitiesResponse,
  CompanyIntelligenceRequest,
  CompanyIntelligenceReport,
  Opportunity,
  OpportunityOverview,
  OpportunityListResponse,
  OpportunityCreateRequest,
  OpportunityUpdateRequest,
  CareerChatRequest,
  CareerChatResponse,
  CreateInterviewRequest,
  ReportResponse,
  GapAnalysisRequest,
  GapAnalysisResult,
  HealthResponse,
  InterviewListResponse,
  InterviewDetailResponse,
  ModelProfilesResponse,
  UsageQuotasResponse,
  PackAvailability,
  PackDetail,
  PackGenerationResponse,
  PackListResponse,
  AnalyticsOverviewResponse,
  AnalyticsCompareResponse,
  ProgressResponse,
  EvaluationRunResponse,
  InterviewQuestionSet,
  InterviewStateResponse,
  JobAnalysisRequest,
  RealtimeSessionRequest,
  RealtimeSessionResponse,
  RealtimeStatusResponse,
  AgentContinueRequest,
  AgentRunDeleteResponse,
  RecentRunsResponse,
  AgentRunRequest,
  AgentRunResponse,
  HumanDecisionRequest,
  InterviewOptionsResponse,
  FeedbackCreateRequest,
  FeedbackResponse,
  FeedbackSurface,
  InvitationPreview,
  MyWorkspaces,
  ShareGrantOut,
  SharedResourceView,
  WorkspaceDetail,
  WorkspaceSummary,
  KnowledgeSnapshotResponse,
  KnowledgeSourcesResponse,
  KnowledgeDiagnosticsResponse,
  MemoryCategory,
  MemoryCreateRequest,
  MemoryDeleteResponse,
  MemoryListResponse,
  MemoryPreviewResponse,
  MemoryResponse,
  MemoryUpdateRequest,
  PreparationPlan,
  PreparationPlanRequest,
  QuestionsRequest,
  RoleRequirements,
  ToolResultResponse,
  AccountResponse,
  AuthMessageResponse,
  LoginRequest,
  RegisterRequest,
  PremiumStatusResponse,
  PreferencesRequest,
  DocumentSummary,
  DocumentDetail,
  ClaimOut,
  StoryOut,
  StoryAnswerSource,
  StorySearchRequest,
  StorySuggestion,
} from "./types";

const REQUEST_ID_HEADER = "x-request-id";
const RETRY_AFTER_HEADER = "retry-after";

interface RequestOptions {
  signal?: AbortSignal;
}

/** True unless the browser explicitly reports the device offline (SSR: assume online). */
function browserIsOnline(): boolean {
  return typeof navigator === "undefined" ? true : navigator.onLine;
}

function authHeaders(): Record<string, string> {
  // Transitional local-dev identity only (see lib/config.ts). Sent ONLY in dev, and
  // ignored by the backend in production (where a real session cookie is required).
  // A valid session cookie always takes precedence over this header server-side.
  return config.devUserSubject ? { "X-User-Subject": config.devUserSubject } : {};
}

/** Multipart upload helper (P4): sends FormData with the session cookie; no JSON body. */
async function upload<T>(path: string, form: FormData): Promise<T> {
  // Uploads are writes (POST multipart): NEVER auto-retried, so a document is never
  // ingested twice by transport-level resilience.
  let res: Response;
  try {
    res = await fetch(`${config.apiBaseUrl}${path}`, {
      method: "POST",
      credentials: "include",
      headers: { Accept: "application/json", ...authHeaders() }, // no Content-Type: browser sets the boundary
      body: form,
    });
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw unreachableError(browserIsOnline());
  }
  const requestId = res.headers.get(REQUEST_ID_HEADER);
  const isJson = res.headers.get("content-type")?.includes("application/json");
  const payload = isJson ? await res.json().catch(() => undefined) : undefined;
  if (!res.ok) {
    throw apiErrorFromBody(res.status, payload, requestId, parseRetryAfter(res.headers.get(RETRY_AFTER_HEADER)));
  }
  return payload as T;
}

async function request<T>(
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  { body, signal, headers }: { body?: unknown; signal?: AbortSignal; headers?: Record<string, string> } = {},
): Promise<T> {
  const url = `${config.apiBaseUrl}${path}`;

  // One network attempt. Wrapped by runWithRetry, which re-sends ONLY safe/idempotent
  // methods (GET/HEAD) on transient failures — never writes, so career chat, agent
  // messages, Practice answers, handoffs and memory mutations can't execute twice.
  const attempt = async (): Promise<T> => {
    let res: Response;
    try {
      res = await fetch(url, {
        method,
        // Send the session cookie with every request (the trusted production identity).
        // CORS on the backend allows credentials for the configured frontend origin.
        credentials: "include",
        headers: {
          Accept: "application/json",
          ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
          ...authHeaders(),
          ...(headers ?? {}),
        },
        body: body !== undefined ? JSON.stringify(body) : undefined,
        signal,
      });
    } catch (cause) {
      if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
      // fetch() rejected: the response never arrived. Classify truthfully — offline vs an
      // Ask4Mo/backend/CORS problem — instead of blaming the candidate's connection.
      throw unreachableError(browserIsOnline());
    }

    const requestId = res.headers.get(REQUEST_ID_HEADER);
    const isJson = res.headers.get("content-type")?.includes("application/json");
    const payload = isJson ? await res.json().catch(() => undefined) : undefined;

    if (!res.ok) {
      throw apiErrorFromBody(
        res.status, payload, requestId, parseRetryAfter(res.headers.get(RETRY_AFTER_HEADER)));
    }
    return payload as T;
  };

  return runWithRetry(method, attempt, { signal });
}

/** Query string from defined, non-empty values only (admin list filters). */
function qs(params: Record<string, unknown>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") sp.set(k, String(v));
  }
  const text = sp.toString();
  return text ? `?${text}` : "";
}


/** A successful response with the wrong shape is an explicit error, never a crash and never a silent empty success (the Admin error state renders it). */
function malformed(what: string): ApiError {
  return new ApiError({ kind: "unknown", status: null, code: "malformed_response", message: `The ${what} response was not in the expected form.` });
}

async function checked<T>(what: string, p: Promise<unknown>, guard: (v: unknown) => v is T): Promise<T> {
  const v = await p;
  if (!guard(v)) throw malformed(what);
  return v;
}

/** A binary download (report export). POST, never retried. A non-2xx response never yields a file; a 2xx without the expected content type is refused too. */
async function download(path: string, body: unknown, expectedType: string): Promise<{ blob: Blob; filename: string | null; rows: number | null }> {
  let res: Response;
  try {
    res = await fetch(`${config.apiBaseUrl}${path}`, {
      method: "POST", credentials: "include",
      headers: { Accept: expectedType, "Content-Type": "application/json", ...authHeaders() },
      body: JSON.stringify(body),
    });
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
    throw unreachableError(browserIsOnline());
  }
  if (!res.ok) {
    const isJson = res.headers.get("content-type")?.includes("application/json");
    const payload = isJson ? await res.json().catch(() => undefined) : undefined;
    throw apiErrorFromBody(res.status, payload, res.headers.get(REQUEST_ID_HEADER), parseRetryAfter(res.headers.get(RETRY_AFTER_HEADER)));
  }
  if (!(res.headers.get("content-type") ?? "").toLowerCase().startsWith(expectedType)) throw malformed("export");
  const blob = await res.blob();
  const disp = res.headers.get("content-disposition") ?? "";
  const m = /filename="([A-Za-z0-9._-]{1,120})"/.exec(disp);
  const rows = Number(res.headers.get("x-export-rows"));
  return { blob, filename: m ? m[1] : null, rows: Number.isInteger(rows) && res.headers.get("x-export-rows") !== null ? rows : null };
}

const EXPORT_TYPES: Record<ExportFormat, string> = { csv: "text/csv", json: "application/json", pdf: "application/pdf" };

/** 03E2: the governed report builder, one family per existing read permission (standard, commercial). */
function reportBuilder(family: ReportFamily) {
  const base = family === "commercial" ? "/admin/report-builder/commercial" : "/admin/report-builder";
  return {
    registry: (opts?: RequestOptions) => checked<ReportRegistry>("report registry", request<unknown>("GET", `${base}/registry`, opts), isReportRegistry),
    validate: (d: BuilderDefinition, opts?: RequestOptions) => checked<ValidateResult>("validation", request<unknown>("GET", `${base}/validate${definitionQuery(d)}`, opts), isValidateResult),
    preview: (d: BuilderDefinition, opts?: RequestOptions) => checked<PreviewResult>("preview", request<unknown>("GET", `${base}/preview${definitionQuery(d)}`, opts), isPreviewResult),
    saved: (opts?: RequestOptions) => checked<SavedList>("saved reports", request<unknown>("GET", `${base}/saved`, opts), isSavedList),
    savedPreview: (id: number, opts?: RequestOptions) => checked<PreviewResult>("preview", request<unknown>("GET", `${base}/saved/${id}/preview`, opts), isPreviewResult),
    create: (body: { name: string; definition: BuilderDefinition; shared: boolean }, opts?: RequestOptions) =>
      checked<SavedReport>("saved report", request<unknown>("POST", `${base}/saved`, { body, ...opts }), isSavedReport),
    update: (id: number, body: { name: string; definition: BuilderDefinition; shared: boolean; expected_revision: number }, opts?: RequestOptions) =>
      checked<SavedReport>("saved report", request<unknown>("PUT", `${base}/saved/${id}`, { body, ...opts }), isSavedReport),
    remove: (id: number, expectedRevision: number, opts?: RequestOptions) =>
      request<void>("DELETE", `${base}/saved/${id}?expected_revision=${expectedRevision}`, opts),
    /** The file is returned only on a 2xx. A refused export or a 503 (audit could not be written) throws and yields no file. */
    exportReport: (format: ExportFormat, definition: BuilderDefinition) => download(`${base}/export`, { format, definition }, EXPORT_TYPES[format]),
  };
}

/** Typed FastAPI client. Add new typed methods here rather than calling fetch ad hoc. */
export const api = {
  health: (opts?: RequestOptions) => request<HealthResponse>("GET", "/health", opts),
  capabilities: (opts?: RequestOptions) =>
    request<CapabilitiesResponse>("GET", "/capabilities", opts),
  speechCapabilities: (opts?: RequestOptions) =>
    request<SpeechCapabilitiesResponse>("GET", "/speech/capabilities", opts),

  career: {
    chat: (body: CareerChatRequest, opts?: RequestOptions) =>
      request<CareerChatResponse>("POST", "/career/chat", { body, ...opts }),
    jobAnalysis: (body: JobAnalysisRequest, opts?: RequestOptions) =>
      request<ToolResultResponse<RoleRequirements>>("POST", "/career/job-analysis", { body, ...opts }),
    gapAnalysis: (body: GapAnalysisRequest, opts?: RequestOptions) =>
      request<ToolResultResponse<GapAnalysisResult>>("POST", "/career/gap-analysis", { body, ...opts }),
    preparationPlan: (body: PreparationPlanRequest, opts?: RequestOptions) =>
      request<ToolResultResponse<PreparationPlan>>("POST", "/career/preparation-plan", { body, ...opts }),
    questions: (body: QuestionsRequest, opts?: RequestOptions) =>
      request<ToolResultResponse<InterviewQuestionSet>>("POST", "/career/questions", { body, ...opts }),
  },

  interviews: {
    discover: (opportunityId?: number | null, opts?: RequestOptions) =>
      request<PracticeSnapshot>("GET", "/interviews/creation-attempts" +
        (opportunityId == null ? "" : "?opportunity_id=" + opportunityId), { signal: opts?.signal }),
    admit: (body: PracticeAdmission, opts?: RequestOptions) =>
      request<PracticeOperation>("POST", "/interviews/creation-attempts", { body, signal: opts?.signal }),
    checkAttempt: (id: string, opts?: RequestOptions) =>
      request<PracticeOperation>("GET", "/interviews/creation-attempts/" + encodeURIComponent(id), { signal: opts?.signal }),
    retireAttempt: (id: string, version: number, opts?: RequestOptions) =>
      request<PracticeOperation>("POST", "/interviews/creation-attempts/" + encodeURIComponent(id) + "/retire",
        { body: { version }, signal: opts?.signal }),
    // `idempotencyKey` (e.g. an agent handoff's run id) makes creation safe to retry:
    // the same key returns the same session without re-running generation.
    create: (body: CreateInterviewRequest, opts?: RequestOptions & { idempotencyKey?: string }) =>
      request<InterviewStateResponse>("POST", "/interviews", {
        body,
        signal: opts?.signal,
        headers: opts?.idempotencyKey ? { "Idempotency-Key": opts.idempotencyKey } : undefined,
      }),
    get: (sessionId: string, opts?: RequestOptions) =>
      request<InterviewStateResponse>("GET", `/interviews/${encodeURIComponent(sessionId)}`, opts),
    options: (opts?: RequestOptions) =>
      request<InterviewOptionsResponse>("GET", "/interviews/options", opts),
    listActive: (opts?: RequestOptions) =>
      request<ActiveSessionsResponse>("GET", "/interviews", opts),
    remove: (sessionId: string, opts?: RequestOptions) =>
      request<{ deleted: boolean }>("DELETE", `/interviews/${encodeURIComponent(sessionId)}`, opts),
    submitAnswer: (sessionId: string, answer: string, opts?: RequestOptions) =>
      request<InterviewStateResponse>("POST", `/interviews/${encodeURIComponent(sessionId)}/answers`, { body: { answer }, ...opts }),
    nextQuestion: (sessionId: string, opts?: RequestOptions) =>
      request<InterviewStateResponse>("POST", `/interviews/${encodeURIComponent(sessionId)}/next-question`, opts),
    complete: (sessionId: string, opts?: RequestOptions) =>
      request<InterviewStateResponse>("POST", `/interviews/${encodeURIComponent(sessionId)}/complete`, opts),
    recover: (sessionId: string, opts?: RequestOptions) =>
      request<InterviewStateResponse>("POST", `/interviews/${encodeURIComponent(sessionId)}/recover`, opts),
    report: (sessionId: string, opts?: RequestOptions) =>
      request<ReportResponse>("GET", `/interviews/${encodeURIComponent(sessionId)}/report`, opts),
    generateReport: (sessionId: string, opts?: RequestOptions) =>
      request<ReportResponse>("POST", `/interviews/${encodeURIComponent(sessionId)}/report`, opts),
    deepDive: {
      start: (sessionId: string, mode: string, opts?: RequestOptions) =>
        request<InterviewStateResponse>("POST", `/interviews/${encodeURIComponent(sessionId)}/deep-dive`, { body: { mode }, ...opts }),
      answer: (sessionId: string, answer: string, opts?: RequestOptions) =>
        request<InterviewStateResponse>("POST", `/interviews/${encodeURIComponent(sessionId)}/deep-dive/answers`, { body: { answer }, ...opts }),
      next: (sessionId: string, opts?: RequestOptions) =>
        request<InterviewStateResponse>("POST", `/interviews/${encodeURIComponent(sessionId)}/deep-dive/next`, opts),
      return: (sessionId: string, opts?: RequestOptions) =>
        request<InterviewStateResponse>("POST", `/interviews/${encodeURIComponent(sessionId)}/deep-dive/return`, opts),
    },
  },

  knowledge: {
    sources: (opts?: RequestOptions) =>
      request<KnowledgeSourcesResponse>("GET", "/knowledge/sources", opts),
    snapshot: (opts?: RequestOptions) =>
      request<KnowledgeSnapshotResponse>("GET", "/knowledge/snapshot", opts),
    diagnostics: (opts?: RequestOptions) =>
      request<KnowledgeDiagnosticsResponse>("GET", "/knowledge/diagnostics", opts),
  },

  progress: {
    get: (opts?: RequestOptions) =>
      request<ProgressResponse>("GET", "/progress", opts),
  },

  // Plan-aware model-profile metadata (W12.4D-P2-C). Read-only; `selector_active` is false until a reviewed release enables enforcement.
  modelProfiles: {
    get: (opts?: RequestOptions) => request<ModelProfilesResponse>("GET", "/model-profiles", opts),
  },

  preparationPacks: {
    availability: (opportunityId: number, opts?: RequestOptions) => request<PackAvailability>("GET", `/opportunities/${opportunityId}/packs/availability`, opts),
    list: (opportunityId: number, opts?: RequestOptions) => request<PackListResponse>("GET", `/opportunities/${opportunityId}/packs`, opts),
    generate: (opportunityId: number, idempotencyKey: string, opts?: RequestOptions) =>
      request<PackGenerationResponse>("POST", `/opportunities/${opportunityId}/packs`, { headers: { "Idempotency-Key": idempotencyKey }, ...opts }),
    get: (packId: number, opts?: RequestOptions) => request<PackDetail>("GET", `/preparation-packs/${packId}`, opts),
    remove: (packId: number, opts?: RequestOptions) => request<{ deleted: boolean }>("DELETE", `/preparation-packs/${packId}`, opts),
    downloadUrl: (packId: number, format: "json" | "md") => `${config.apiBaseUrl}/preparation-packs/${packId}/download?format=${format}`,
  },

  progressAnalytics: {
    get: (opportunityId?: number | null, opts?: RequestOptions) =>
      request<AnalyticsOverviewResponse>("GET", opportunityId ? `/progress/analytics?opportunity_id=${encodeURIComponent(String(opportunityId))}` : "/progress/analytics", opts),
    compare: (base: number, target: number, opts?: RequestOptions) =>
      request<AnalyticsCompareResponse>("GET", `/progress/analytics/compare?base=${encodeURIComponent(String(base))}&target=${encodeURIComponent(String(target))}`, opts),
  },

  usageQuotas: {
    get: (opts?: RequestOptions) => request<UsageQuotasResponse>("GET", "/usage-quotas", opts),
  },

  evaluation: {
    latest: (opts?: RequestOptions) =>
      request<EvaluationRunResponse>("GET", "/evaluation/latest", opts),
  },

  history: {
    list: (opts?: RequestOptions) =>
      request<InterviewListResponse>("GET", "/history/interviews", opts),
    get: (reportId: number | string, opts?: RequestOptions) =>
      request<InterviewDetailResponse>(
        "GET", `/history/interviews/${encodeURIComponent(String(reportId))}`, opts),
    // P10B-W9.8: owner delete of one completed interview (hard delete; writes are never auto-retried).
    remove: (reportId: number | string, opts?: RequestOptions) =>
      request<{ deleted: boolean }>(
        "DELETE", `/history/interviews/${encodeURIComponent(String(reportId))}`, opts),
  },

  // Agent Coach (Phase 9): the candidate-facing LangGraph agent. All owner-scoped;
  // continue keeps the SAME run/thread; resume answers a pending HITL decision.
  agent: {
    start: (body: AgentRunRequest, opts?: RequestOptions) =>
      request<AgentRunResponse>("POST", "/agent/run", { body, ...opts }),
    startStream: async (body: AgentRunRequest, callbacks: AgentStreamCallbacks, opts?: RequestOptions) => {
      let res: Response;
      try {
        res = await fetch(`${config.apiBaseUrl}/agent/run/stream`, {
          method: "POST", credentials: "include", signal: opts?.signal,
          headers: { Accept: "text/event-stream", "Content-Type": "application/json", ...authHeaders() },
          body: JSON.stringify(body),
        });
      } catch (cause) {
        if (cause instanceof DOMException && cause.name === "AbortError") throw cause;
        throw unreachableError(browserIsOnline());
      }
      // Only an explicit unsupported route BEFORE run creation permits fallback.
      // Never retry a write after a connection failure or an accepted stream.
      if ([404, 405, 501].includes(res.status)) return request<AgentRunResponse>("POST", "/agent/run", { body, ...opts });
      if (!res.ok) throw apiErrorFromBody(res.status, await res.json().catch(() => undefined), res.headers.get(REQUEST_ID_HEADER));
      return readAgentStream(res, callbacks);
    },
    reconnect: async (runId: string, callbacks: AgentStreamCallbacks, opts?: RequestOptions) => {
      const res = await fetch(`${config.apiBaseUrl}/agent/runs/${encodeURIComponent(runId)}/events`, {
        method: "GET", credentials: "include", signal: opts?.signal,
        headers: { Accept: "text/event-stream", ...authHeaders() },
      });
      if (!res.ok) throw apiErrorFromBody(res.status, await res.json().catch(() => undefined), res.headers.get(REQUEST_ID_HEADER));
      return readAgentStream(res, callbacks);
    },
    cancel: (runId: string) => request<{ run_id: string; status: string; settlement_pending: boolean }>(
      "POST", `/agent/runs/${encodeURIComponent(runId)}/cancel`),
    getRun: (runId: string, opts?: RequestOptions) =>
      request<AgentRunResponse>("GET", `/agent/runs/${encodeURIComponent(runId)}`, opts),
    continue: (runId: string, body: AgentContinueRequest, opts?: RequestOptions) =>
      request<AgentRunResponse>("POST", `/agent/runs/${encodeURIComponent(runId)}/messages`, { body, ...opts }),
    resume: (runId: string, body: HumanDecisionRequest, opts?: RequestOptions) =>
      request<AgentRunResponse>("POST", `/agent/runs/${encodeURIComponent(runId)}/resume`, { body, ...opts }),
    remove: (runId: string, opts?: RequestOptions) =>
      request<AgentRunDeleteResponse>("DELETE", `/agent/runs/${encodeURIComponent(runId)}`, opts),
    /** 04D (AC-18): the caller's OWN recent runs (owner-scoped, bounded, no content). The component validates the shape; this returns the body as received. */
    listRuns: (limit = 10, opts?: RequestOptions) =>
      request<RecentRunsResponse>("GET", `/agent/runs?limit=${encodeURIComponent(String(limit))}`, opts),
  },

  // Company Intelligence (P10B Wave 5). Directable company research; the server enforces
  // capability + operator pause + per-user cost, and resolves any selected JD owner-scoped.
  company: {
    research: (body: CompanyIntelligenceRequest, opts?: RequestOptions) =>
      request<CompanyIntelligenceReport>("POST", "/research/company", { body, ...opts }),
  },

  // Opportunities (P10B Wave 6). Owner-scoped candidate preparation contexts.
  opportunities: {
    list: (includeArchived = false, opts?: RequestOptions) =>
      request<OpportunityListResponse>(
        "GET", `/opportunities${includeArchived ? "?include_archived=true" : ""}`, opts),
    create: (body: OpportunityCreateRequest, opts?: RequestOptions) =>
      request<Opportunity>("POST", "/opportunities", { body, ...opts }),
    get: (id: number, opts?: RequestOptions) =>
      request<OpportunityOverview>("GET", `/opportunities/${id}`, opts),
    update: (id: number, body: OpportunityUpdateRequest, opts?: RequestOptions) =>
      request<Opportunity>("PATCH", `/opportunities/${id}`, { body, ...opts }),
    archive: (id: number, opts?: RequestOptions) =>
      request<Opportunity>("POST", `/opportunities/${id}/archive`, opts),
    remove: (id: number, opts?: RequestOptions) =>
      request<{ deleted: boolean }>("DELETE", `/opportunities/${id}`, opts),
  },

  // Long-term preparation memory (Phase 7). Writes are explicit/user-initiated.
  memory: {
    list: (params?: { category?: MemoryCategory }, opts?: RequestOptions) => {
      const query = params?.category ? `?category=${encodeURIComponent(params.category)}` : "";
      return request<MemoryListResponse>("GET", `/memory${query}`, opts);
    },
    create: (body: MemoryCreateRequest, opts?: RequestOptions) =>
      request<MemoryResponse>("POST", "/memory", { body, ...opts }),
    update: (id: number, body: MemoryUpdateRequest, opts?: RequestOptions) =>
      request<MemoryResponse>("PATCH", `/memory/${id}`, { body, ...opts }),
    remove: (id: number, opts?: RequestOptions) =>
      request<MemoryDeleteResponse>("DELETE", `/memory/${id}`, opts),
    preview: (targetRole?: string | null, opts?: RequestOptions) => {
      const query = targetRole ? `?target_role=${encodeURIComponent(targetRole)}` : "";
      return request<MemoryPreviewResponse>("GET", `/memory/preview${query}`, opts);
    },
  },

  // Candidate checkout (W12.4D-C). Plan code only; price, currency, provider and return URLs are server decisions.
  billing: {
    availability: (plan: string, opts?: RequestOptions) =>
      request<CheckoutAvailability>("GET", `/billing/checkout/availability?plan=${encodeURIComponent(plan)}`, opts),
    startCheckout: (plan: string, idempotencyKey: string, opts?: RequestOptions) =>
      request<CheckoutCreated>("POST", "/billing/checkout-sessions", { body: { plan }, headers: { "Idempotency-Key": idempotencyKey }, ...opts }),
    recordReturn: (checkoutId: string, outcome: "success" | "cancel", opts?: RequestOptions) =>
      request<CheckoutCreated>("POST", "/billing/checkout-returns", { body: { checkout_id: checkoutId, outcome }, ...opts }),
    status: (opts?: RequestOptions) => request<CheckoutStatusView>("GET", "/billing/checkout/status", opts),
    summary: (opts?: RequestOptions) => request<BillingSummaryView>("GET", "/billing/summary", opts),
  },

  // Accounts, authentication & session (Capstone P1/E1). The session lives in an
  // HttpOnly cookie sent automatically (credentials: "include"); no token in JS.
  auth: {
    /** The caller's own plan and entitlements (read-only). */
    plan: (opts?: RequestOptions) => request<PlanResponse>("GET", "/auth/plan", opts),
    register: (body: RegisterRequest, opts?: RequestOptions) =>
      request<AuthMessageResponse>("POST", "/auth/register", { body, ...opts }),
    login: (body: LoginRequest, opts?: RequestOptions) =>
      request<AuthMessageResponse>("POST", "/auth/login", { body, ...opts }),
    logout: (opts?: RequestOptions) =>
      request<AuthMessageResponse>("POST", "/auth/logout", opts),
    me: (opts?: RequestOptions) => request<AccountResponse>("GET", "/auth/me", opts),
    updatePreferences: (body: PreferencesRequest, opts?: RequestOptions) =>
      request<AccountResponse>("PATCH", "/auth/preferences", { body, ...opts }),
    onboarding: (body: { step?: number; complete?: boolean }, opts?: RequestOptions) =>
      request<AccountResponse>("POST", "/auth/onboarding", { body, ...opts }),
    verifyEmail: (token: string, opts?: RequestOptions) =>
      request<AuthMessageResponse>("POST", "/auth/verify-email", { body: { token }, ...opts }),
    resendVerification: (opts?: RequestOptions) =>
      request<AuthMessageResponse>("POST", "/auth/verify-email/resend", opts),
    forgotPassword: (email: string, opts?: RequestOptions) =>
      request<AuthMessageResponse>("POST", "/auth/forgot-password", { body: { email }, ...opts }),
    resetPassword: (token: string, password: string, opts?: RequestOptions) =>
      request<AuthMessageResponse>("POST", "/auth/reset-password", { body: { token, password }, ...opts }),
    premiumStatus: (opts?: RequestOptions) =>
      request<PremiumStatusResponse>("GET", "/auth/premium/status", opts),
    // Capstone P8: permanent, application-controlled account + data deletion (§14/§15).
    deleteAccount: (opts?: RequestOptions) =>
      request<AuthMessageResponse>("POST", "/auth/account/delete", opts),
  },

  // Private candidate documents, evidence & story bank (Capstone P4/E2/E3).
  documents: {
    list: (opts?: RequestOptions) => request<{ documents: DocumentSummary[] }>("GET", "/documents", opts),
    get: (id: number, opts?: RequestOptions) => request<DocumentDetail>("GET", `/documents/${id}`, opts),
    upload: (file: File, category: string, languageHint?: string) => {
      const form = new FormData();
      form.append("file", file);
      form.append("category", category);
      if (languageHint) form.append("language_hint", languageHint);
      return upload<DocumentDetail>("/documents", form);
    },
    replace: (id: number, file: File, languageHint?: string) => {
      const form = new FormData();
      form.append("file", file);
      if (languageHint) form.append("language_hint", languageHint);
      return upload<DocumentDetail>(`/documents/${id}/replace`, form);
    },
    reprocess: (id: number, opts?: RequestOptions) =>
      request<DocumentDetail>("POST", `/documents/${id}/reprocess`, opts),
    reviewClaim: (documentId: number, claimId: number, action: string, editedText?: string, opts?: RequestOptions) =>
      request<ClaimOut>("POST", `/documents/${documentId}/claims/${claimId}/review`, { body: { action, edited_text: editedText }, ...opts }),
    remove: (id: number, opts?: RequestOptions) => request<{ deleted: boolean }>("DELETE", `/documents/${id}`, opts),
    downloadUrl: (id: number) => `${config.apiBaseUrl}/documents/${id}/download`,
  },

  stories: {
    list: (opts?: RequestOptions) => request<{ stories: StoryOut[] }>("GET", "/stories", opts),
    get: (id: number, opts?: RequestOptions) => request<StoryOut>("GET", `/stories/${id}`, opts),
    create: (body: Partial<StoryOut> & { title: string; status?: string; claim_ids?: number[] }, opts?: RequestOptions) =>
      request<StoryOut>("POST", "/stories", { body, ...opts }),
    draft: (title: string, claimIds: number[], opts?: RequestOptions) =>
      request<StoryOut>("POST", "/stories/draft", { body: { title, claim_ids: claimIds }, ...opts }),
    update: (id: number, body: Partial<StoryOut>, opts?: RequestOptions) =>
      request<StoryOut>("PATCH", `/stories/${id}`, { body, ...opts }),
    remove: (id: number, opts?: RequestOptions) => request<{ deleted: boolean }>("DELETE", `/stories/${id}`, opts),
    // 04A. Search/suggest are POSTs on purpose: the words typed never appear in a URL or an access log.
    search: (body: StorySearchRequest, opts?: RequestOptions) => request<{ stories: StoryOut[] }>("POST", "/stories/search", { body, ...opts }),
    tags: (opts?: RequestOptions) => request<{ tags: string[] }>("GET", "/stories/tags", opts),
    answerSources: (opts?: RequestOptions) => request<{ sources: StoryAnswerSource[] }>("GET", "/stories/answer-sources", opts),
    suggest: (body: { terms: string[]; opportunity_id?: number; limit?: number }, opts?: RequestOptions) =>
      request<{ suggestions: StorySuggestion[] }>("POST", "/stories/suggest", { body, ...opts }),
    archive: (id: number, opts?: RequestOptions) => request<StoryOut>("POST", `/stories/${id}/archive`, opts),
    restore: (id: number, opts?: RequestOptions) => request<StoryOut>("POST", `/stories/${id}/restore`, opts),
    confirm: (id: number, opts?: RequestOptions) => request<StoryOut>("POST", `/stories/${id}/confirm`, opts),
    unconfirm: (id: number, opts?: RequestOptions) => request<StoryOut>("DELETE", `/stories/${id}/confirm`, opts),
    attachEvidence: (id: number, kind: "claim" | "answer", refId: number, opts?: RequestOptions) =>
      request<StoryOut>("POST", `/stories/${id}/evidence`, { body: { kind, ref_id: refId }, ...opts }),
    detachEvidence: (id: number, kind: "claim" | "answer", refId: number, opts?: RequestOptions) =>
      request<StoryOut>("DELETE", `/stories/${id}/evidence/${kind}/${refId}`, opts),
  },

  reports: {
    exportJsonUrl: (reportId: number) => `${config.apiBaseUrl}/reports/${reportId}/export.json`,
    exportMarkdownUrl: (reportId: number) => `${config.apiBaseUrl}/reports/${reportId}/export.md`,
  },

  // Candidate feedback (P5). Never modifies Agent behaviour — a human-reviewed signal.
  feedback: {
    submit: (body: FeedbackCreateRequest, opts?: RequestOptions) =>
      request<FeedbackResponse>("POST", "/feedback", { body, ...opts }),
    get: (surface: FeedbackSurface, targetId: string, opts?: RequestOptions) =>
      request<FeedbackResponse | null>(
        "GET",
        `/feedback?surface=${encodeURIComponent(surface)}&target_id=${encodeURIComponent(targetId)}`,
        opts,
      ),
    remove: (surface: FeedbackSurface, targetId: string, opts?: RequestOptions) =>
      request<{ deleted: boolean }>(
        "DELETE",
        `/feedback?surface=${encodeURIComponent(surface)}&target_id=${encodeURIComponent(targetId)}`,
        opts,
      ),
  },

  // Teams / Workspaces & explicit sharing (Capstone P6.5). Private-by-default: nothing
  // is shared unless the owner explicitly creates a VIEW share grant.
  workspaces: {
    list: (opts?: RequestOptions) => request<MyWorkspaces>("GET", "/workspaces", opts),
    create: (name: string, opts?: RequestOptions) =>
      request<WorkspaceSummary>("POST", "/workspaces", { body: { name }, ...opts }),
    get: (id: number, opts?: RequestOptions) => request<WorkspaceDetail>("GET", `/workspaces/${id}`, opts),
    rename: (id: number, name: string, opts?: RequestOptions) =>
      request<WorkspaceSummary>("PATCH", `/workspaces/${id}`, { body: { name }, ...opts }),
    invite: (id: number, email: string, role = "workspace_member", opts?: RequestOptions) =>
      request<{ invitation_id: number; status: string; expires_at: string; email_delivery: "submitted" | "not_submitted" }>(
        "POST", `/workspaces/${id}/invite`, { body: { email, role }, ...opts }),
    revokeInvitation: (id: number, invitationId: number, opts?: RequestOptions) =>
      request<{ status: string }>("POST", `/workspaces/${id}/invitations/${invitationId}/revoke`, opts),
    previewInvitation: (token: string, opts?: RequestOptions) =>
      request<InvitationPreview>("POST", "/workspaces/invitations/preview", { body: { token }, ...opts }),
    accept: (token: string, opts?: RequestOptions) =>
      request<WorkspaceSummary>("POST", "/workspaces/invitations/accept", { body: { token }, ...opts }),
    decline: (token: string, opts?: RequestOptions) =>
      request<{ status: string }>("POST", "/workspaces/invitations/decline", { body: { token }, ...opts }),
    acceptById: (invitationId: number, opts?: RequestOptions) =>
      request<WorkspaceSummary>("POST", `/workspaces/invitations/${invitationId}/accept`, opts),
    declineById: (invitationId: number, opts?: RequestOptions) =>
      request<{ status: string }>("POST", `/workspaces/invitations/${invitationId}/decline`, opts),
    leave: (id: number, opts?: RequestOptions) =>
      request<{ status: string }>("POST", `/workspaces/${id}/leave`, opts),
    removeMember: (id: number, targetUserId: number, opts?: RequestOptions) =>
      request<{ status: string }>("POST", `/workspaces/${id}/members/${targetUserId}/remove`, opts),
    setMemberRole: (id: number, targetUserId: number, role: string, opts?: RequestOptions) =>
      request<{ user_id: number; role: string; changed: boolean }>(
        "POST", `/workspaces/${id}/members/${targetUserId}/role`, { body: { role }, ...opts }),
    // Ownership transfer (04B completion): TWO steps. The owner proposes (after a fresh password confirmation); the bound, verified recipient accepts with the
    // one-time token from the notice. Every response is shape-checked at this boundary (a malformed 200 is an explicit error, never an empty "no transfer").
    transferStepUp: async (password: string, opts?: RequestOptions) =>
      checkedShape(await request<unknown>("POST", "/workspaces/transfers/step-up", { body: { password }, ...opts }), isStepUpStateLike),
    transferState: async (id: number, opts?: RequestOptions) =>
      checkedShape(await request<unknown>("GET", `/workspaces/${id}/transfer`, opts), isTransferState),
    proposeTransfer: async (id: number, newOwnerUserId: number, confirmName: string, formerOwnerRole: "workspace_admin" | "workspace_member", opts?: RequestOptions) =>
      checkedShape(await request<unknown>("POST", `/workspaces/${id}/transfer`,
        { body: { new_owner_user_id: newOwnerUserId, confirm_name: confirmName, former_owner_role: formerOwnerRole }, ...opts }), isTransfer),
    cancelTransfer: async (id: number, opts?: RequestOptions) => {
      const r = await request<unknown>("POST", `/workspaces/${id}/transfer/cancel`, opts);
      if (!isStatusOf(r, "cancelled")) throw malformedResponse();
      return { status: "cancelled" as const };
    },
    transfersMine: async (opts?: RequestOptions) =>
      checkedShape(await request<unknown>("GET", "/workspaces/transfers/mine", opts), isTransferList),
    previewTransfer: async (token: string, opts?: RequestOptions) =>
      checkedShape(await request<unknown>("POST", "/workspaces/transfers/preview", { body: { token }, ...opts }), isTransferPreview),
    acceptTransfer: async (token: string, opts?: RequestOptions) =>
      checkedShape(await request<unknown>("POST", "/workspaces/transfers/accept", { body: { token }, ...opts }), isWorkspaceRef),
    declineTransfer: async (transferId: number, opts?: RequestOptions) => {
      const r = await request<unknown>("POST", `/workspaces/transfers/${transferId}/decline`, opts);
      if (!isStatusOf(r, "declined")) throw malformedResponse();
      return { status: "declined" as const };
    },
    archive: (id: number, opts?: RequestOptions) =>
      request<WorkspaceSummary>("POST", `/workspaces/${id}/archive`, opts),
    restore: (id: number, opts?: RequestOptions) =>
      request<WorkspaceSummary>("POST", `/workspaces/${id}/restore`, opts),
    remove: (id: number, confirmName: string, opts?: RequestOptions) =>
      request<{ status: string }>("POST", `/workspaces/${id}/delete`, { body: { confirm_name: confirmName }, ...opts }),
    shares: (id: number, opts?: RequestOptions) =>
      request<{ shares: ShareGrantOut[] }>("GET", `/workspaces/${id}/shares`, opts),
  },

  shares: {
    mine: (opts?: RequestOptions) => request<{ shares: ShareGrantOut[] }>("GET", "/shares/mine", opts),
    withMe: (opts?: RequestOptions) => request<{ shares: ShareGrantOut[] }>("GET", "/shares/with-me", opts),
    // `consent: true` is the explicit acknowledgement that every member of the workspace can view the item.
    create: (workspaceId: number, resourceType: string, resourceId: string, consent: boolean,
      opts?: RequestOptions & { expectedReportGeneration?: string }) => {
      const { expectedReportGeneration, ...requestOptions } = opts ?? {};
      return request<{ share_id: number; status: string }>("POST", "/shares", {
        body: { workspace_id: workspaceId, resource_type: resourceType, resource_id: resourceId, consent,
          ...(expectedReportGeneration ? { expected_report_generation: expectedReportGeneration } : {}) }, ...requestOptions });
    },
    revoke: (shareId: number, opts?: RequestOptions) =>
      request<{ status: string }>("DELETE", `/shares/${shareId}`, opts),
    view: (resourceType: string, resourceId: string, opts?: RequestOptions) =>
      request<SharedResourceView>("GET",
        `/shares/resource/${encodeURIComponent(resourceType)}/${encodeURIComponent(resourceId)}`, opts),
  },

  // Realtime voice (Capstone P7.5, C1). Mints a short-lived, user-scoped session
  // credential; the browser streams audio directly to the provider. Never returns a
  // long-lived key. A 503 means "unavailable" → the UI falls back to turn-based voice.
  voice: {
    realtimeStatus: (opts?: RequestOptions) =>
      request<RealtimeStatusResponse>("GET", "/voice/realtime/status", opts),
    realtimeSession: (body: RealtimeSessionRequest, opts?: RequestOptions) =>
      request<RealtimeSessionResponse>("POST", "/voice/realtime/session", { body, ...opts }),
    endRealtimeSession: (opts?: RequestOptions) =>
      request<{ status: string }>("POST", "/voice/realtime/session/end", opts),
  },

  // Customer support (P10B-W10.3): owner-scoped candidate endpoints.
  support: {
    create: (body: SupportCreateRequest, opts?: RequestOptions) =>
      request<SupportTicketSummary>("POST", "/support/tickets", { body, ...opts }),
    list: (page = 1, opts?: RequestOptions) =>
      request<SupportTicketList>("GET", `/support/tickets?page=${page}&page_size=20`, opts),
    get: (publicId: string, opts?: RequestOptions) =>
      request<SupportTicketDetail>("GET", `/support/tickets/${encodeURIComponent(publicId)}`, opts),
    reply: (publicId: string, message: string, opts?: RequestOptions) =>
      request<SupportTicketDetail>("POST", `/support/tickets/${encodeURIComponent(publicId)}/messages`, { body: { message }, ...opts }),
  },

  // W10.10 candidate privacy requests and legal-version truth (owner-scoped).
  privacy: {
    createRequest: (body: { request_type: string; note?: string }, opts?: RequestOptions) =>
      request<PrivacyRequestView>("POST", "/privacy/requests", { body, ...opts }),
    requests: (opts?: RequestOptions) => request<PrivacyRequestList>("GET", "/privacy/requests?page=1&page_size=20", opts),
    legal: (opts?: RequestOptions) => request<LegalStatus>("GET", "/privacy/legal", opts),
    acceptLegal: (code: string, opts?: RequestOptions) =>
      request<LegalStatus>("POST", `/privacy/legal/${encodeURIComponent(code)}/accept`, opts),
  },

  // Platform Admin operations (Capstone P6.5). PLATFORM_ADMIN only; metadata only.
  admin: {
    home: (opts?: RequestOptions) => request<AdminCommandCenter>("GET", "/admin/home", opts),
    // 03D2 Command Center read model (GET only, aggregates). Every response is shape-checked HERE, at the client boundary: a malformed 200 throws and the view shows the explicit Admin error state.
    commandCenterDefinitions: async (opts?: RequestOptions) => assertCcDefinitions(await request<unknown>("GET", "/admin/command-center/definitions", opts)),
    commandCenterSection: async (section: CommandCenterSectionPath, period: string, opts?: RequestOptions) =>
      assertCcSection(await request<unknown>("GET", `/admin/command-center/${section}?period=${encodeURIComponent(period)}`, opts)),
    // 04E private-beta invitations. The plaintext code and link are in the issue response only.
    invitations: (q: { state?: string; limit?: number; offset?: number } = {}, opts?: RequestOptions) =>
      request<AdminInvitationPage>("GET", `/admin/invitations${qs(q as Record<string, unknown>)}`, opts),
    issueInvitation: (body: { expires_in_days?: number; email?: string | null }, opts?: RequestOptions) =>
      request<AdminInvitationIssued>("POST", "/admin/invitations", { body, ...opts }),
    revokeInvitation: (id: number, opts?: RequestOptions) =>
      request<AdminInvitationRow>("POST", `/admin/invitations/${encodeURIComponent(String(id))}/revoke`, opts),
    users: (query: AdminUserQuery = {}, opts?: RequestOptions) =>
      request<AdminPage<AdminUserSummary>>("GET", `/admin/users${qs(query as Record<string, unknown>)}`, opts),
    userDetail: (userId: number, opts?: RequestOptions) =>
      request<AdminUserDetail>("GET", `/admin/users/${userId}`, opts),
    // 03C: strict account actions (reason and the account revision are mandatory; the server enforces self, hierarchy and stale-state protection).
    userAction: (userId: number, action: AdminUserActionName, body: AdminUserActionBody, opts?: RequestOptions) =>
      request<AdminUserActionResult>("POST", `/admin/users/${userId}/actions/${action}`, { body, ...opts }),
    /** 03C bulk: preview is counts only; execute needs the preview revision, a reason and an Idempotency-Key. Responses are shape-checked by the caller. */
    bulkUserPreview: (action: BulkUserActionName, ids: number[], opts?: RequestOptions) =>
      request<unknown>("GET", `/admin/users/bulk/${action}/preview${qs({ ids: ids.join(",") })}`, opts),
    bulkUserExecute: (action: BulkUserActionName, body: { account_ids: number[]; preview_revision: string; reason: string }, idempotencyKey: string, opts?: RequestOptions) =>
      request<unknown>("POST", `/admin/users/bulk/${action}/execute`, { body, headers: { "Idempotency-Key": idempotencyKey }, ...opts }),
    // W10.13: a role is never changed directly. This creates a REQUEST that a different Admin must approve (both need a recent password confirmation).
    requestRoleChange: (userId: number, role: string, reason: string, opts?: RequestOptions) =>
      request<RoleChangeRequest>("POST", "/admin/role-changes", { body: { target_user_id: userId, role, reason }, ...opts }),
    roleChanges: (opts?: RequestOptions) => request<RoleChangePage>("GET", "/admin/role-changes", opts),
    approveRoleChange: (id: string, opts?: RequestOptions) => request<RoleChangeRequest>("POST", `/admin/role-changes/${encodeURIComponent(id)}/approve`, opts),
    rejectRoleChange: (id: string, opts?: RequestOptions) => request<RoleChangeRequest>("POST", `/admin/role-changes/${encodeURIComponent(id)}/reject`, opts),
    cancelRoleChange: (id: string, opts?: RequestOptions) => request<RoleChangeRequest>("POST", `/admin/role-changes/${encodeURIComponent(id)}/cancel`, opts),
    stepUpState: (opts?: RequestOptions) => request<StepUpState>("GET", "/admin/step-up", opts),
    stepUp: (password: string, opts?: RequestOptions) => request<StepUpState>("POST", "/admin/step-up", { body: { password }, ...opts }),
    // W10.13 security
    securitySummary: (opts?: RequestOptions) => request<SecuritySummary>("GET", "/admin/security/summary", opts),
    securityEvents: (q: Record<string, unknown> = {}, opts?: RequestOptions) =>
      request<SecurityEventPage>("GET", `/admin/security/events${qs(q)}`, opts),
    auditPage: (f: AuditFilters = {}, opts?: RequestOptions) => request<AuditPage>("GET", `/admin/audit${qs(f as Record<string, unknown>)}`, opts),
    exportAudit: async (body: Record<string, unknown>): Promise<{ content: string; filename: string; count: number }> => {
      const res = await fetch(`${config.apiBaseUrl}/admin/audit/export`, {
        method: "POST", credentials: "include", headers: { "Content-Type": "application/json", ...authHeaders() }, body: JSON.stringify(body),
      });
      if (!res.ok) {
        const payload = res.headers.get("content-type")?.includes("application/json") ? await res.json().catch(() => undefined) : undefined;
        throw apiErrorFromBody(res.status, payload, res.headers.get(REQUEST_ID_HEADER), null);
      }
      return { content: await res.text(), filename: `audit-export.${body.format === "json" ? "json" : "csv"}`, count: Number(res.headers.get("X-Export-Count") ?? 0) };
    },
    alerts: (q: Record<string, unknown> = {}, opts?: RequestOptions) => request<AlertPage>("GET", `/admin/security/alerts${qs(q)}`, opts),
    acknowledgeAlert: (id: string, expectedRevision: number, opts?: RequestOptions) =>
      request<AdminAlert>("POST", `/admin/security/alerts/${encodeURIComponent(id)}/acknowledge`, { body: { expected_revision: expectedRevision }, ...opts }),
    resolveAlert: (id: string, expectedRevision: number, opts?: RequestOptions) =>
      request<AdminAlert>("POST", `/admin/security/alerts/${encodeURIComponent(id)}/resolve`, { body: { expected_revision: expectedRevision }, ...opts }),
    incidents: (q: Record<string, unknown> = {}, opts?: RequestOptions) => request<IncidentPage>("GET", `/admin/security/incidents${qs(q)}`, opts),
    incident: (id: string, opts?: RequestOptions) => request<IncidentDetail>("GET", `/admin/security/incidents/${encodeURIComponent(id)}`, opts),
    createIncident: (body: Record<string, unknown>, opts?: RequestOptions) => request<Incident>("POST", "/admin/security/incidents", { body, ...opts }),
    updateIncident: (id: string, body: Record<string, unknown>, opts?: RequestOptions) =>
      request<Incident>("POST", `/admin/security/incidents/${encodeURIComponent(id)}/update`, { body, ...opts }),
    incidentStatus: (id: string, status: string, expectedRevision: number, opts?: RequestOptions) =>
      request<Incident>("POST", `/admin/security/incidents/${encodeURIComponent(id)}/status`, { body: { status, expected_revision: expectedRevision }, ...opts }),
    linkIncidentTicket: (id: string, ticket: string, expectedRevision: number, opts?: RequestOptions) =>
      request<Incident>("POST", `/admin/security/incidents/${encodeURIComponent(id)}/tickets/link`, { body: { ticket_public_id: ticket, expected_revision: expectedRevision }, ...opts }),
    unlinkIncidentTicket: (id: string, ticket: string, expectedRevision: number, opts?: RequestOptions) =>
      request<Incident>("POST", `/admin/security/incidents/${encodeURIComponent(id)}/tickets/unlink`, { body: { ticket_public_id: ticket, expected_revision: expectedRevision }, ...opts }),
    setUserPlan: (userId: number, planCode: string, expectedRevision?: string, opts?: RequestOptions) =>
      request<Record<string, unknown>>("POST", `/admin/users/${userId}/plan`,
        { body: expectedRevision ? { plan_code: planCode, expected_revision: expectedRevision } : { plan_code: planCode }, ...opts }),
    setWorkspacePlan: (workspaceId: number, planCode: string, expectedRevision?: string, opts?: RequestOptions) =>
      request<Record<string, unknown>>("POST", `/admin/workspaces/${workspaceId}/plan`,
        { body: expectedRevision ? { plan_code: planCode, expected_revision: expectedRevision } : { plan_code: planCode }, ...opts }),
    integrations: (opts?: RequestOptions) => request<{ items: IntegrationRow[] }>("GET", "/admin/integrations", opts),
    integration: (code: string, opts?: RequestOptions) =>
      request<IntegrationDetail>("GET", `/admin/integrations/${encodeURIComponent(code)}`, opts),
    /** Billing provider readiness (foundation): fixed states only; nothing contacts Stripe. */
    billingReadiness: (code: string, opts?: RequestOptions) =>
      request<BillingProviderReadiness>("GET", `/admin/integrations/${encodeURIComponent(code)}/readiness`, opts),
    /** Aggregates and bounded categories only. Provider accepted is NOT delivered. */
    emailDelivery: (code: string, opts?: RequestOptions) =>
      request<EmailDeliveryStatus>("GET", `/admin/integrations/${encodeURIComponent(code)}/delivery`, opts),
    /** A REAL provider send of one fixed test message to the acting administrator's own address (explicit confirmation required). */
    sendTestEmail: (code: string, opts?: RequestOptions) =>
      request<EmailTestResult>("POST", `/admin/integrations/${encodeURIComponent(code)}/test-email`, { body: { confirm: true }, ...opts }),
    testIntegration: (code: string, opts?: RequestOptions) =>
      request<IntegrationTestResult>("POST", `/admin/integrations/${encodeURIComponent(code)}/test`, opts),
    /** WRITE-ONLY: the response never contains the value. Needs a fresh password step-up (403 step_up_required otherwise). */
    replaceCredential: (code: string, slot: string, value: string, expectedRevision?: number | null, opts?: RequestOptions) =>
      request<{ integration: string; slot: string; configured: boolean; action: string | null; revision: number | null }>(
        "POST", `/admin/integrations/${encodeURIComponent(code)}/credentials/${encodeURIComponent(slot)}`,
        { body: expectedRevision == null ? { value } : { value, expected_revision: expectedRevision }, ...opts }),
    /** Removes only the Admin-managed credential (the environment layer is untouched). Needs a fresh step-up and explicit confirmation. */
    removeCredential: (code: string, slot: string, expectedRevision?: number | null, opts?: RequestOptions) =>
      request<{ integration: string; slot: string; removed: boolean }>(
        "POST", `/admin/integrations/${encodeURIComponent(code)}/credentials/${encodeURIComponent(slot)}/remove`,
        { body: expectedRevision == null ? { confirm: true } : { confirm: true, expected_revision: expectedRevision }, ...opts }),
    plans: (opts?: RequestOptions) => request<{ items: PlanVersionRow[] }>("GET", "/admin/plans", opts),
    plan: (versionId: number, opts?: RequestOptions) => request<PlanDetail>("GET", `/admin/plans/${versionId}`, opts),
    assignablePlans: (opts?: RequestOptions) => request<AssignablePlan[]>("GET", "/admin/plans/assignable", opts),
    createPlanDraft: (planCode: string, expectedRevision?: string, opts?: RequestOptions) =>
      request<{ id: number; plan_code: string; version: number }>("POST", `/admin/plans/${encodeURIComponent(planCode)}/versions`,
        expectedRevision ? { body: { expected_revision: expectedRevision }, ...opts } : opts),
    updatePlanDraft: (versionId: number, entitlements: Record<string, { enabled: boolean; limit?: number | null }>, expectedRevision?: string, opts?: RequestOptions) =>
      request<Record<string, unknown>>("PATCH", `/admin/plans/versions/${versionId}/entitlements`,
        { body: expectedRevision ? { entitlements, expected_revision: expectedRevision } : { entitlements }, ...opts }),
    activatePlan: (versionId: number, expectedRevision?: string, opts?: RequestOptions) =>
      request<Record<string, unknown>>("POST", `/admin/plans/versions/${versionId}/activate`,
        expectedRevision ? { body: { expected_revision: expectedRevision }, ...opts } : opts),
    retirePlan: (versionId: number, expectedRevision?: string, opts?: RequestOptions) =>
      request<Record<string, unknown>>("POST", `/admin/plans/versions/${versionId}/retire`,
        expectedRevision ? { body: { expected_revision: expectedRevision }, ...opts } : opts),
    /** 03B: entitlement matrix, comparison, rollback, assignment preview/bulk, history and the effective-entitlement explanation. */
    planMatrix: (opts?: RequestOptions) => request<PlanMatrix>("GET", "/admin/plans/matrix", opts),
    comparePlans: (left: number, right: number, opts?: RequestOptions) => request<PlanComparison>("GET", `/admin/plans/compare${qs({ left, right })}`, opts),
    planSubject: (kind: "user" | "workspace", id: number, opts?: RequestOptions) => request<PlanSubjectState>("GET", `/admin/plans/subjects/${kind}/${id}`, opts),
    planVersionAssignments: (versionId: number, page = 1, opts?: RequestOptions) =>
      request<PlanVersionAssignments>("GET", `/admin/plans/versions/${versionId}/assignments${qs({ page, page_size: 10 })}`, opts),
    explainPlanAccess: (subject: { user_id?: number; workspace_id?: number }, opts?: RequestOptions) =>
      request<PlanExplanation>("GET", `/admin/plans/explain${qs(subject)}`, opts),
    restorePlanAsDraft: (versionId: number, expectedRevision: string, opts?: RequestOptions) =>
      request<{ id: number; plan_code: string; version: number; copied_from: number }>("POST", `/admin/plans/versions/${versionId}/restore-as-draft`,
        { body: { expected_revision: expectedRevision }, ...opts }),
    previewPlanAssignment: (planCode: string, kind: "user" | "workspace", ids: number[], opts?: RequestOptions) =>
      request<PlanAssignmentPreview>("GET", `/admin/plans/assignments/preview${qs({ plan_code: planCode, subject_type: kind, ids: ids.join(",") })}`, opts),
    bulkAssignPlan: (planCode: string, kind: "user" | "workspace", ids: number[], previewRevision: string, opts?: RequestOptions) =>
      request<{ plan_code: string; version: number; subject_type: string; requested: number; changed: number; unchanged: number }>(
        "POST", "/admin/plans/assignments/bulk", { body: { plan_code: planCode, subject_type: kind, subject_ids: ids, preview_revision: previewRevision }, ...opts }),
    setStatus: (userId: number, status: string, reason?: string, opts?: RequestOptions) =>
      request<Record<string, unknown>>("POST", `/admin/users/${userId}/status`, { body: { status, reason }, ...opts }),
    revokeSessions: (userId: number, reason?: string, opts?: RequestOptions) =>
      request<{ user_id: number; sessions_revoked: number }>("POST", `/admin/users/${userId}/sessions/revoke`, { body: { reason }, ...opts }),
    workspaces: (query: { q?: string; status?: string; page?: number; page_size?: number } = {}, opts?: RequestOptions) =>
      request<AdminPage<AdminWorkspaceSummary>>("GET", `/admin/workspaces${qs(query)}`, opts),
    workspaceDetail: (id: number, opts?: RequestOptions) =>
      request<AdminWorkspaceDetail>("GET", `/admin/workspaces/${id}`, opts),
    addWorkspaceMember: (id: number, userId: number, role: string, opts?: RequestOptions) =>
      request<Record<string, unknown>>("POST", `/admin/workspaces/${id}/members`, { body: { user_id: userId, role }, ...opts }),
    removeWorkspaceMember: (id: number, userId: number, opts?: RequestOptions) =>
      request<Record<string, unknown>>("DELETE", `/admin/workspaces/${id}/members/${userId}`, opts),
    setWorkspaceMemberRole: (id: number, userId: number, role: string, opts?: RequestOptions) =>
      request<Record<string, unknown>>("POST", `/admin/workspaces/${id}/members/${userId}/role`, { body: { role }, ...opts }),
    // W10.5 MOCK billing (no checkout, no card data, no live provider)
    billing: (opts?: RequestOptions) => request<BillingOverview>("GET", "/admin/billing", opts),
    billingApprovals: (opts?: RequestOptions) => request<AdminPage<BillingApproval>>("GET", "/admin/billing/approvals?page_size=50", opts),
    billingInvoices: (page = 1, opts?: RequestOptions) => request<AdminPage<BillingInvoice>>("GET", `/admin/billing/invoices?page=${page}&page_size=25`, opts),
    billingPayments: (page = 1, opts?: RequestOptions) => request<AdminPage<BillingPayment>>("GET", `/admin/billing/payments?page=${page}&page_size=25`, opts),
    billingRefunds: (opts?: RequestOptions) => request<AdminPage<BillingRefund>>("GET", "/admin/billing/refunds?page_size=50", opts),
    billingCustomers: (opts?: RequestOptions) => request<AdminPage<BillingCustomer>>("GET", "/admin/billing/customers?page_size=50", opts),
    // W12.4D-E billing operations (read-only diagnostics + controlled recovery)
    billingOps: {
      overview: (opts?: RequestOptions) => request<BillingOpsOverview>("GET", "/admin/billing/operations/overview", opts),
      subscriptions: (page = 1, state = "", opts?: RequestOptions) => request<BillingOpsPage>("GET", `/admin/billing/operations/subscriptions${qs({ page, page_size: 25, state })}`, opts),
      checkouts: (page = 1, status = "", opts?: RequestOptions) => request<BillingOpsPage>("GET", `/admin/billing/operations/checkouts${qs({ page, page_size: 25, status })}`, opts),
      events: (page = 1, status = "", eventType = "", opts?: RequestOptions) =>
        request<BillingOpsPage>("GET", `/admin/billing/operations/events${qs({ page, page_size: 25, status, event_type: eventType })}`, opts),
      event: (reference: string, opts?: RequestOptions) => request<BillingOpsEventDetail>("GET", `/admin/billing/operations/events/${encodeURIComponent(reference)}`, opts),
      reconciliation: (opts?: RequestOptions) => request<BillingOpsReconciliation>("GET", "/admin/billing/operations/reconciliation", opts),
      recoveryActions: (page = 1, opts?: RequestOptions) => request<BillingOpsPage>("GET", `/admin/billing/operations/recovery-actions${qs({ page, page_size: 25 })}`, opts),
      stepUp: (password: string, opts?: RequestOptions) => request<StepUpState>("POST", "/admin/billing/operations/step-up", { body: { password }, ...opts }),
      recover: (kind: "retry" | "requeue" | "reconcile", reference: string, reason: string, key: string, opts?: RequestOptions) =>
        request<BillingRecoveryResult>("POST", `/admin/billing/operations/${kind === "reconcile" ? "subscriptions" : "events"}/${encodeURIComponent(reference)}/${kind}`,
          { body: { reason }, headers: { "Idempotency-Key": key }, ...opts }),
    },
    billingRequestPrice: (body: BillingPriceInput, opts?: RequestOptions) => request<BillingApproval>("POST", "/admin/billing/price-changes", { body, ...opts }),
    billingDecidePrice: (id: string, approve: boolean, opts?: RequestOptions) =>
      request<BillingApproval>("POST", `/admin/billing/price-changes/${encodeURIComponent(id)}/${approve ? "approve" : "reject"}`, opts),
    billingRequestRefund: (paymentId: string, amountMinor: number, reason: string, opts?: RequestOptions) =>
      request<BillingApproval>("POST", `/admin/billing/payments/${encodeURIComponent(paymentId)}/refunds`, { body: { amount_minor: amountMinor, reason }, ...opts }),
    billingDecideRefund: (id: string, approve: boolean, opts?: RequestOptions) =>
      request<BillingApproval>("POST", `/admin/billing/refunds/${encodeURIComponent(id)}/${approve ? "approve" : "reject"}`, opts),
    // W10.12 reporting (GET only; aggregates; the period is one of a fixed set)
    report: (kind: "product" | "quality" | "operations" | "ai-economics" | "commercial", period: string, opts?: RequestOptions) =>
      checked<AdminReport>("report", request<unknown>("GET", `/admin/reports/${kind}?period=${encodeURIComponent(period)}`, opts), isAdminReport),
    reportBuilder: { standard: reportBuilder("standard"), commercial: reportBuilder("commercial") },
    // W10.11 durable pause and feature flags (the environment is the SERVER's own; no request can choose it)
    pause: (opts?: RequestOptions) => request<PauseOverview>("GET", "/admin/pause", opts),
    setPause: (capability: string, paused: boolean, expectedRevision: number, reason: string, opts?: RequestOptions) =>
      request<PauseState>("POST", `/admin/pause/${encodeURIComponent(capability)}`, { body: { paused, expected_revision: expectedRevision, reason }, ...opts }),
    flags: (opts?: RequestOptions) => request<FlagsOverview>("GET", "/admin/flags", opts),
    // W12.4F: derived readiness (read-only) and governed speech selection/policy (W12.4E). No provider is contacted by either.
    readiness: (opts?: RequestOptions) => request<CapabilityReadiness>("GET", "/admin/readiness", opts),
    speech: (opts?: RequestOptions) => request<SpeechOverview>("GET", "/admin/speech", opts),
    setSpeech: (patch: SpeechConfigPatch, expectedRevision: number, reason: string, opts?: RequestOptions) =>
      request<SpeechConfig>("PUT", "/admin/speech", { body: { ...patch, expected_revision: expectedRevision, reason }, ...opts }),
    setFlag: (flagId: string, enabled: boolean | null, expectedRevision: number, reason: string, opts?: RequestOptions) =>
      request<FlagState>("PUT", `/admin/flags/${encodeURIComponent(flagId)}`, { body: { enabled, expected_revision: expectedRevision, reason }, ...opts }),
    // W10.7 AI and model administration (no provider call, no slug input: catalogue ids only)
    ai: (opts?: RequestOptions) => request<AIOverview>("GET", "/admin/ai", opts),
    aiCatalogue: (opts?: RequestOptions) => request<AICatalogue>("GET", "/admin/ai/catalogue", opts),
    aiCodeDefined: (opts?: RequestOptions) => request<AICodeDefined>("GET", "/admin/ai/code-defined", opts),
    aiRuntime: (opts?: RequestOptions) => request<AIRuntime>("GET", "/admin/ai/runtime", opts),
    aiEnvironments: (opts?: RequestOptions) => request<AIEnvironments>("GET", "/admin/ai/environments", opts),
    aiHistory: (opts?: RequestOptions) => request<AdminPage<AIActivation>>("GET", "/admin/ai/history?page_size=50", opts),
    aiApprovals: (opts?: RequestOptions) => request<AdminPage<AIApproval>>("GET", "/admin/ai/approvals?page_size=50", opts),
    aiConfigs: (opts?: RequestOptions) => request<AdminPage<AIVersionSummary>>("GET", "/admin/ai/configs?page_size=50", opts),
    aiConfig: (id: string, opts?: RequestOptions) => request<AIVersionDetail>("GET", `/admin/ai/configs/${encodeURIComponent(id)}`, opts),
    aiCreate: (name: string, notes: string, baseVersionId: string | null, config: AIConfigInput | null, opts?: RequestOptions) =>
      request<AIVersionDetail>("POST", "/admin/ai/configs", { body: { name, notes, base_version_id: baseVersionId, settings: config }, ...opts }),
    aiUpdate: (id: string, body: { name?: string; notes?: string; settings?: AIConfigInput }, opts?: RequestOptions) =>
      request<AIVersionDetail>("PATCH", `/admin/ai/configs/${encodeURIComponent(id)}`, { body, ...opts }),
    aiValidate: (id: string, opts?: RequestOptions) => request<AIVersionDetail>("POST", `/admin/ai/configs/${encodeURIComponent(id)}/validate`, opts),
    aiEvaluate: (id: string, opts?: RequestOptions) => request<AIEvaluation>("POST", `/admin/ai/configs/${encodeURIComponent(id)}/evaluate`, opts),
    aiRequestApproval: (id: string, reason: string, opts?: RequestOptions) =>
      request<AIApproval>("POST", `/admin/ai/configs/${encodeURIComponent(id)}/request-approval`, { body: { reason }, ...opts }),
    aiDecide: (approvalId: string, approve: boolean, reason: string, opts?: RequestOptions) =>
      request<AIApproval>("POST", `/admin/ai/approvals/${encodeURIComponent(approvalId)}/${approve ? "approve" : "reject"}`, { body: { reason }, ...opts }),
    // The target environment is decided by the SERVER (its API_ENV); no request can choose it.
    aiActivate: (id: string, reason: string, opts?: RequestOptions) =>
      request<AIActivation>("POST", `/admin/ai/configs/${encodeURIComponent(id)}/activate`, { body: { reason }, ...opts }),
    aiRollback: (toCode: boolean, reason: string, opts?: RequestOptions) =>
      request<AIActivation>("POST", "/admin/ai/rollback", { body: { reason, to_code: toCode }, ...opts }),
    aiRetire: (id: string, reason: string, opts?: RequestOptions) =>
      request<AIVersionSummary>("POST", `/admin/ai/configs/${encodeURIComponent(id)}/retire`, { body: { reason }, ...opts }),
    // W10.10 privacy and legal
    privacyQueue: (query: PrivacyQuery = {}, opts?: RequestOptions) =>
      request<AdminPage<PrivacyRequestRow>>("GET", `/admin/privacy/requests${qs(query as Record<string, unknown>)}`, opts),
    privacyRequest: (id: string, opts?: RequestOptions) =>
      request<PrivacyRequestDetail>("GET", `/admin/privacy/requests/${encodeURIComponent(id)}`, opts),
    privacyRecord: (account: string, requestType: string, note: string, opts?: RequestOptions) =>
      request<PrivacyRequestDetail>("POST", "/admin/privacy/requests", { body: { account, request_type: requestType, note: note || null }, ...opts }),
    privacyAssign: (id: string, assigneeUserId: number | null, opts?: RequestOptions) =>
      request<PrivacyRequestDetail>("POST", `/admin/privacy/requests/${encodeURIComponent(id)}/assign`, { body: { assignee_user_id: assigneeUserId }, ...opts }),
    privacyStatus: (id: string, status: string, resultCategory?: string, opts?: RequestOptions) =>
      request<PrivacyRequestDetail>("POST", `/admin/privacy/requests/${encodeURIComponent(id)}/status`, { body: { status, result_category: resultCategory ?? null }, ...opts }),
    privacyExecuteDeletion: (id: string, opts?: RequestOptions) =>
      request<PrivacyRequestDetail>("POST", `/admin/privacy/requests/${encodeURIComponent(id)}/execute-deletion`, opts),
    preparationCoverage: (opts?: RequestOptions) => request<PreparationCoverage>("GET", "/admin/privacy/preparation", opts),
    preparationBackfill: (opts?: RequestOptions) => request<{ job_id: string; created: boolean }>("POST", "/admin/privacy/preparation/backfill", opts),
    legalOverview: (opts?: RequestOptions) => request<LegalOverview>("GET", "/admin/legal", opts),
    legalCreateDraft: (code: string, body: { version: string; content_ref: string; content_hash: string; effective_at: string }, opts?: RequestOptions) =>
      request<LegalVersionRow>("POST", `/admin/legal/${encodeURIComponent(code)}/versions`, { body: { ...body, content_hash: body.content_hash || null, effective_at: body.effective_at || null }, ...opts }),
    legalPublish: (versionId: number, opts?: RequestOptions) => request<LegalVersionRow>("POST", `/admin/legal/versions/${versionId}/publish`, opts),
    feedback: (opts?: RequestOptions) => request<Record<string, unknown>>("GET", "/admin/feedback", opts),
    providers: (opts?: RequestOptions) => request<AdminProviders>("GET", "/admin/providers", opts),
    audit: (opts?: RequestOptions) => request<{ events: AdminAuditEvent[] }>("GET", "/admin/audit", opts),
    // W10.8 knowledge
    knowledgeMeta: (opts?: RequestOptions) => request<KnowledgeMeta>("GET", "/admin/knowledge/meta", opts),
    // W12.4A readiness, active inventory and a retrieval-only test (no model call)
    knowledgeReadiness: (opts?: RequestOptions) => request<KnowledgeReadiness>("GET", "/admin/knowledge/readiness", opts),
    knowledgeActive: (opts?: RequestOptions) => request<{ items: KnowledgeActiveItem[]; total: number }>("GET", "/admin/knowledge/active", opts),
    testKnowledgeRetrieval: (query: string, opts?: RequestOptions) =>
      request<KnowledgeRetrievalResult>("POST", "/admin/knowledge/test-retrieval", { body: { query }, ...opts }),
    knowledgeSources: (query: KnowledgeQuery = {}, opts?: RequestOptions) =>
      request<AdminPage<KnowledgeRow>>("GET", `/admin/knowledge/sources${qs(query as Record<string, unknown>)}`, opts),
    knowledgeSource: (id: string, opts?: RequestOptions) =>
      request<KnowledgeSourceDetail>("GET", `/admin/knowledge/sources/${encodeURIComponent(id)}`, opts),
    knowledgeVersion: (id: string, opts?: RequestOptions) =>
      request<KnowledgeVersionDetail>("GET", `/admin/knowledge/versions/${encodeURIComponent(id)}`, opts),
    createKnowledgeSource: (form: FormData) => upload<{ source_public_id: string; version_public_id: string; version: number }>("/admin/knowledge/sources", form),
    addKnowledgeVersion: (sourceId: string, form: FormData) =>
      upload<{ source_public_id: string; version_public_id: string; version: number }>(`/admin/knowledge/sources/${encodeURIComponent(sourceId)}/versions`, form),
    knowledgeAction: (id: string, action: "approve" | "index" | "activate" | "retire" | "reprocess", opts?: RequestOptions) =>
      request<KnowledgeVersionDetail>("POST", `/admin/knowledge/versions/${encodeURIComponent(id)}/${action}`, opts),
    knowledgeReject: (id: string, reason: string, opts?: RequestOptions) =>
      request<KnowledgeVersionDetail>("POST", `/admin/knowledge/versions/${encodeURIComponent(id)}/reject`, { body: { reason }, ...opts }),
    knowledgeDelete: (id: string, opts?: RequestOptions) =>
      request<{ deleted: string }>("DELETE", `/admin/knowledge/versions/${encodeURIComponent(id)}`, opts),
    // W10.9 jobs
    jobs: (query: JobQuery = {}, opts?: RequestOptions) =>
      request<AdminPage<JobRow>>("GET", `/admin/jobs${qs(query as Record<string, unknown>)}`, opts),
    job: (id: string, opts?: RequestOptions) => request<JobDetail>("GET", `/admin/jobs/${encodeURIComponent(id)}`, opts),
    jobDiagnostics: (opts?: RequestOptions) => request<JobDiagnostics>("GET", "/admin/jobs/diagnostics", opts),
    jobTypes: (opts?: RequestOptions) => request<JobTypeInfo[]>("GET", "/admin/jobs/types", opts),
    enqueueJob: (jobType: string, payload: Record<string, string>, opts?: RequestOptions) =>
      request<{ job: JobRow; created: boolean }>("POST", "/admin/jobs", { body: { job_type: jobType, payload }, ...opts }),
    retryJob: (id: string, opts?: RequestOptions) => request<JobRow>("POST", `/admin/jobs/${encodeURIComponent(id)}/retry`, opts),
    cancelJob: (id: string, opts?: RequestOptions) => request<JobRow>("POST", `/admin/jobs/${encodeURIComponent(id)}/cancel`, opts),
    // W10.3 support
    supportTickets: (query: AdminTicketQuery = {}, opts?: RequestOptions) =>
      request<AdminPage<AdminTicketSummary>>("GET", `/admin/support/tickets${qs(query as Record<string, unknown>)}`, opts),
    supportTicket: (ref: string, opts?: RequestOptions) =>
      request<AdminTicketDetail>("GET", `/admin/support/tickets/${encodeURIComponent(ref)}`, opts),
    supportAssignees: (opts?: RequestOptions) => request<AdminAssignee[]>("GET", "/admin/support/assignees", opts),
    supportAssign: (ref: string, assigneeUserId: number | null, opts?: RequestOptions) =>
      request<Record<string, unknown>>("POST", `/admin/support/tickets/${encodeURIComponent(ref)}/assign`, { body: { assignee_user_id: assigneeUserId }, ...opts }),
    supportStatus: (ref: string, status: string, opts?: RequestOptions) =>
      request<Record<string, unknown>>("POST", `/admin/support/tickets/${encodeURIComponent(ref)}/status`, { body: { status }, ...opts }),
    supportPriority: (ref: string, priority: string, opts?: RequestOptions) =>
      request<Record<string, unknown>>("POST", `/admin/support/tickets/${encodeURIComponent(ref)}/priority`, { body: { priority }, ...opts }),
    supportReply: (ref: string, body: string, opts?: RequestOptions) =>
      request<Record<string, unknown>>("POST", `/admin/support/tickets/${encodeURIComponent(ref)}/reply`, { body: { body }, ...opts }),
    supportNote: (ref: string, body: string, opts?: RequestOptions) =>
      request<Record<string, unknown>>("POST", `/admin/support/tickets/${encodeURIComponent(ref)}/notes`, { body: { body }, ...opts }),
  },
};

export { ApiError };
