import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { BrowserRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../../App";
import { AuthProvider } from "../../auth/AuthContext";
import { setLanguage } from "../../i18n";
import type { RunError, UsageEvent } from "../../lib/api";
import { admin, expectNoCriticalIssues, fail, member, ok, renderApp } from "../../test/utils";

const mocks = vi.hoisted(() => ({
  getCurrentUser: vi.fn(),
  listAdminOrganisations: vi.fn(),
  getAdminOrganisation: vi.fn(),
  listOrganisationAcceptances: vi.fn(),
  searchUsageEvents: vi.fn(),
  listRunErrors: vi.fn(),
  listRuns: vi.fn(),
  getOrganisation: vi.fn(),
}));
vi.mock("../../lib/api", () => ({ api: mocks, setUnauthorizedHandler: vi.fn() }));

const ORG = "33333333-3333-4333-8333-333333333333";
const RUN = "66666666-6666-4666-8666-666666666666";
const NAME = "Northwind Procurement";
const where = () => screen.getByTestId("where").textContent;

const event = (changes: Partial<UsageEvent> = {}): UsageEvent => ({
  id: RUN,
  time: "2026-10-28T10:41:00Z",
  kind: "run",
  organisation_id: ORG,
  organisation_name: NAME,
  user_email: "buyer@example.test",
  run_id: RUN,
  run_status: "insufficient_sources",
  run_counted: false,
  run_cost_eur: "0.92000000",
  failure: null,
  role: null,
  previous_config_id: null,
  new_config_id: null,
  ...changes,
});
const noRun = { run_id: null, run_status: null, run_counted: null, run_cost_eur: null };
const events = [
  event(),
  event({ ...noRun, id: "e2", kind: "login" }),
  event({ ...noRun, id: "e3", kind: "login_failed", failure: "wrong_password" }),
  event({
    ...noRun,
    id: "e4",
    kind: "login_failed",
    failure: "unknown_account",
    organisation_id: null,
    organisation_name: null,
    user_email: null,
  }),
];
const page = (rows = events, changes = {}) =>
  ok({ events: rows, total: rows.length, next_cursor: null as string | null, ...changes });

const runError = (changes: Partial<RunError> = {}): RunError => ({
  run_id: RUN,
  status: "paused",
  time: "2026-10-27T11:20:00Z",
  organisation_id: ORG,
  organisation_name: NAME,
  provider: "google",
  config_id: "gemini-flash-old",
  code: "configuration_not_approved",
  ...changes,
});
const unrecorded = runError({
  run_id: "77777777-7777-4777-8777-777777777777",
  status: "failed",
  time: null,
  provider: null,
  config_id: null,
  code: null,
});
const errorPage = (rows = [runError(), unrecorded], changes = {}) =>
  ok({
    errors: rows,
    total: rows.length,
    next_cursor: null as string | null,
    organisation_name: null as string | null,
    unapproved_paused: 1,
    ...changes,
  });

const organisation = {
  id: ORG,
  name: NAME,
  status: "active" as const,
  seat_limit: 5,
  profile_quota: null,
  access_period_days: 90,
  access_ends_at: null,
  access_ended: false,
  member_count: 1,
  profiles_used: 1,
  llm_cost_month_eur: "1",
  errors_7_days: 2,
  created_at: "2026-09-01T00:00:00Z",
};
const overview = (errors = 2) =>
  ok({
    summary: {
      llm_cost_month_eur: "1",
      monthly_cap_eur: null,
      runs_month: 1,
      insufficient_sources_month: 0,
      errors_7_days: errors,
    },
    organisations: [{ ...organisation, errors_7_days: errors }],
  });

beforeEach(() => {
  mocks.getCurrentUser.mockResolvedValue(ok(admin));
  mocks.listAdminOrganisations.mockResolvedValue(overview());
  mocks.listOrganisationAcceptances.mockResolvedValue(ok({ acceptances: [] }));
  mocks.searchUsageEvents.mockResolvedValue(page());
  mocks.listRunErrors.mockResolvedValue(errorPage());
  mocks.listRuns.mockResolvedValue(ok([]));
});

afterEach(async () => {
  vi.clearAllMocks();
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState(null, "", "/");
  await setLanguage("en");
});

const table = () => screen.findByRole("table");
const cells = (row: HTMLElement) =>
  within(row)
    .getAllByRole("cell")
    .map((cell) => cell.textContent);
const lastSearch = () => mocks.searchUsageEvents.mock.calls.at(-1)?.[0];
const current = () =>
  within(screen.getByRole("navigation", { name: /main|principale/i }))
    .getAllByRole("link")
    .filter((link) => link.getAttribute("aria-current") === "page")
    .map((link) => link.textContent);

function assertLabelledCells(found: HTMLElement) {
  const headers = within(found)
    .getAllByRole("columnheader")
    .map((header) => header.textContent);
  for (const row of within(found).getAllByRole("row").slice(1)) {
    const labels = within(row)
      .getAllByRole("cell")
      .map((cell) => cell.getAttribute("data-label"));
    expect(labels).toEqual(headers);
  }
  // The header row is hidden below 760px: it holds nothing that can take focus.
  expect(found.querySelector("thead button, thead a, thead [tabindex]")).toBeNull();
}

describe("usage log", () => {
  it("shows runs, logins and failed logins", async () => {
    const { container } = renderApp("/admin/usage-log");
    const rows = within(await table()).getAllByRole("row");
    expect(cells(rows[1] as HTMLElement)).toEqual([
      "Oct 28, 2026, 10:41 UTC",
      NAME,
      "buyer@example.test",
      "Run",
      `${RUN} · Insufficient sources · not counted · €0.92`,
    ]);
    expect(cells(rows[3] as HTMLElement).slice(3)).toEqual(["Failed login", "wrong password"]);
    expect(cells(rows[4] as HTMLElement)).toEqual([
      "Oct 28, 2026, 10:41 UTC",
      "—",
      "—",
      "Failed login",
      "unknown account: email not registered",
    ]);
    expect(screen.getByText("4 of 4 events").getAttribute("role")).toBe("status");
    expect(screen.queryByRole("button", { name: "Next page" })).toBeNull();
    expect(current()).toEqual(["Usage log"]);
    assertLabelledCells(await table());
    expect(lastSearch()).toEqual({});
    await expectNoCriticalIssues(container);
  });

  it("filters by keyboard, keeping the email out of the URL, history and storage", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/admin/usage-log");
    render(
      <BrowserRouter>
        <AuthProvider>
          <App />
        </AuthProvider>
      </BrowserRouter>,
    );
    await table();
    await user.selectOptions(screen.getByLabelText("Organisation"), ORG);
    await user.selectOptions(screen.getByLabelText("Kind"), "login");
    await user.type(screen.getByLabelText("From"), "2026-10-21");
    await user.type(screen.getByLabelText("To"), "2026-10-28");
    await user.type(screen.getByLabelText("User"), "secret.person{Enter}");

    await waitFor(() =>
      expect(lastSearch()).toEqual({
        organisation_id: ORG,
        email: "secret.person",
        kind: "login",
        from: "2026-10-21",
        to: "2026-10-28",
      }),
    );
    const { href } = window.location;
    expect(href).toContain(`organisation=${ORG}&kind=login&from=2026-10-21&to=2026-10-28`);
    const kept = [href, JSON.stringify(window.history.state), JSON.stringify(localStorage)];
    expect([...kept, JSON.stringify(sessionStorage)].join()).not.toContain("secret");

    await user.click(screen.getByRole("button", { name: "Clear filters" }));
    await waitFor(() => expect(lastSearch()).toEqual({}));
    expect((screen.getByLabelText("User") as HTMLInputElement).value).toBe("");
    expect(window.location.search).toBe("");
  });

  it("restores the filters from the URL, without an email", async () => {
    renderApp("/admin/usage-log?kind=run&from=2026-10-01&cursor=abc&email=ignored");
    await table();
    expect(lastSearch()).toEqual({ kind: "run", from: "2026-10-01", cursor: "abc" });
    expect((screen.getByLabelText("Kind") as HTMLSelectElement).value).toBe("run");
    expect((screen.getByLabelText("From") as HTMLInputElement).value).toBe("2026-10-01");
    expect((screen.getByLabelText("User") as HTMLInputElement).value).toBe("");
  });

  it("pages with the cursor, and a new filter returns to page 1", async () => {
    const user = userEvent.setup();
    mocks.searchUsageEvents.mockResolvedValue(page(events, { total: 1412, next_cursor: "c2" }));
    renderApp("/admin/usage-log");
    expect(await screen.findByText("4 of 1,412 events")).toBeTruthy();
    screen.getByRole("button", { name: "Next page" }).focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(where()).toBe("/admin/usage-log?cursor=c2"));
    expect(lastSearch()).toEqual({ cursor: "c2" });

    await table();
    await user.selectOptions(screen.getByLabelText("Kind"), "run");
    await user.click(screen.getByRole("button", { name: "Apply" }));
    await waitFor(() => expect(where()).toBe("/admin/usage-log?kind=run"));
    expect(lastSearch()).toEqual({ kind: "run" });
  });

  it("shows a refused filter inline and announced, without a list", async () => {
    mocks.searchUsageEvents.mockResolvedValue(
      fail("validation", 422, [{ field: "to", message: "x" }]),
    );
    const { container } = renderApp("/admin/usage-log?from=2026-10-28&to=2026-10-01");
    expect((await screen.findByRole("alert")).textContent).toContain("a filter is not valid");
    const to = screen.getByLabelText("To");
    expect(to.getAttribute("aria-invalid")).toBe("true");
    const described = document.getElementById(to.getAttribute("aria-describedby") ?? "");
    expect(described?.textContent).toContain("not before");
    expect(screen.queryByRole("table")).toBeNull();
    await expectNoCriticalIssues(container);
  });

  it.each([
    ["the empty state", () => page([]), "No event matches these filters."],
    ["a plain error with retry", () => fail("unavailable", 503), "could not be loaded"],
  ])("shows %s", async (_, answer, text) => {
    mocks.searchUsageEvents.mockResolvedValue(answer());
    const { container } = renderApp("/admin/usage-log");
    expect(await screen.findByText(new RegExp(text))).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
    await expectNoCriticalIssues(container);
  });

  it("retries after a failure, and after the organisations could not be read", async () => {
    const user = userEvent.setup();
    mocks.searchUsageEvents.mockResolvedValueOnce(fail("unavailable", 503));
    mocks.listAdminOrganisations.mockResolvedValueOnce(fail("unavailable", 503));
    renderApp("/admin/usage-log");
    await screen.findByText(/list of organisations could not be loaded/);
    for (const retry of screen.getAllByRole("button", { name: "Try again" }))
      await user.click(retry);
    expect(await table()).toBeTruthy();
    expect(await screen.findByRole("option", { name: NAME })).toBeTruthy();
  });

  it("is in French, filled, empty and in error", async () => {
    await setLanguage("fr");
    const filled = renderApp("/admin/usage-log");
    await table();
    expect(screen.getAllByText("28/10/2026 10:41 UTC")).toHaveLength(4);
    expect(screen.getByText(/non décomptée · 0,92/)).toBeTruthy();
    expect(screen.getByText("4 sur 4 événements")).toBeTruthy();
    expect(current()).toEqual(["Journal d’utilisation"]);
    await expectNoCriticalIssues(filled.container);
    filled.unmount();

    for (const [answer, text] of [
      [page([]), /Aucun événement/],
      [fail("validation", 422, [{ field: "email", message: "x" }]), /un filtre n’est pas valide/],
      [fail("unavailable", 503), /n’a pas pu être chargée/],
    ] as const) {
      mocks.searchUsageEvents.mockResolvedValue(answer);
      const shown = renderApp("/admin/usage-log");
      expect(await screen.findByText(text)).toBeTruthy();
      await expectNoCriticalIssues(shown.container);
      shown.unmount();
    }
  });
});

const emailAndCursor = () =>
  mocks.searchUsageEvents.mockResolvedValue(page(events, { total: 60, next_cursor: "c2" }));
const requests = () => mocks.searchUsageEvents.mock.calls.map(([body]) => body);
const inBrowser = async (path: string) => {
  window.history.replaceState(null, "", path);
  const view = render(
    <BrowserRouter>
      <AuthProvider>
        <App />
      </AuthProvider>
    </BrowserRouter>,
  );
  await table();
  return view;
};
const url = () => `${window.location.pathname}${window.location.search}`;
/** Waits for exactly these requests since the last reset, then for the list. */
const sent = async (...expected: object[]) => {
  await waitFor(() => expect(requests()).toEqual(expected));
  await table();
  expect(requests()).toEqual(expected);
  mocks.searchUsageEvents.mockClear();
};
const press = async (name: string) => userEvent.click(await screen.findByRole("button", { name }));
const applyEmail = async (email: string) => {
  const field = screen.getByLabelText("User");
  await userEvent.clear(field);
  await userEvent.type(field, `${email}{Enter}`);
};

describe("usage log pages and history", () => {
  it("keeps the page of an email filter out of the URL: a reload gives page 1", async () => {
    emailAndCursor();
    const view = await inBrowser("/admin/usage-log");
    mocks.searchUsageEvents.mockClear();
    await applyEmail("buyer");
    await sent({ email: "buyer" });
    await press("Next page");
    await sent({ email: "buyer", cursor: "c2" });
    expect(url()).toBe("/admin/usage-log");
    expect(JSON.stringify(window.history.state)).not.toContain("buyer");

    view.unmount();
    await inBrowser(url());
    await sent({});
  });

  it("sends one request on Apply and on Clear from page 2", async () => {
    emailAndCursor();
    await inBrowser("/admin/usage-log?cursor=c2");
    mocks.searchUsageEvents.mockClear();
    await applyEmail("buyer");
    await sent({ email: "buyer" });

    await press("Next page");
    await sent({ email: "buyer", cursor: "c2" });
    await userEvent.selectOptions(screen.getByLabelText("Kind"), "login");
    await press("Apply");
    await sent({ email: "buyer", kind: "login" });

    await press("Next page");
    await sent({ email: "buyer", kind: "login", cursor: "c2" });
    await press("Apply");
    await sent({ email: "buyer", kind: "login" });

    await press("Next page");
    await sent({ email: "buyer", kind: "login", cursor: "c2" });
    await press("Clear filters");
    await sent({});

    await press("Next page");
    await sent({ cursor: "c2" });
    await press("Clear filters");
    await sent({});
    await press("Next page");
    await sent({ cursor: "c2" });
    await userEvent.selectOptions(screen.getByLabelText("Kind"), "run");
    await press("Apply");
    await sent({ kind: "run" });
  });

  it("adds no history entry for a new email, and Back never brings another page", async () => {
    emailAndCursor();
    await inBrowser("/admin/usage-log");
    await userEvent.selectOptions(screen.getByLabelText("Kind"), "login");
    await press("Apply");
    await table();
    await press("Next page");
    await table();
    const { length } = window.history;
    mocks.searchUsageEvents.mockClear();

    await applyEmail("one");
    await sent({ email: "one", kind: "login" });
    await applyEmail("two");
    await sent({ email: "two", kind: "login" });
    expect(window.history.length).toBe(length);
    expect(url()).toBe("/admin/usage-log?kind=login");

    // Back past both entries of these filters: other filters, and no page in the request.
    window.history.go(-2);
    await sent({ email: "two" });
    expect(url()).toBe("/admin/usage-log");
  });

  it("ignores the page of a history entry while an email is applied", async () => {
    emailAndCursor();
    await inBrowser("/admin/usage-log");
    await press("Next page"); // ?cursor=c2, of the unfiltered list
    await table();
    await userEvent.selectOptions(screen.getByLabelText("Kind"), "run");
    await press("Apply");
    await table();
    mocks.searchUsageEvents.mockClear();
    await applyEmail("buyer");
    await sent({ email: "buyer", kind: "run" });

    window.history.back();
    await sent({ email: "buyer" });
    await waitFor(() => expect(url()).toBe("/admin/usage-log"));
    window.history.forward();
    await sent({ email: "buyer", kind: "run" });
  });

  it("never shows a late answer to an older request", async () => {
    let answerFirst: (value: unknown) => void = () => {};
    mocks.searchUsageEvents.mockReturnValueOnce(
      new Promise((resolve) => {
        answerFirst = resolve;
      }),
    );
    renderApp("/admin/usage-log");
    await screen.findByText("Loading…", { selector: '[role="status"]' });
    mocks.searchUsageEvents.mockResolvedValue(page([events[1] as UsageEvent]));
    await userEvent.selectOptions(screen.getByLabelText("Kind"), "login");
    await press("Apply");
    await screen.findByText("1 of 1 event");
    answerFirst(page(events));
    await new Promise((resolve) => setTimeout(resolve));
    expect(screen.getByText("1 of 1 event")).toBeTruthy();
    expect(within(screen.getByRole("table")).getAllByRole("row")).toHaveLength(2);
  });

  it.each([
    ["/admin/usage-log", mocks.searchUsageEvents, page(events), page([]), "4 of 4 events"],
    ["/admin/errors", mocks.listRunErrors, errorPage(), errorPage([]), "2 of 2 errors"],
  ] as const)(
    "%s keeps one status region and changes its text",
    async (path, mock, full, none, count) => {
      let answer: (value: unknown) => void = () => {};
      mock.mockReturnValueOnce(
        new Promise((resolve) => {
          answer = resolve;
        }),
      );
      const view = renderApp(path);
      const region = await screen.findByText("Loading…", { selector: '[role="status"]' });
      answer({ ...full, data: { ...full.data, next_cursor: "c2" } });
      await waitFor(() => expect(region.textContent).toBe(count));
      mock.mockResolvedValue(none);
      await press("Next page");
      await waitFor(() => expect(region.textContent).toMatch(/^No /));
      expect(view.container.contains(region)).toBe(true);
    },
  );
});

describe("errors", () => {
  it("lists codes with fixed reasons, the banner and what was not recorded", async () => {
    const { container } = renderApp("/admin/errors");
    const rows = within(await table()).getAllByRole("row");
    expect(cells(rows[1] as HTMLElement).slice(0, 6)).toEqual([
      "Oct 27, 2026, 11:20 UTC",
      NAME,
      RUN,
      "google",
      "gemini-flash-old",
      "configuration_not_approved",
    ]);
    expect(cells(rows[1] as HTMLElement)[6]).toContain("not in the approved list");
    expect(cells(rows[2] as HTMLElement).filter((text) => text === "not recorded")).toHaveLength(3);
    expect(screen.getByRole("heading", { level: 2 }).textContent).toBe(
      "Failed in the last 7 days, and paused now",
    );
    expect(screen.getByText("1 run paused: provider configuration not approved.")).toBeTruthy();
    const main = within(screen.getByRole("main"));
    expect(main.getByRole("link", { name: "Provider settings" }).getAttribute("href")).toBe(
      "/admin/provider-settings",
    );
    expect(main.getByText(/enabled and verified again/)).toBeTruthy();
    expect(current()).toEqual(["Errors"]);
    assertLabelledCells(await table());
    expect(mocks.listRunErrors).toHaveBeenLastCalledWith({});
    await expectNoCriticalIssues(container);
  });

  it("names the organisation filtered on, offers all, and pages", async () => {
    const user = userEvent.setup();
    mocks.listRunErrors.mockResolvedValue(
      errorPage([runError()], {
        total: 60,
        next_cursor: "c2",
        organisation_name: NAME,
        unapproved_paused: 0,
      }),
    );
    renderApp(`/admin/errors?organisation=${ORG}`);
    expect(await screen.findByText(`Organisation: ${NAME}.`)).toBeTruthy();
    expect(screen.getByText("1 of 60 errors")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Next page" }));
    await waitFor(() =>
      expect(mocks.listRunErrors).toHaveBeenLastCalledWith({
        organisation_id: ORG,
        cursor: "c2",
      }),
    );
    await user.click(screen.getByRole("link", { name: "All organisations" }));
    await waitFor(() => expect(where()).toBe("/admin/errors"));
    expect(mocks.listRunErrors).toHaveBeenLastCalledWith({});
  });

  it.each(["en", "fr"] as const)("has empty, refused and failed states in %s", async (language) => {
    await setLanguage(language);
    const fr = language === "fr";
    for (const [answer, text] of [
      [errorPage([], { unapproved_paused: 0 }), fr ? /Aucune analyse/ : /No run failed/],
      [
        fail("validation", 422, [{ field: "cursor", message: "x" }]),
        fr ? /adresse n’est pas valide/ : /address is not valid/,
      ],
      [fail("unavailable", 503), fr ? /n’a pas pu être chargée/ : /could not be loaded/],
    ] as const) {
      mocks.listRunErrors.mockResolvedValue(answer);
      const shown = renderApp("/admin/errors");
      expect(await screen.findByText(text)).toBeTruthy();
      expect(screen.queryByRole("table")).toBeNull();
      await expectNoCriticalIssues(shown.container);
      shown.unmount();
    }
  });

  it("is in French with the banner", async () => {
    await setLanguage("fr");
    const { container } = renderApp("/admin/errors");
    await table();
    expect(screen.getByText(/1 analyse en pause/)).toBeTruthy();
    expect(screen.getByText(/liste approuvée/)).toBeTruthy();
    expect(screen.getAllByText("non enregistré")).toHaveLength(3);
    await expectNoCriticalIssues(container);
  });
});

describe("counts and access", () => {
  it("links every count above 0 to the errors list", async () => {
    renderApp("/admin");
    await table();
    expect(screen.getByRole("link", { name: "2 errors" }).getAttribute("href")).toBe(
      "/admin/errors",
    );
    const row = screen.getByRole("link", { name: `2 errors for ${NAME}` });
    expect(row.getAttribute("href")).toBe(`/admin/errors?organisation=${ORG}`);
    expect(current()).toEqual(["Organisations"]);
  });

  it("links the count of the detail page, and none at 0", async () => {
    mocks.getAdminOrganisation.mockResolvedValue(
      ok({
        ...organisation,
        llm_cost_total_eur: "1",
        data_deletion: null,
        invitations: [],
        members: [],
      }),
    );
    const shown = renderApp(`/admin/organisations/${ORG}`);
    expect((await screen.findByRole("link", { name: "2 errors" })).getAttribute("href")).toBe(
      `/admin/errors?organisation=${ORG}`,
    );
    expect(current()).toEqual(["Organisations"]);
    shown.unmount();

    mocks.listAdminOrganisations.mockResolvedValue(overview(0));
    renderApp("/admin");
    await table();
    expect(screen.queryByRole("link", { name: /error/ })?.textContent ?? "Errors").toBe("Errors");
  });

  it.each(["/admin/usage-log", "/admin/errors"])("%s is not found for a member", async (path) => {
    mocks.getCurrentUser.mockResolvedValue(ok(member));
    renderApp(path);
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeTruthy();
    expect(mocks.searchUsageEvents).not.toHaveBeenCalled();
    expect(mocks.listRunErrors).not.toHaveBeenCalled();
  });

  it("sends a signed-out visitor to sign in, remembering the page", async () => {
    mocks.getCurrentUser.mockResolvedValue(fail("unauthorized", 401));
    renderApp(`/admin/errors?organisation=${ORG}`);
    await waitFor(() =>
      expect(where()).toBe(
        `/login?next=${encodeURIComponent(`/admin/errors?organisation=${ORG}`)}`,
      ),
    );
  });
});
