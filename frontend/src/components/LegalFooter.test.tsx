// The legal footer of every page (#238): every route of the app, signed out, signed in, on a gate
// screen and in the demo, shows the privacy notice, the legal notices and the crawler contact links.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import appSource from "../App.tsx?raw";
import i18n from "../i18n";
import type { CurrentUser } from "../lib/api";
import { admin, expectNoCriticalIssues, fail, member, ok, renderApp } from "../test/utils";

// Every API function answers 503 unless a test says otherwise: the footer calls none of them, and
// each screen shows its own plain error.
const mocks = vi.hoisted(() => ({
  known: {
    getCurrentUser: vi.fn(),
    getCurrentDocument: vi.fn(),
  } as Record<string, ReturnType<typeof vi.fn>>,
}));
vi.mock("../lib/api", () => ({
  api: new Proxy(
    {},
    {
      get(_target, name: string) {
        mocks.known[name] ??= vi.fn(async () => ({
          ok: false,
          kind: "unavailable",
          status: 503,
          errors: [],
        }));
        return mocks.known[name];
      },
    },
  ),
  setUnauthorizedHandler: vi.fn(),
}));

const known = (name: string) => {
  const mock = mocks.known[name];
  if (!mock) throw new Error(`no mock named ${name}`);
  return mock;
};
const signedOut = () => known("getCurrentUser").mockResolvedValue(fail("unauthorized", 401));
const signedInAs = (user: CurrentUser) => known("getCurrentUser").mockResolvedValue(ok(user));

type Visit = { path: string; user: CurrentUser | null };

const toActivate: CurrentUser = { ...member, organisation_acceptance_required: "activation" };
const toAcceptRules: CurrentUser = { ...member, account_rules_acceptance_required: true };

// One visit per route of App.tsx (the check below fails when a route is added without one).
const VISITS: Record<string, Visit> = {
  "/login": { path: "/login", user: null },
  "/invitations": { path: "/invitations?token=placeholder-token", user: null },
  "/invitations/*": { path: "/invitations/placeholder-token", user: null },
  "/demo": { path: "/demo", user: null },
  "/demo/profiles": { path: "/demo/profiles", user: null },
  ":profileId": { path: "/demo/profiles/33333333-3333-4333-8333-333333333333", user: null },
  "/demo/compare": { path: "/demo/compare?ids=a,b", user: null },
  CRAWLER_CONTACT_PATH: { path: "/crawler", user: null },
  "LEGAL_DOCUMENT_PATHS.privacy_notice": { path: "/legal/privacy-notice", user: null },
  "LEGAL_DOCUMENT_PATHS.legal_notices": { path: "/legal/legal-notices", user: null },
  "/": { path: "/", user: member },
  ACTIVATION_PATH: { path: "/activation", user: toActivate },
  ACCOUNT_RULES_PATH: { path: "/account-rules", user: toAcceptRules },
  ORGANISATION_PATH: { path: "/organisation", user: member },
  "/workspace": { path: "/workspace", user: member },
  "/profiles/:profileId": {
    path: "/profiles/44444444-4444-4444-8444-444444444444",
    user: member,
  },
  "/profiles/new": { path: "/profiles/new", user: member },
  "/profiles/new/:sessionId": {
    path: "/profiles/new/55555555-5555-4555-8555-555555555555",
    user: member,
  },
  "/profiles/:profileId/run": {
    path: "/profiles/44444444-4444-4444-8444-444444444444/run",
    user: member,
  },
  "/compare": { path: "/compare?runs=a,b", user: member },
  "/admin": { path: "/admin", user: admin },
  "*": { path: "/no-such-page", user: null },
};

/** The route paths declared in App.tsx, as written (a literal or a constant). */
function declaredRoutes(): string[] {
  const found = [...appSource.matchAll(/path=(?:"([^"]+)"|\{([A-Za-z_.]+)\})/g)];
  return found.map((match) => match[1] ?? match[2] ?? "");
}

const footer = () => screen.getByRole("contentinfo");
const legal = () => within(footer()).getByRole("navigation");

beforeEach(async () => {
  vi.clearAllMocks();
  await i18n.changeLanguage("en");
  signedOut();
  known("getCurrentDocument").mockResolvedValue(fail("unavailable", 503));
});

afterEach(async () => {
  // Let every screen finish its own loading before the next test (no update after teardown).
  await waitFor(() => expect(document.querySelector(".loading")).toBeNull());
});

describe("legal footer", () => {
  it("has a visit for every route of the app", () => {
    const routes = declaredRoutes();
    expect(routes.length).toBeGreaterThanOrEqual(22);
    expect(routes.filter((route) => !(route in VISITS))).toEqual([]);
  });

  for (const [route, visit] of Object.entries(VISITS)) {
    it(`is on ${route} (${visit.path}, ${visit.user ? visit.user.role : "signed out"})`, async () => {
      if (visit.user) signedInAs(visit.user);
      renderApp(visit.path);
      // Once the session is known, the page asked for (or its redirect) is shown with the footer.
      await waitFor(() => expect(known("getCurrentUser")).toHaveBeenCalled());
      const nav = await waitFor(legal);
      expect(nav.getAttribute("aria-label")).toBe("Legal");
      const links = within(nav).getAllByRole("link");
      expect(links.map((link) => [link.textContent, link.getAttribute("href")])).toEqual([
        ["Privacy notice", "/legal/privacy-notice"],
        ["Legal notices", "/legal/legal-notices"],
        ["Crawler contact", "/crawler"],
      ]);
    });
  }

  it("is in the UI language", async () => {
    await i18n.changeLanguage("fr");
    renderApp("/login");
    const nav = await waitFor(legal);
    expect(nav.getAttribute("aria-label")).toBe("Informations légales");
    expect(
      within(nav)
        .getAllByRole("link")
        .map((link) => link.textContent),
    ).toEqual(["Politique de confidentialité", "Mentions légales", "Contact robot d’indexation"]);
  });

  it("opens each page with the keyboard alone, signed out, without being sent to sign in", async () => {
    known("getCurrentDocument").mockResolvedValue(fail("not_found", 404));
    const user = userEvent.setup();
    renderApp("/demo");
    await waitFor(legal);
    within(legal()).getByRole("link", { name: "Privacy notice" }).focus();
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("heading", { name: "Privacy notice", level: 1 })).toBeTruthy();
    expect(screen.getByTestId("where").textContent).toBe("/legal/privacy-notice");
    expect(await screen.findByText("Not yet published.")).toBeTruthy();

    within(legal()).getByRole("link", { name: "Crawler contact" }).focus();
    await user.keyboard("{Enter}");
    expect(screen.getByTestId("where").textContent).toBe("/crawler");
    expect(await screen.findByRole("alert")).toBeTruthy(); // the API answers 503 here
  });

  it("passes the accessibility check (axe, no critical issue) in English and in French", async () => {
    for (const language of ["en", "fr"] as const) {
      await i18n.changeLanguage(language);
      const view = renderApp("/login");
      await waitFor(legal);
      await expectNoCriticalIssues(view.container);
      view.unmount();
    }
  });
});
