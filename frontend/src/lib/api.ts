// The single API client. Every backend call of the frontend goes through this module; no other file
// may call fetch, XMLHttpRequest or an HTTP library (enforced by Biome and by src/lib/no-direct-http.test.ts).
// Request and response types are generated from openapi.yaml (`pnpm api:types`, src/lib/api-schema.d.ts).
import createClient from "openapi-fetch";
import type { components, paths } from "./api-schema";

export type AdminOrganisation = components["schemas"]["AdminOrganisation"];
export type AdminOrganisationDetail = components["schemas"]["AdminOrganisationDetail"];
export type AdminOrganisationList = components["schemas"]["AdminOrganisationList"];
export type OrganisationCreate = components["schemas"]["OrganisationCreate"];
export type UsageEventSearch = components["schemas"]["UsageEventSearch"];
export type UsageEvent = components["schemas"]["UsageEvent"];
export type UsageEventPage = components["schemas"]["UsageEventPage"];
export type RunError = components["schemas"]["RunError"];
export type RunErrorPage = components["schemas"]["RunErrorPage"];
export type ProviderConfig = components["schemas"]["ProviderConfig"];
export type ProviderConfigList = components["schemas"]["ProviderConfigList"];
export type ProviderRole = components["schemas"]["ProviderRole"];
export type ProviderRoleSetting = components["schemas"]["ProviderRoleSetting"];
export type ProviderSettings = components["schemas"]["ProviderSettings"];
export type ProviderSettingsUpdate = components["schemas"]["ProviderSettingsUpdate"];
export type ProviderUnusableReason = components["schemas"]["ProviderUnusableReason"];
export type CreatedInvitation = components["schemas"]["CreatedInvitation"];
export type InvitationSummary = components["schemas"]["InvitationSummary"];
export type InvitationRefusalReason = components["schemas"]["InvitationRefusal"]["reason"];
export type CurrentUser = components["schemas"]["CurrentUser"];
export type InvitationCheck = components["schemas"]["InvitationCheck"];
export type Language = components["schemas"]["Language"];
export type IdentitySession = components["schemas"]["IdentitySession"];
export type IdentityTurn = components["schemas"]["IdentityTurn"];
export type IdentityCandidate = components["schemas"]["IdentityCandidate"];
export type IdentityConfirmed = components["schemas"]["IdentityConfirmed"];
export type IdentitySessionCreate = components["schemas"]["IdentitySessionCreate"];
export type MemberOrganisation = components["schemas"]["MemberOrganisation"];
export type Run = components["schemas"]["Run"];
export type RunStatus = components["schemas"]["RunStatus"];
export type RunStage = components["schemas"]["RunStage"];
export type RunDependency = components["schemas"]["RunDependency"];
export type RunFailure = components["schemas"]["RunFailure"];
export type Fact = components["schemas"]["Fact"];
export type Comparison = components["schemas"]["Comparison"];
export type ComparisonRun = components["schemas"]["ComparisonRun"];
export type FactReview = components["schemas"]["FactReview"];
export type Assessment = components["schemas"]["Assessment"];
export type AssessmentStatement = components["schemas"]["AssessmentStatement"];
export type StatementReview = components["schemas"]["StatementReview"];
export type FinancialGuidance = components["schemas"]["FinancialGuidance"];
export type BuyerInputs = components["schemas"]["BuyerInputs"];
export type BuyerInput = components["schemas"]["BuyerInput"];
export type BuyerContext = components["schemas"]["BuyerContext"];
export type BuyerContextUpdate = components["schemas"]["BuyerContextUpdate"];
export type StrategicIntent = components["schemas"]["StrategicIntent"];
export type Criteria = components["schemas"]["Criteria"];
export type CriteriaUpdate = components["schemas"]["CriteriaUpdate"];
export type BuyerInputUpdate = components["schemas"]["BuyerInputUpdate"];
export type DraftingPart = components["schemas"]["DraftingAccepted"]["part"];
export type ProfileField = components["schemas"]["ProfileField"];
export type ProfileDefinition = components["schemas"]["ProfileDefinition"];
export type DemoRun = components["schemas"]["DemoRun"];
export type DemoProfile = components["schemas"]["DemoProfile"];
export type DemoProfileList = components["schemas"]["DemoProfileList"];
export type DemoComparison = components["schemas"]["DemoComparison"];
export type RunRefusalReason = NonNullable<MemberOrganisation["run_refusal_reason"]>;
export type FieldError = components["schemas"]["ValidationError"]["errors"][number];
export type DocumentVersion = components["schemas"]["DocumentVersion"];
export type DocumentKind = components["schemas"]["DocumentKind"];
export type Acceptance = components["schemas"]["Acceptance"];
export type OrganisationActivation = components["schemas"]["OrganisationActivation"];
export type OrganisationActivationCreate = components["schemas"]["OrganisationActivationCreate"];
export type DataDeletionCounts = components["schemas"]["DataDeletionCounts"];
export type DataDeletionRequest = components["schemas"]["DataDeletionRequest"];
/** Why a member operation was refused before its own checks (#41), or why a confirmation was. */
export type AccessRefusalReason =
  | components["schemas"]["AccountRulesNotAccepted"]["reason"]
  | components["schemas"]["OrganisationAcceptanceRequired"]["reason"]
  | components["schemas"]["NotOrganisationRepresentative"]["reason"];

const ACCESS_REFUSAL_REASONS: readonly string[] = [
  "account_rules_not_accepted",
  "organisation_not_activated",
  "organisation_acceptance_renewal_required",
  "not_organisation_representative",
] satisfies AccessRefusalReason[];

const INVITATION_REFUSAL_REASONS: readonly string[] = [
  "email_has_account",
  "seat_limit_reached",
  "invitation_pending",
] satisfies InvitationRefusalReason[];

/** Why a call failed, in terms the screens act on. */
export type ApiFailure = {
  ok: false;
  kind: "unauthorized" | "not_found" | "conflict" | "validation" | "refused" | "unavailable";
  status: number;
  errors: FieldError[];
  /** Why a run start was refused (403 on POST /runs). */
  reason?: RunRefusalReason;
  /** A 403 for the organisation's state, the account-use rules or the representative rule (#41). */
  accessReason?: AccessRefusalReason;
  /** The server's plain message on a 409 (matched only for the one case the screens tell apart). */
  detail?: string;
  /** The value stored now, on a 409 about an outdated version. The screen narrows its type. */
  current?: unknown;
  /** A 409 `deletion_pending` (#43): the id of the organisation's pending deletion request. */
  pendingDeletionId?: string;
  /** Why an invitation was refused (409 on the administrator's creations, #48). */
  invitationReason?: InvitationRefusalReason;
};
export type ApiResult<T> = { ok: true; data: T } | ApiFailure;

const baseUrl = import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";

// `fetch` is resolved at call time, so tests can replace it.
const client = createClient<paths>({
  baseUrl,
  credentials: "include",
  fetch: (request) => globalThis.fetch(request),
});

type UnauthorizedHandler = () => void;
let onUnauthorized: UnauthorizedHandler | null = null;

/** Registers what happens on a 401 from a protected call (the app sends the user to the login screen). */
export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  onUnauthorized = handler;
}

// A 401 from the login call is its answer (wrong credentials), not an expired session.
const PUBLIC_PATHS = ["/auth/login"];

client.use({
  onResponse({ response, schemaPath }) {
    if (response.status === 401 && !PUBLIC_PATHS.includes(schemaPath)) {
      onUnauthorized?.();
    }
    return undefined;
  },
});

const failure = (status: number, errors: FieldError[] = []): ApiFailure => {
  const kind =
    status === 401
      ? "unauthorized"
      : status === 404
        ? "not_found"
        : status === 409
          ? "conflict"
          : status === 422
            ? "validation"
            : status === 403
              ? "refused"
              : "unavailable";
  return { ok: false, kind, status, errors };
};

type Raw<T> = { data?: T; error?: unknown; response: Response };

function settle<T>(raw: Raw<T>): ApiResult<T> {
  if (raw.response.ok && raw.data !== undefined) return { ok: true, data: raw.data };
  const body = raw.error as
    | {
        errors?: FieldError[];
        reason?: RunRefusalReason;
        detail?: unknown;
        current?: unknown;
        request_id?: unknown;
      }
    | undefined;
  const result = failure(raw.response.status, Array.isArray(body?.errors) ? body.errors : []);
  if (result.kind === "refused") {
    const raw: unknown = body?.reason;
    const accessReason =
      typeof raw === "string" && ACCESS_REFUSAL_REASONS.includes(raw)
        ? (raw as AccessRefusalReason)
        : undefined;
    return { ...result, reason: body?.reason, ...(accessReason ? { accessReason } : {}) };
  }
  if (result.kind === "conflict") {
    const reason: unknown = body?.reason;
    const requestId = body?.request_id;
    return {
      ...result,
      detail: typeof body?.detail === "string" ? body.detail : undefined,
      current: body?.current,
      ...(typeof reason === "string" && INVITATION_REFUSAL_REASONS.includes(reason)
        ? { invitationReason: reason as InvitationRefusalReason }
        : {}),
      ...(reason === "deletion_pending" && typeof requestId === "string"
        ? { pendingDeletionId: requestId }
        : {}),
    };
  }
  return result;
}

// A network error (API unreachable) is reported like a 503: the screens show the same plain message.
async function call<T>(run: () => Promise<Raw<T>>): Promise<ApiResult<T>> {
  try {
    return settle(await run());
  } catch {
    return failure(0);
  }
}

export const api = {
  login: (email: string, password: string) =>
    call(() => client.POST("/auth/login", { body: { email, password } })),

  async logout(): Promise<ApiResult<null>> {
    try {
      const { response } = await client.POST("/auth/logout");
      return response.ok ? { ok: true, data: null } : failure(response.status);
    } catch {
      return failure(0);
    }
  },

  getCurrentUser: () => call(() => client.GET("/auth/me")),

  getOrganisation: () => call(() => client.GET("/organisation")),

  listRuns: () => call(() => client.GET("/runs")),

  checkInvitation: (token: string) =>
    call(() => client.POST("/invitations/check", { body: { token } })),

  acceptInvitation: (token: string, password: string) =>
    call(() => client.POST("/invitations/accept", { body: { token, password } })),

  getDisclosure: (language: Language) =>
    call(() => client.GET("/identity/disclosure", { params: { query: { language } } })),

  createIdentitySession: (body: IdentitySessionCreate) =>
    call(() => client.POST("/identity-sessions", { body })),

  getIdentitySession: (id: string) =>
    call(() => client.GET("/identity-sessions/{id}", { params: { path: { id } } })),

  sendIdentityMessage: (id: string, text: string) =>
    call(() =>
      client.POST("/identity-sessions/{id}/messages", {
        params: { path: { id } },
        body: { text },
      }),
    ),

  listIdentityCandidates: (id: string) =>
    call(() => client.GET("/identity-sessions/{id}/candidates", { params: { path: { id } } })),

  submitIdentityWebsite: (id: string, website: string) =>
    call(() =>
      client.POST("/identity-sessions/{id}/website", {
        params: { path: { id } },
        body: { website },
      }),
    ),

  confirmIdentity: (id: string, candidateId: string) =>
    call(() =>
      client.POST("/identity-sessions/{id}/confirm", {
        params: { path: { id } },
        body: { candidate_id: candidateId },
      }),
    ),

  getRun: (id: string) => call(() => client.GET("/runs/{id}", { params: { path: { id } } })),

  listRunSources: (id: string) =>
    call(() => client.GET("/runs/{id}/sources", { params: { path: { id } } })),

  listRunFailures: (id: string) =>
    call(() => client.GET("/runs/{id}/failures", { params: { path: { id } } })),

  listRunFacts: (id: string) =>
    call(() => client.GET("/runs/{id}/facts", { params: { path: { id } } })),

  /** The supplier card as a PDF, in the UI language, with the file name the server proposes. */
  async downloadRunPdf(id: string): Promise<ApiResult<{ blob: Blob; filename: string }>> {
    try {
      const raw = await client.GET("/runs/{id}/pdf", {
        params: { path: { id } },
        parseAs: "blob",
      });
      if (raw.response.ok && raw.data instanceof Blob) {
        const named = /filename="([A-Za-z0-9._-]+)"/.exec(
          raw.response.headers.get("Content-Disposition") ?? "",
        );
        return { ok: true, data: { blob: raw.data, filename: named?.[1] ?? "supplier-card.pdf" } };
      }
      return settle({ error: raw.error, response: raw.response });
    } catch {
      return failure(0);
    }
  },
  /** The public demo (#50): read-only, no session. */
  getDemoProfiles: (lang: Language) =>
    call(() => client.GET("/demo/profiles", { params: { query: { lang } } })),

  getDemoProfile: (id: string, lang: Language) =>
    call(() => client.GET("/demo/profiles/{id}", { params: { path: { id }, query: { lang } } })),

  getDemoComparison: (profileIds: string[], lang: Language) =>
    call(() =>
      client.GET("/demo/comparison", { params: { query: { profile_ids: profileIds, lang } } }),
    ),

  getDemoProfileDefinition: (language: Language) =>
    call(() => client.GET("/demo/profile-definition", { params: { query: { language } } })),

  async downloadDemoProfilePdf(
    id: string,
    lang: Language,
  ): Promise<ApiResult<{ blob: Blob; filename: string }>> {
    try {
      const raw = await client.GET("/demo/profiles/{id}/pdf", {
        params: { path: { id }, query: { lang } },
        parseAs: "blob",
      });
      if (raw.response.ok && raw.data instanceof Blob) {
        const named = /filename="([A-Za-z0-9._-]+)"/.exec(
          raw.response.headers.get("Content-Disposition") ?? "",
        );
        return { ok: true, data: { blob: raw.data, filename: named?.[1] ?? "supplier-card.pdf" } };
      }
      return settle({ error: raw.error, response: raw.response });
    } catch {
      return failure(0);
    }
  },

  getComparison: (runIds: string[]) =>
    call(() => client.GET("/comparison", { params: { query: { run_ids: runIds } } })),

  reviewFact: (id: string, body: FactReview) =>
    call(() => client.PATCH("/facts/{id}", { params: { path: { id } }, body })),

  reviewAssessmentStatement: (id: string, body: StatementReview) =>
    call(() => client.PATCH("/assessment-statements/{id}", { params: { path: { id } }, body })),

  getRunAssessment: (id: string) =>
    call(() => client.GET("/runs/{id}/assessment", { params: { path: { id } } })),

  getRunBuyerInputs: (id: string) =>
    call(() => client.GET("/runs/{id}/buyer-inputs", { params: { path: { id } } })),

  putRunCriteria: (id: string, body: CriteriaUpdate) =>
    call(() => client.PUT("/runs/{id}/criteria", { params: { path: { id } }, body })),

  putRunBuyerContext: (id: string, body: BuyerContextUpdate) =>
    call(() => client.PUT("/runs/{id}/buyer-context", { params: { path: { id } }, body })),

  putRunBuyerInput: (id: string, field: string, body: BuyerInputUpdate) =>
    call(() =>
      client.PUT("/runs/{id}/buyer-inputs/{field}", { params: { path: { id, field } }, body }),
    ),

  draftRunFit: (id: string) =>
    call(() => client.POST("/runs/{id}/fit", { params: { path: { id } } })),

  draftRunRecommendations: (id: string) =>
    call(() => client.POST("/runs/{id}/recommendations", { params: { path: { id } } })),

  stopRun: (id: string) => call(() => client.POST("/runs/{id}/stop", { params: { path: { id } } })),

  resumeRun: (id: string) =>
    call(() => client.POST("/runs/{id}/resume", { params: { path: { id } } })),

  getProfileDefinition: (language: Language) =>
    call(() => client.GET("/profile-definition", { params: { query: { language } } })),

  startRun: (identityId: string) =>
    call(() => client.POST("/runs", { body: { identity_id: identityId } })),

  /** The current version of a document kind in one language (public; 404 when not published in it). */
  getCurrentDocument: (kind: DocumentKind, lang: Language) =>
    call(() =>
      client.GET("/documents/{kind}/current", { params: { path: { kind }, query: { lang } } }),
    ),

  /** The exact stored file of a document version (public), with the file name the server gives. */
  async downloadDocumentFile(id: string): Promise<ApiResult<{ blob: Blob; filename: string }>> {
    try {
      const raw = await client.GET("/documents/{id}/file", {
        params: { path: { id } },
        parseAs: "blob",
      });
      if (raw.response.ok && raw.data instanceof Blob) {
        const named = /filename="([^"\\/]+)"/.exec(
          raw.response.headers.get("Content-Disposition") ?? "",
        );
        return { ok: true, data: { blob: raw.data, filename: named?.[1] ?? "document" } };
      }
      return settle({ error: raw.error, response: raw.response });
    } catch {
      return failure(0);
    }
  },

  /** Accept the current account-use rules (#41): 201 recorded, 200 already recorded. */
  acceptAccountRules: (documentVersionId: string, language: Language) =>
    call(() =>
      client.POST("/me/acceptances", {
        body: { document_version_id: documentVersionId, language },
      }),
    ),

  /** What the activation or renewal screen shows for one document language (#41). */
  getOrganisationActivation: (lang: Language) =>
    call(() => client.GET("/organisation/activation", { params: { query: { lang } } })),

  activateOrganisation: (body: OrganisationActivationCreate) =>
    call(() => client.POST("/organisation/activation", { body })),

  /** Delete a profile (#43): 204, nothing in the body. */
  async deleteRun(id: string): Promise<ApiResult<null>> {
    try {
      const raw = await client.DELETE("/runs/{id}", { params: { path: { id } } });
      return raw.response.ok
        ? { ok: true, data: null }
        : settle({ error: raw.error, response: raw.response });
    } catch {
      return failure(0);
    }
  },

  /** What a deletion of the organisation's data would remove now (#43); nothing is deleted. */
  previewOrganisationDataDeletion: () =>
    call(() => client.GET("/organisation/data-deletion/preview")),

  /** Request deletion of all the organisation's data, with its name typed as confirmation (#43). */
  requestOrganisationDataDeletion: (organisationName: string) =>
    call(() =>
      client.POST("/organisation/data-deletion", {
        body: { organisation_name: organisationName },
      }),
    ),

  /** The organisation's latest deletion request (404 when there is none). */
  getLatestOrganisationDataDeletion: () =>
    call(() => client.GET("/organisation/data-deletion/latest")),

  getOrganisationDataDeletion: (id: string) =>
    call(() => client.GET("/organisation/data-deletion/{id}", { params: { path: { id } } })),

  /** The administrator console (#48): organisations, never their profile content. */
  listAdminOrganisations: () => call(() => client.GET("/admin/organisations")),

  getAdminOrganisation: (id: string) =>
    call(() => client.GET("/admin/organisations/{id}", { params: { path: { id } } })),

  /** A POST: an email typed in the filter is in no URL and no request log. */
  searchUsageEvents: (body: UsageEventSearch) =>
    call(() => client.POST("/admin/usage-events/search", { body })),

  listRunErrors: (query: { organisation_id?: string; cursor?: string }) =>
    call(() => client.GET("/admin/errors", { params: { query } })),

  listProviderConfigs: () => call(() => client.GET("/admin/provider-configs")),

  getProviderSettings: () => call(() => client.GET("/admin/provider-settings")),

  putProviderSettings: (body: ProviderSettingsUpdate) =>
    call(() => client.PUT("/admin/provider-settings", { body })),

  createOrganisation: (body: OrganisationCreate) =>
    call(() => client.POST("/admin/organisations", { body })),

  extendOrganisationAccess: (id: string, accessEndsAt: string) =>
    call(() =>
      client.PATCH("/admin/organisations/{id}", {
        params: { path: { id } },
        body: { access_ends_at: accessEndsAt },
      }),
    ),

  createInvitation: (id: string, email: string) =>
    call(() =>
      client.POST("/admin/organisations/{id}/invitations", {
        params: { path: { id } },
        body: { email },
      }),
    ),

  /** 204, nothing in the body. */
  async revokeInvitation(id: string): Promise<ApiResult<null>> {
    try {
      const raw = await client.DELETE("/admin/invitations/{id}", { params: { path: { id } } });
      return raw.response.ok
        ? { ok: true, data: null }
        : settle({ error: raw.error, response: raw.response });
    } catch {
      return failure(0);
    }
  },

  listOrganisationAcceptances: (id: string) =>
    call(() => client.GET("/admin/organisations/{id}/acceptances", { params: { path: { id } } })),

  async downloadAcceptancePackage(
    id: string,
  ): Promise<ApiResult<{ blob: Blob; filename: string }>> {
    try {
      const raw = await client.GET("/admin/organisations/{id}/acceptance-package", {
        params: { path: { id } },
        parseAs: "blob",
      });
      if (raw.response.ok && raw.data instanceof Blob) {
        const named = /filename="([A-Za-z0-9._-]+)"/.exec(
          raw.response.headers.get("Content-Disposition") ?? "",
        );
        const filename = named?.[1] ?? "acceptance-package.zip";
        return { ok: true, data: { blob: raw.data, filename } };
      }
      return settle({ error: raw.error, response: raw.response });
    } catch {
      return failure(0);
    }
  },
};
