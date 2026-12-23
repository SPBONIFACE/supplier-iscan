import type { CurrentUser } from "../lib/api";

export const LOGIN_PATH = "/login";

export const INVITATION_PATH = "/invitations";

/**
 * The crawler contact page (#238). It must be the path of CRAWLER_CONTACT_URL, the address the
 * crawler's User-Agent carries (backend/tests/test_crawler_contact.py checks both against each other).
 */
export const CRAWLER_CONTACT_PATH = "/crawler";

/** The published privacy notice and legal notices (#238), linked from the footer of every page. */
export const LEGAL_DOCUMENT_PATHS = {
  privacy_notice: "/legal/privacy-notice",
  legal_notices: "/legal/legal-notices",
} as const;
export type LegalDocumentKind = keyof typeof LEGAL_DOCUMENT_PATHS;

const withoutTrailingSlash = (pathname: string): string =>
  pathname.length > 1 && pathname.endsWith("/") ? pathname.slice(0, -1) : pathname;

export const isPublicPath = (pathname: string): boolean =>
  pathname === LOGIN_PATH ||
  pathname === INVITATION_PATH ||
  pathname.startsWith(`${INVITATION_PATH}/`) ||
  pathname === "/demo" ||
  pathname.startsWith("/demo/") ||
  withoutTrailingSlash(pathname) === CRAWLER_CONTACT_PATH ||
  pathname.startsWith("/legal/");

/** Login URL that brings the user back to `target` after signing in. */
export const loginUrl = (target: string): string =>
  target === "/" ? LOGIN_PATH : `${LOGIN_PATH}?next=${encodeURIComponent(target)}`;

/** Only same-site, in-app paths are accepted as a return target (no open redirect). */
export function safeNext(value: string | null): string | null {
  if (!value?.startsWith("/") || value.startsWith("//") || value.includes("\\")) return null;
  // Tabs, newlines and other control characters are never part of an in-app path.
  // biome-ignore lint/suspicious/noControlCharactersInRegex: rejecting them is the point
  if (/[\u0000-\u001f\u007f]/.test(value)) return null;
  return isPublicPath(value.split("?")[0] ?? value) ? null : value;
}

/** Members land in the workspace, administrators in the administrator area. */
export const homePath = (user: CurrentUser): string =>
  user.role === "admin" ? "/admin" : "/workspace";

export const ACTIVATION_PATH = "/activation";
export const ACCOUNT_RULES_PATH = "/account-rules";
/**
 * The "Data and access" page (#43). Reachable while an acceptance is pending: a member can always
 * request deletion of the organisation's data (spec § Security model).
 */
export const ORGANISATION_PATH = "/organisation";

/**
 * The screen a member must go through before any other (#41), or null. The organisation is
 * activated (or renews its acceptance) first; the account-use rules come only after. Administrators
 * and self-hosted members (the API then answers null and false) never have one.
 */
export function requiredGate(user: CurrentUser): string | null {
  if (user.role !== "member") return null;
  if (user.organisation_acceptance_required) return ACTIVATION_PATH;
  if (user.account_rules_acceptance_required) return ACCOUNT_RULES_PATH;
  return null;
}

/** The gate screen, remembering the page asked for so the member reaches it afterwards. */
export const gateUrl = (gate: string, target: string): string =>
  target === "/" ? gate : `${gate}?next=${encodeURIComponent(target)}`;
