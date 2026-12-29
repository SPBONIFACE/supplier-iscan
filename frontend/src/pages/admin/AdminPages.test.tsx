import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { BrowserRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../../App";
import { AuthProvider } from "../../auth/AuthContext";
import { setLanguage } from "../../i18n";
import type { AdminOrganisation, AdminOrganisationDetail } from "../../lib/api";
import { admin, expectNoCriticalIssues, fail, member, ok, renderApp } from "../../test/utils";

const mocks = vi.hoisted(() => ({
  getCurrentUser: vi.fn(),
  listAdminOrganisations: vi.fn(),
  getAdminOrganisation: vi.fn(),
  listOrganisationAcceptances: vi.fn(),
  createOrganisation: vi.fn(),
  createInvitation: vi.fn(),
  revokeInvitation: vi.fn(),
  extendOrganisationAccess: vi.fn(),
  downloadAcceptancePackage: vi.fn(),
  listRuns: vi.fn(),
  getOrganisation: vi.fn(),
}));
const saveFile = vi.hoisted(() => vi.fn());

vi.mock("../../lib/api", () => ({ api: mocks, setUnauthorizedHandler: vi.fn() }));
vi.mock("../../lib/saveFile", () => ({ saveFile }));

const ID = "33333333-3333-4333-8333-333333333333";
const LINK = "https://iscan.example/invitations#example-token-not-real";
const where = () => screen.getByTestId("where").textContent;
const refusal = (invitationReason: string) => ({ ...fail("conflict", 409), invitationReason });

const organisation = (changes: Partial<AdminOrganisation> = {}): AdminOrganisation => ({
  id: ID,
  name: "Northwind Procurement",
  status: "active",
  seat_limit: 5,
  profile_quota: null,
  access_period_days: 90,
  access_ends_at: "2099-03-31T23:59:59Z",
  access_ended: false,
  member_count: 2,
  profiles_used: 3,
  llm_cost_month_eur: "38.20000000",
  errors_7_days: 1,
  created_at: "2026-09-01T00:00:00Z",
  ...changes,
});

const REPRESENTATIVE = "44444444-4444-4444-8444-444444444444";
const invitation = (changes = {}) => ({
  id: "55555555-5555-4555-8555-555555555555",
  email: "pending@example.test",
  status: "pending" as const,
  created_at: "2026-10-26T00:00:00Z",
  expires_at: "2026-11-04T00:00:00Z",
  ...changes,
});
const detail = (changes: Partial<AdminOrganisationDetail> = {}): AdminOrganisationDetail => ({
  ...organisation(),
  llm_cost_total_eur: "211.40000000",
  data_deletion: null,
  invitations: [
    invitation(),
    invitation({ id: "i2", email: "used@example.test", status: "used" }),
    invitation({ id: "i3", email: "old@example.test", status: "expired" }),
  ],
  members: [
    { id: REPRESENTATIVE, email: "rep@example.test", role: "member", last_login_at: null },
    {
      id: "m2",
      email: "other@example.test",
      role: "member",
      last_login_at: "2026-10-27T08:00:00Z",
    },
  ],
  ...changes,
});
const acceptance = {
  id: "a1",
  kind: "organisation",
  organisation_id: ID,
  user_id: REPRESENTATIVE,
  legal_entity: { legal_name: "Northwind SAS", country: "FR", registration_id: null },
  authority_statement: "I have authority.",
  document_version_ids: ["d1"],
  language: "en",
  accepted_at: "2026-09-02T10:00:00Z",
};
const summary = {
  llm_cost_month_eur: "55.05000000",
  monthly_cap_eur: null,
  runs_month: 41,
  insufficient_sources_month: 2,
  errors_7_days: 3,
};
const list = (organisations: AdminOrganisation[]) => ok({ organisations, summary });

beforeEach(() => {
  for (const mock of Object.values(mocks)) mock.mockReset();
  saveFile.mockReset();
  mocks.getCurrentUser.mockResolvedValue(ok(admin));
  mocks.listAdminOrganisations.mockResolvedValue(list([organisation()]));
  mocks.getAdminOrganisation.mockResolvedValue(ok(detail()));
  mocks.listOrganisationAcceptances.mockResolvedValue(ok({ acceptances: [acceptance] }));
});

afterEach(() => {
  vi.useRealTimers();
});

const heading = (name: string) => screen.findByRole("heading", { name, level: 1 });
const rowNames = () =>
  within(screen.getByRole("table"))
    .getAllByRole("link")
    .filter((link) => link.closest("td.name"))
    .map((link) => link.textContent);
const noStorage = () => {
  const stored = JSON.stringify([window.localStorage, window.sessionStorage, window.history.state]);
  expect(stored).not.toContain("example-token");
  expect(where()).not.toContain("example-token");
};

describe("shell and access", () => {
  it("shows the administration area with its five entries", async () => {
    renderApp("/admin");
    await heading("Organisations");
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(
      within(nav)
        .getAllByRole("link")
        .map((link) => link.textContent),
    ).toEqual(["Organisations", "Usage log", "Errors", "Provider settings", "Profiles"]);
    expect(
      within(nav).getByRole("link", { name: "Organisations" }).getAttribute("aria-current"),
    ).toBe("page");
    expect(screen.getByRole("link", { name: /Supplier iScan/ }).textContent).toContain(
      "Administration",
    );
  });

  it.each([
    "/admin",
    "/admin/organisations/new",
    `/admin/organisations/${ID}`,
    `/admin/organisations/${ID}/invite`,
    `/admin/organisations/${ID}/extend`,
    "/admin/anything",
  ])("shows a member the not-found page at %s", async (path) => {
    mocks.getCurrentUser.mockResolvedValue(ok(member));
    renderApp(path);
    await heading("Page not found");
    expect(mocks.listAdminOrganisations).not.toHaveBeenCalled();
    expect(mocks.getAdminOrganisation).not.toHaveBeenCalled();
    expect(screen.queryByRole("link", { name: "Organisations" })).toBeNull();
  });

  it("sends a signed-out visitor to sign in, remembering the page", async () => {
    mocks.getCurrentUser.mockResolvedValue(fail("unauthorized", 401));
    renderApp(`/admin/organisations/${ID}`);
    await heading("Sign in");
    expect(where()).toBe(`/login?next=${encodeURIComponent(`/admin/organisations/${ID}`)}`);
  });
});

describe("overview", () => {
  it("shows the figures, the rows and unlimited limits, and sorts by keyboard", async () => {
    mocks.listAdminOrganisations.mockResolvedValue(
      list([
        organisation(),
        organisation({
          id: "o2",
          name: "Atelier 株式会社",
          status: "pending_activation",
          access_ends_at: null,
          seat_limit: null,
          member_count: 0,
          llm_cost_month_eur: "0",
        }),
        organisation({ id: "o3", name: "Zulu", access_ends_at: null, access_ended: false }),
        organisation({ id: "o4", name: "Old", access_ended: true }),
      ]),
    );
    const user = userEvent.setup();
    const view = renderApp("/admin");
    await heading("Organisations");
    await screen.findByText("€55.05 · no cap");
    expect(screen.getByText("41 · 2 insufficient sources, not counted")).toBeTruthy();
    expect(screen.getByText("3 errors")).toBeTruthy();
    expect(screen.getByText("4 · 1 pending activation")).toBeTruthy();
    expect(screen.getByText(/failed runs in the last 7 days and runs paused now/i)).toBeTruthy();
    expect(screen.getByText("0 of unlimited")).toBeTruthy();
    expect(screen.getByText("From activation")).toBeTruthy();
    expect(screen.getByText("No end date")).toBeTruthy();
    expect(screen.getByText("Access ended")).toBeTruthy();
    expect(screen.getByText("Pending activation")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "1" })).toBeNull();
    expect(rowNames()).toEqual(["Atelier 株式会社", "Northwind Procurement", "Old", "Zulu"]);

    const name = screen.getByRole("columnheader", { name: /Organisation/ });
    expect(name.getAttribute("aria-sort")).toBe("ascending");
    within(name).getByRole("button").focus();
    await user.keyboard("{Enter}");
    expect(name.getAttribute("aria-sort")).toBe("descending");
    expect(rowNames()[0]).toBe("Zulu");
    screen.getByRole("button", { name: /LLM cost/ }).focus();
    await user.keyboard(" ");
    expect(rowNames()[0]).toBe("Atelier 株式会社");
    expect(name.getAttribute("aria-sort")).toBeNull();
    await expectNoCriticalIssues(view.container);
  });

  it("shows the empty state", async () => {
    mocks.listAdminOrganisations.mockResolvedValue(list([]));
    const view = renderApp("/admin");
    expect(await screen.findByRole("heading", { name: "No organisation yet" })).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
    await expectNoCriticalIssues(view.container);
  });

  it("shows a plain error with retry, and no figure", async () => {
    mocks.listAdminOrganisations.mockResolvedValueOnce(fail("unavailable", 503));
    const user = userEvent.setup();
    renderApp("/admin");
    expect((await screen.findByRole("alert")).textContent).toContain("could not be loaded");
    expect(screen.queryByText(/€/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByRole("table");
  });

  it("is in French, with the French formats", async () => {
    await setLanguage("fr");
    renderApp("/admin");
    await screen.findByRole("table");
    expect(screen.getByText("31/03/2099")).toBeTruthy();
    expect(screen.getByText(/38,20\s€/)).toBeTruthy();
    expect(screen.getByText("3 sur illimité")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Créer une organisation" })).toBeTruthy();
  });
});

describe("organisation detail", () => {
  it("shows the header, figures, invitations and members", async () => {
    const view = renderApp(`/admin/organisations/${ID}`);
    await heading("Northwind Procurement");
    expect(screen.getByText("Activated Sep 2, 2026 · legal entity Northwind SAS")).toBeTruthy();
    expect(screen.getByText(/€38\.20 in .* · €211\.40 in total/)).toBeTruthy();
    expect(screen.getByText("Representative · accepted terms Sep 2, 2026")).toBeTruthy();
    expect(screen.getByText("Member")).toBeTruthy();
    expect(screen.getByText("Never")).toBeTruthy();
    expect(screen.getByText("None")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: /^Revoke…/ })).toHaveLength(1);
    await expectNoCriticalIssues(view.container);
  });

  it("shows the not-found page for an unknown organisation", async () => {
    mocks.getAdminOrganisation.mockResolvedValue(fail("not_found", 404));
    mocks.listOrganisationAcceptances.mockResolvedValue(fail("not_found", 404));
    renderApp(`/admin/organisations/${ID}`);
    await heading("Page not found");
  });

  it("shows no detail when the acceptances cannot be read", async () => {
    mocks.listOrganisationAcceptances.mockResolvedValue(fail("unavailable", 503));
    renderApp(`/admin/organisations/${ID}`);
    expect((await screen.findByRole("alert")).textContent).toContain("could not be loaded");
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("downloads the accepted package, and shows a plain error on a 503", async () => {
    const blob = new Blob(["zip"]);
    mocks.downloadAcceptancePackage.mockResolvedValueOnce(fail("unavailable", 503));
    mocks.downloadAcceptancePackage.mockResolvedValue(ok({ blob, filename: "p.zip" }));
    const user = userEvent.setup();
    renderApp(`/admin/organisations/${ID}`);
    const button = await screen.findByRole("button", { name: "Download accepted package" });
    await user.click(button);
    expect((await screen.findByRole("alert")).textContent).toContain("could not be downloaded");
    await user.click(button);
    await waitFor(() => expect(saveFile).toHaveBeenCalledWith(blob, "p.zip"));
  });

  it("disables the package and offers no extension before activation", async () => {
    mocks.listOrganisationAcceptances.mockResolvedValue(ok({ acceptances: [] }));
    mocks.getAdminOrganisation.mockResolvedValue(
      ok(detail({ status: "pending_activation", access_ends_at: null })),
    );
    renderApp(`/admin/organisations/${ID}`);
    const button = await screen.findByRole("button", { name: "Download accepted package" });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("Available after activation")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Extend…" })).toBeNull();
  });

  it("revokes after confirmation, with focus moved in and returned", async () => {
    mocks.revokeInvitation.mockResolvedValue(ok(null));
    const user = userEvent.setup();
    const view = renderApp(`/admin/organisations/${ID}`);
    const revoke = await screen.findByRole("button", { name: /^Revoke…/ });
    revoke.focus();
    await user.keyboard("{Enter}");
    const dialog = screen.getByRole("dialog", { name: "Revoke this invitation?" });
    expect(dialog.contains(document.activeElement)).toBe(true);
    await expectNoCriticalIssues(document.body);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(revoke);
    expect(mocks.revokeInvitation).not.toHaveBeenCalled();

    await user.keyboard("{Enter}");
    await user.click(screen.getByRole("button", { name: "Revoke invitation" }));
    const status = await screen.findByText("Invitation revoked");
    expect(status.closest('[role="status"]')).toBe(document.activeElement);
    expect(mocks.revokeInvitation).toHaveBeenCalledWith(invitation().id);
    expect(mocks.getAdminOrganisation).toHaveBeenCalledTimes(2);
    await expectNoCriticalIssues(view.container);
  });

  it("says when the invitation was used meanwhile, and reads the row again", async () => {
    mocks.revokeInvitation.mockResolvedValue(fail("conflict", 409));
    const user = userEvent.setup();
    renderApp(`/admin/organisations/${ID}`);
    await user.click(await screen.findByRole("button", { name: /^Revoke…/ }));
    mocks.getAdminOrganisation.mockResolvedValue(
      ok(detail({ invitations: [invitation({ status: "used" })] })),
    );
    await user.click(screen.getByRole("button", { name: "Revoke invitation" }));
    expect((await screen.findByRole("alert")).textContent).toContain("just been used");
    await screen.findByText("Used");
    expect(screen.queryByRole("button", { name: /^Revoke…/ })).toBeNull();
  });
});

describe("create organisation", () => {
  const fill = async (user: ReturnType<typeof userEvent.setup>) => {
    await user.type(await screen.findByLabelText("Organisation name"), "Northwind");
    await user.type(
      screen.getByLabelText("Email of the person who will accept the terms"),
      "first@example.test",
    );
  };
  const submit = () => screen.getByRole("button", { name: "Create and get the invitation link" });
  const created = ok({
    ...organisation(),
    invitation: {
      id: "i1",
      organisation_id: ID,
      email: "first@example.test",
      expires_at: "2026-11-04T18:00:00Z",
      link: LINK,
    },
  });

  it("refuses empty and malformed values without sending", async () => {
    const user = userEvent.setup();
    const view = renderApp("/admin/organisations/new");
    await user.type(await screen.findByLabelText("Seat limit"), "0");
    await user.type(screen.getByLabelText("Profile quota"), "1.5");
    await user.type(screen.getByLabelText("Access period in days"), "36501");
    await user.click(submit());
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("5 fields need your attention");
    expect(document.activeElement).toBe(alert);
    expect(screen.getByText("Error: enter the organisation name.")).toBeTruthy();
    expect(screen.getByText("Error: enter an email address.")).toBeTruthy();
    expect(screen.getByText(/1 to 36500/)).toBeTruthy();
    await user.click(within(alert).getByRole("button", { name: "Seat limit" }));
    expect(document.activeElement).toBe(screen.getByLabelText("Seat limit"));
    await user.type(screen.getByLabelText("Email of the person who will accept the terms"), "a@b");
    await user.click(submit());
    expect(screen.getByText(/enter a full email address/)).toBeTruthy();
    expect(mocks.createOrganisation).not.toHaveBeenCalled();
    await expectNoCriticalIssues(view.container);
  });

  it.each([
    [
      "a name in use",
      fail("validation", 422, [{ field: "name", message: "x" }]),
      "Error: an organisation with this name already exists.",
    ],
    [
      "an email with an account",
      refusal("email_has_account"),
      "Error: an account already exists for this email.",
    ],
    [
      "a failure",
      fail("unavailable", 503),
      "Error: the organisation could not be created. Try again.",
    ],
  ])("keeps the values after %s", async (_, answer, message) => {
    mocks.createOrganisation.mockResolvedValue(answer);
    const user = userEvent.setup();
    renderApp("/admin/organisations/new");
    await fill(user);
    await user.click(submit());
    expect(await screen.findByText(message)).toBeTruthy();
    expect((screen.getByLabelText("Organisation name") as HTMLInputElement).value).toBe(
      "Northwind",
    );
  });

  it("sends once on a double submit, then shows the link once", async () => {
    let answer: (value: unknown) => void = () => {};
    mocks.createOrganisation.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const user = userEvent.setup();
    const view = renderApp("/admin/organisations/new");
    await fill(user);
    await user.keyboard("{Enter}{Enter}");
    const sending = screen.getByRole("button", { name: "Creating…" });
    expect(sending.getAttribute("aria-disabled")).toBe("true");
    await user.click(sending);
    expect(mocks.createOrganisation).toHaveBeenCalledTimes(1);
    expect(mocks.createOrganisation).toHaveBeenCalledWith({
      name: "Northwind",
      invitation_email: "first@example.test",
      seat_limit: null,
      profile_quota: null,
      access_period_days: null,
    });
    answer(created);

    const field = (await screen.findByLabelText("Invitation link")) as HTMLInputElement;
    expect(field.value).toBe(LINK);
    expect(field.readOnly).toBe(true);
    await user.click(screen.getByRole("button", { name: "Copy link" }));
    expect(await screen.findByText("Copied")).toBeTruthy();
    expect(await navigator.clipboard.readText()).toBe(LINK);
    noStorage();
    await expectNoCriticalIssues(view.container);

    await user.click(screen.getByRole("link", { name: "Done, back to the organisation" }));
    await heading("Northwind Procurement");
    expect(screen.queryByDisplayValue(LINK)).toBeNull();
    noStorage();
  });

  it("selects the link and says so when the clipboard fails", async () => {
    mocks.createOrganisation.mockResolvedValue(created);
    const user = userEvent.setup();
    renderApp("/admin/organisations/new");
    await fill(user);
    await user.click(submit());
    const field = (await screen.findByLabelText("Invitation link")) as HTMLInputElement;
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("denied"));
    await user.click(screen.getByRole("button", { name: "Copy link" }));
    expect(await screen.findByText(/copy it by hand/)).toBeTruthy();
    expect(document.activeElement).toBe(field);
    expect([field.selectionStart, field.selectionEnd]).toEqual([0, LINK.length]);
  });
});

describe("create invitation", () => {
  const send = async (user: ReturnType<typeof userEvent.setup>, email: string) => {
    const field = await screen.findByLabelText("Email");
    await user.clear(field);
    if (email) await user.type(field, email);
    await user.click(screen.getByRole("button", { name: "Create invitation link" }));
  };

  it.each([
    ["", "Error: enter an email address."],
    ["a@b", "Error: enter a full email address, such as name@example.org."],
  ])("refuses '%s' without sending", async (email, message) => {
    const user = userEvent.setup();
    renderApp(`/admin/organisations/${ID}/invite`);
    await send(user, email);
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    expect(mocks.createInvitation).not.toHaveBeenCalled();
  });

  it.each([
    ["email_has_account", "Error: an account already exists for this email."],
    ["invitation_pending", "Error: an invitation for this email is still pending."],
    ["seat_limit_reached", "Error: the seat limit is reached."],
  ])("shows the refusal %s inline", async (reason, message) => {
    mocks.createInvitation.mockResolvedValue(refusal(reason));
    const user = userEvent.setup();
    const view = renderApp(`/admin/organisations/${ID}/invite`);
    await send(user, "new@example.test");
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe(message));
    expect(screen.getByLabelText("Email").getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByText("Note: 2 of 5 seats used, 1 invitation pending.")).toBeTruthy();
    await expectNoCriticalIssues(view.container);
  });

  it("shows the link once", async () => {
    mocks.createInvitation.mockResolvedValue(
      ok({
        id: "i9",
        organisation_id: ID,
        email: "new@example.test",
        expires_at: "2026-11-04T18:00:00Z",
        link: LINK,
      }),
    );
    const user = userEvent.setup();
    renderApp(`/admin/organisations/${ID}/invite`);
    await send(user, "new@example.test");
    expect(await screen.findByDisplayValue(LINK)).toBeTruthy();
    noStorage();
  });
});

describe("extend access", () => {
  const choose = async (user: ReturnType<typeof userEvent.setup>, date: string) => {
    const field = await screen.findByLabelText("New end of access");
    await user.clear(field);
    if (date) await user.type(field, date);
    await user.click(screen.getByRole("button", { name: "Extend access" }));
  };

  it("refuses a date that is not after the current end", async () => {
    const user = userEvent.setup();
    const view = renderApp(`/admin/organisations/${ID}/extend`);
    await choose(user, "");
    expect((await screen.findByRole("alert")).textContent).toBe("Error: choose a date.");
    await choose(user, "2099-03-31");
    expect(screen.getByRole("alert").textContent).toBe(
      "Error: choose a date after the current end of access (Mar 31, 2099).",
    );
    expect(mocks.extendOrganisationAccess).not.toHaveBeenCalled();
    await expectNoCriticalIssues(view.container);
  });

  it("refuses a past date when the access has ended", async () => {
    mocks.getAdminOrganisation.mockResolvedValue(
      ok(detail({ access_ends_at: "2020-01-01T00:00:00Z", access_ended: true })),
    );
    const user = userEvent.setup();
    renderApp(`/admin/organisations/${ID}/extend`);
    await choose(user, "2021-01-01");
    expect((await screen.findByRole("alert")).textContent).toBe(
      "Error: choose a date in the future.",
    );
    expect(mocks.extendOrganisationAccess).not.toHaveBeenCalled();
  });

  it("stores the end of the day and announces the new date", async () => {
    mocks.extendOrganisationAccess.mockResolvedValue(ok(organisation()));
    const user = userEvent.setup();
    renderApp(`/admin/organisations/${ID}/extend`);
    await choose(user, "2099-04-30");
    const status = await screen.findByText("Access extended to Apr 30, 2099.");
    expect(mocks.extendOrganisationAccess).toHaveBeenCalledWith(ID, "2099-04-30T23:59:59Z");
    expect(status.closest('[role="status"]')).toBeTruthy();
  });

  it("shows the server's refusal after a concurrent extension, with the new end", async () => {
    mocks.extendOrganisationAccess.mockImplementation(async () => {
      mocks.getAdminOrganisation.mockResolvedValue(
        ok(detail({ access_ends_at: "2099-06-30T23:59:59Z" })),
      );
      return fail("validation", 422);
    });
    const user = userEvent.setup();
    renderApp(`/admin/organisations/${ID}/extend`);
    await choose(user, "2099-04-30");
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("(Jun 30, 2099)"));
  });
});

describe("narrow screens", () => {
  // What only a browser can show: the stacked layout, and that no hidden control takes the focus.
  const labels = (table: HTMLElement) =>
    [...(table.querySelector("tbody tr")?.querySelectorAll("td") ?? [])].map((cell) =>
      cell.getAttribute("data-label"),
    );

  it("labels every cell of the overview with its column", async () => {
    renderApp("/admin");
    const table = await screen.findByRole("table");
    const headers = [...table.querySelectorAll(".sort-label")].map((one) => one.textContent);
    expect(headers).toHaveLength(7);
    expect(labels(table)).toEqual(headers);
  });

  it("labels every cell of the detail tables", async () => {
    renderApp(`/admin/organisations/${ID}`);
    await heading("Northwind Procurement");
    const [invitations, members] = screen.getAllByRole("table") as HTMLElement[];
    expect(labels(invitations as HTMLElement)).toEqual([
      "Email",
      "Status",
      "Created",
      "Expires",
      "Actions",
    ]);
    expect(labels(members as HTMLElement)).toEqual(["Email", "Role", "Last sign-in"]);
  });
});

describe("a NUL character", () => {
  const NUL = String.fromCharCode(0);

  it("is refused in the name and the email with a message on each", async () => {
    const user = userEvent.setup();
    renderApp("/admin/organisations/new");
    await user.type(await screen.findByLabelText("Organisation name"), `North${NUL}wind`);
    await user.type(
      screen.getByLabelText("Email of the person who will accept the terms"),
      `a${NUL}@example.test`,
    );
    await user.click(screen.getByRole("button", { name: "Create and get the invitation link" }));
    expect(screen.getByText(/name contains a character that is not allowed/)).toBeTruthy();
    expect(screen.getByText(/enter a full email address/)).toBeTruthy();
    expect(mocks.createOrganisation).not.toHaveBeenCalled();
  });

  it("is refused in an invitation email", async () => {
    const user = userEvent.setup();
    renderApp(`/admin/organisations/${ID}/invite`);
    await user.type(await screen.findByLabelText("Email"), `a${NUL}@example.test`);
    await user.click(screen.getByRole("button", { name: "Create invitation link" }));
    expect((await screen.findByRole("alert")).textContent).toContain("full email address");
    expect(mocks.createInvitation).not.toHaveBeenCalled();
  });
});

describe("after an extension", () => {
  // The browser's own history, so that a second render reads what a reload would.
  const open = () =>
    render(
      <BrowserRouter>
        <AuthProvider>
          <App />
        </AuthProvider>
      </BrowserRouter>,
    );

  it("says the new date once, not again after a reload", async () => {
    mocks.extendOrganisationAccess.mockResolvedValue(ok(organisation()));
    window.history.pushState(null, "", `/admin/organisations/${ID}/extend`);
    const user = userEvent.setup();
    const first = open();
    await user.type(await screen.findByLabelText("New end of access"), "2099-04-30");
    await user.click(screen.getByRole("button", { name: "Extend access" }));
    const status = await screen.findByText("Access extended to Apr 30, 2099.");
    expect(status.closest('[role="status"]')).toBe(document.activeElement);
    await waitFor(() => expect(window.history.state?.usr).toBeFalsy());
    expect(screen.getByText("Access extended to Apr 30, 2099.")).toBeTruthy();
    first.unmount();

    open();
    await heading("Northwind Procurement");
    expect(screen.queryByText(/Access extended to/)).toBeNull();
    window.history.pushState(null, "", "/");
  });
});

describe("in French, with their error states", () => {
  beforeEach(async () => {
    await setLanguage("fr");
  });

  it("shows the detail and its download error", async () => {
    mocks.downloadAcceptancePackage.mockResolvedValue(fail("unavailable", 503));
    const user = userEvent.setup();
    const view = renderApp(`/admin/organisations/${ID}`);
    await heading("Northwind Procurement");
    expect(screen.getByText(/Activée le 02\/09\/2026/)).toBeTruthy();
    expect(screen.getByText(/38,20\s€/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Télécharger le dossier accepté" }));
    expect((await screen.findByRole("alert")).textContent).toContain("Erreur : le dossier");
    await expectNoCriticalIssues(view.container);
  });

  it("shows the detail's load error", async () => {
    mocks.getAdminOrganisation.mockResolvedValue(fail("unavailable", 503));
    const view = renderApp(`/admin/organisations/${ID}`);
    expect((await screen.findByRole("alert")).textContent).toContain("Erreur : la page");
    expect(screen.getByRole("button", { name: "Réessayer" })).toBeTruthy();
    await expectNoCriticalIssues(view.container);
  });

  it("shows the create form's errors", async () => {
    const user = userEvent.setup();
    const view = renderApp("/admin/organisations/new");
    await heading("Créer une organisation");
    await user.click(screen.getByRole("button", { name: "Créer et obtenir le lien d’invitation" }));
    expect((await screen.findByRole("alert")).textContent).toContain("2 champs à corriger");
    expect(screen.getByText("Erreur : saisissez le nom de l’organisation.")).toBeTruthy();
    await expectNoCriticalIssues(view.container);
  });

  it("shows the invitation form's error", async () => {
    const user = userEvent.setup();
    const view = renderApp(`/admin/organisations/${ID}/invite`);
    await heading("Créer une invitation");
    await user.click(screen.getByRole("button", { name: "Créer le lien d’invitation" }));
    expect((await screen.findByRole("alert")).textContent).toBe(
      "Erreur : saisissez une adresse e-mail.",
    );
    await expectNoCriticalIssues(view.container);
  });

  it("shows the extension form's error", async () => {
    const user = userEvent.setup();
    const view = renderApp(`/admin/organisations/${ID}/extend`);
    await heading("Prolonger l’accès");
    await user.click(screen.getByRole("button", { name: "Prolonger l’accès" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Erreur : choisissez une date.");
    await expectNoCriticalIssues(view.container);
  });
});
