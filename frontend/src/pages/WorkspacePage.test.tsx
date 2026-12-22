import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { safeNext } from "../auth/paths";
import type { MemberOrganisation, Run } from "../lib/api";
import { admin, expectNoCriticalIssues, fail, member, ok, renderApp } from "../test/utils";

const mocks = vi.hoisted(() => ({
  getCurrentUser: vi.fn(),
  listRuns: vi.fn(),
  getOrganisation: vi.fn(),
  getComparison: vi.fn(),
  getDisclosure: vi.fn(),
  getRun: vi.fn(),
  listRunFailures: vi.fn(),
  listRunSources: vi.fn(),
  listRunFacts: vi.fn(),
  getProfileDefinition: vi.fn(),
  deleteRun: vi.fn(),
}));

vi.mock("../lib/api", () => ({
  api: {
    getCurrentUser: mocks.getCurrentUser,
    listRuns: mocks.listRuns,
    getOrganisation: mocks.getOrganisation,
    getDisclosure: mocks.getDisclosure,
    getRun: mocks.getRun,
    listRunFailures: mocks.listRunFailures,
    listRunSources: mocks.listRunSources,
    listRunFacts: mocks.listRunFacts,
    getProfileDefinition: mocks.getProfileDefinition,
    getComparison: mocks.getComparison,
    deleteRun: mocks.deleteRun,
  },
  setUnauthorizedHandler: vi.fn(),
}));

const where = () => screen.getByTestId("where").textContent;

const organisation = (changes: Partial<MemberOrganisation> = {}): MemberOrganisation => ({
  name: "Corvane Group",
  status: "active",
  seat_limit: null,
  profile_quota: 9,
  profiles_remaining: 4,
  run_refusal_reason: null,
  access_ends_at: "2026-12-31T00:00:00Z",
  comparison_max_profiles: 10,
  ...changes,
});

const run = (id: string, name: string | null, status: Run["status"], at: string): Run =>
  ({
    id,
    supplier_name: name,
    status,
    created_at: at,
    started_at: null,
    finished_at: null,
  }) as Run;

const ALL: Run["status"][] = [
  "queued",
  "running",
  "paused",
  "stopped",
  "failed",
  "insufficient_sources",
  "partial",
  "completed",
];
const LABELS_EN = [
  "Queued",
  "Running",
  "Paused",
  "Stopped",
  "Failed",
  "Insufficient sources",
  "Partial",
  "Complete",
];
const rows = ALL.map((status, index) =>
  run(`run-${status}`, `Supplier ${index}`, status, "2026-10-27T10:00:00Z"),
);

beforeEach(async () => {
  for (const mock of Object.values(mocks)) mock.mockReset();
  mocks.getCurrentUser.mockResolvedValue(ok(member));
  mocks.getDisclosure.mockResolvedValue(ok({ language: "en", text: "disclosure" }));
  // The run screen is opened by some tests; it only has to find nothing.
  mocks.getRun.mockResolvedValue(fail("not_found", 404));
  mocks.listRunFailures.mockResolvedValue(fail("not_found", 404));
  mocks.listRunSources.mockResolvedValue(fail("not_found", 404));
  const { initI18n } = await import("../i18n");
  await initI18n("en");
});

describe("workspace list", () => {
  it("shows a loading indicator, then every run with its status and date", async () => {
    mocks.listRuns.mockResolvedValue(ok({ items: rows }));
    mocks.getOrganisation.mockResolvedValue(ok(organisation()));
    renderApp("/workspace");
    expect(await screen.findByText("Loading…")).toBeTruthy();
    const table = await screen.findByRole("table");
    const bodyRows = within(table).getAllByRole("row").slice(1);
    expect(bodyRows).toHaveLength(8);
    LABELS_EN.forEach((label, index) => {
      expect(within(bodyRows[index] as HTMLElement).getByText(label)).toBeTruthy();
      expect(within(bodyRows[index] as HTMLElement).getByText("Oct 27, 2026")).toBeTruthy();
    });
    expect(screen.getByText(/Profiles remaining: 4 of 9/)).toBeTruthy();
    expect(screen.getByText(/Access until Dec 31, 2026/)).toBeTruthy();
  });

  it("says unlimited when no quota is set", async () => {
    mocks.listRuns.mockResolvedValue(ok({ items: rows }));
    mocks.getOrganisation.mockResolvedValue(
      ok(organisation({ profile_quota: null, profiles_remaining: null })),
    );
    renderApp("/workspace");
    expect(await screen.findByText(/Profiles remaining: unlimited/)).toBeTruthy();
  });

  it("opens the card for a profile and the run page for the others", async () => {
    mocks.listRuns.mockResolvedValue(ok({ items: rows }));
    mocks.getOrganisation.mockResolvedValue(ok(organisation()));
    const user = userEvent.setup();
    renderApp("/workspace");
    await user.click(await screen.findByRole("link", { name: "Supplier 7" }));
    expect(where()).toBe("/profiles/run-completed");
    // The card opens beside the list, which stays.
    expect(await screen.findByRole("article", { name: "Supplier card" })).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull(); // the card is its own page
  });

  it("opens the run page for a run still going", async () => {
    mocks.listRuns.mockResolvedValue(ok({ items: rows }));
    mocks.getOrganisation.mockResolvedValue(ok(organisation()));
    const user = userEvent.setup();
    renderApp("/workspace");
    await user.click(await screen.findByRole("link", { name: "Supplier 1" }));
    expect(where()).toBe("/profiles/run-running/run");
  });

  it("shows long and non-Latin names as they are", async () => {
    const names = ["東京精密工業株式会社", "Société Générale d'Étude Ünïcode ".repeat(6)];
    mocks.listRuns.mockResolvedValue(
      ok({
        items: names.map((name, i) => run(`r${i}`, name, "completed", "2026-10-01T00:00:00Z")),
      }),
    );
    mocks.getOrganisation.mockResolvedValue(ok(organisation()));
    renderApp("/workspace");
    expect(await screen.findByRole("link", { name: names[0] as string })).toBeTruthy();
    expect(screen.getByRole("link", { name: (names[1] as string).trim() })).toBeTruthy();
  });

  it("shows an empty state with a call to start the first profile", async () => {
    mocks.listRuns.mockResolvedValue(ok({ items: [] }));
    mocks.getOrganisation.mockResolvedValue(ok(organisation({ profiles_remaining: 9 })));
    const user = userEvent.setup();
    const view = renderApp("/workspace");
    await screen.findByRole("heading", { name: "No profile yet" });
    await expectNoCriticalIssues(view.container);
    await user.click(screen.getByRole("link", { name: "Start your first profile" }));
    expect(where()).toBe("/profiles/new");
  });

  it("shows a plain error with a retry, never a blank page", async () => {
    mocks.listRuns.mockResolvedValueOnce(fail("unavailable", 503));
    mocks.listRuns.mockResolvedValueOnce(ok({ items: rows }));
    mocks.getOrganisation.mockResolvedValue(ok(organisation()));
    const user = userEvent.setup();
    renderApp("/workspace");
    expect((await screen.findByRole("alert")).textContent).toMatch(/could not be loaded/);
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("table")).toBeTruthy();
  });

  it("keeps the list when the organisation cannot be read: no quota, no refusal", async () => {
    mocks.listRuns.mockResolvedValue(ok({ items: rows }));
    mocks.getOrganisation.mockResolvedValue(fail("unavailable", 503));
    renderApp("/workspace");
    await screen.findByRole("table");
    expect(screen.queryByText(/Profiles remaining/)).toBeNull();
    expect(screen.getByRole("link", { name: "New profile" })).toBeTruthy();
  });
});

describe("workspace comparison", () => {
  it("keeps compare disabled with its reason until two profiles are ticked, then opens the comparison", async () => {
    mocks.listRuns.mockResolvedValue(ok({ items: rows }));
    mocks.getOrganisation.mockResolvedValue(ok(organisation()));
    const user = userEvent.setup();
    renderApp("/workspace");
    await screen.findByRole("table");
    const compare = screen.getByRole("button", { name: "Compare selected" });
    expect(compare.getAttribute("aria-disabled")).toBe("true");
    expect(compare.getAttribute("aria-describedby")).toBeTruthy();
    expect(screen.getByText(/Tick two or more/)).toBeTruthy();

    await user.click(screen.getByRole("checkbox", { name: "Select Supplier 7 for comparison" }));
    await user.click(compare);
    expect(where()).toBe("/workspace");

    await user.click(screen.getByRole("checkbox", { name: "Select Supplier 6 for comparison" }));
    expect(screen.getByText("2 profiles selected")).toBeTruthy();
    expect(compare.getAttribute("aria-disabled")).toBeNull();
    mocks.getComparison.mockResolvedValue({
      ok: false,
      kind: "unavailable",
      status: 503,
      errors: [],
    });
    await user.click(compare);
    expect(where()).toBe("/compare?runs=run-completed,run-partial");
  });

  it("stops ticking at the configured maximum and says so", async () => {
    mocks.listRuns.mockResolvedValue(ok({ items: rows }));
    mocks.getOrganisation.mockResolvedValue(ok(organisation({ comparison_max_profiles: 2 })));
    const user = userEvent.setup();
    renderApp("/workspace");
    await screen.findByRole("table");

    await user.click(screen.getByRole("checkbox", { name: "Select Supplier 7 for comparison" }));
    await user.click(screen.getByRole("checkbox", { name: "Select Supplier 6 for comparison" }));

    expect(screen.getByText(/maximum for one comparison reached \(2\)/)).toBeTruthy();
    const others = screen
      .getAllByRole("checkbox")
      .filter((box) => !(box as HTMLInputElement).checked);
    expect(others.every((box) => (box as HTMLInputElement).disabled)).toBe(true);
  });

  it("cannot tick a run that has no profile, and works by keyboard alone", async () => {
    mocks.listRuns.mockResolvedValue(ok({ items: rows }));
    mocks.getOrganisation.mockResolvedValue(ok(organisation()));
    const user = userEvent.setup();
    renderApp("/workspace");
    await screen.findByRole("table");
    const queued = screen.getByRole("checkbox", { name: "Select Supplier 0 for comparison" });
    expect((queued as HTMLInputElement).disabled).toBe(true);
    const done = screen.getByRole("checkbox", { name: "Select Supplier 7 for comparison" });
    done.focus();
    await user.keyboard(" ");
    expect((done as HTMLInputElement).checked).toBe(true);
  });
});

describe("workspace refusal", () => {
  const reasons = [
    ["quota_reached", /used its profile quota/],
    ["access_ended", /access has ended/],
    ["not_activated", /not activated yet/],
    ["spend_cap_reached", /monthly limit/],
  ] as const;

  for (const [reason, text] of reasons) {
    it(`disables New profile and explains ${reason}; existing profiles stay open`, async () => {
      mocks.listRuns.mockResolvedValue(ok({ items: rows }));
      mocks.getOrganisation.mockResolvedValue(ok(organisation({ run_refusal_reason: reason })));
      const user = userEvent.setup();
      const view = renderApp("/workspace");
      await screen.findByRole("table");
      const button = screen.getByRole("button", { name: "New profile" });
      expect(button.getAttribute("aria-disabled")).toBe("true");
      expect(screen.queryByRole("link", { name: "New profile" })).toBeNull();
      const described = document.getElementById(button.getAttribute("aria-describedby") ?? "");
      expect(described?.textContent).toMatch(text);
      expect(screen.getByText(/remain readable/)).toBeTruthy();
      await user.click(button);
      expect(where()).toBe("/workspace");
      await expectNoCriticalIssues(view.container);
      await user.click(screen.getByRole("link", { name: "Supplier 7" }));
      expect(where()).toBe("/profiles/run-completed");
    });
  }

  it("does not offer the first-profile call to action when runs are refused", async () => {
    mocks.listRuns.mockResolvedValue(ok({ items: [] }));
    mocks.getOrganisation.mockResolvedValue(
      ok(organisation({ run_refusal_reason: "access_ended" })),
    );
    renderApp("/workspace");
    await screen.findByRole("heading", { name: "No profile yet" });
    expect(screen.queryByRole("link", { name: "Start your first profile" })).toBeNull();
  });
});

describe("workspace of a hosted administrator (#203)", () => {
  const MEMBERS_ONLY = "Profile content is visible to the members of the organisation only.";
  const hidden = ALL.map((status) => run(`run-${status}`, null, status, "2026-10-27T10:00:00Z"));

  beforeEach(() => {
    mocks.getCurrentUser.mockResolvedValue(ok(admin));
    mocks.listRuns.mockResolvedValue(ok({ items: hidden }));
    mocks.getOrganisation.mockResolvedValue(
      ok(organisation({ run_refusal_reason: "members_only" })),
    );
  });

  it("lists run metadata with no link to a card, a run or a new profile", async () => {
    const view = renderApp("/workspace");
    const table = await screen.findByRole("table");
    const bodyRows = within(table).getAllByRole("row").slice(1);
    expect(bodyRows).toHaveLength(8);
    LABELS_EN.forEach((label, index) => {
      expect(within(bodyRows[index] as HTMLElement).getByText(label)).toBeTruthy();
    });
    expect(within(table).queryAllByRole("link")).toHaveLength(0);
    expect(within(table).getAllByText("(name not shown)")).toHaveLength(8);
    expect(screen.queryByRole("link", { name: "New profile" })).toBeNull();
    const button = screen.getByRole("button", { name: "New profile" });
    expect(button.getAttribute("aria-disabled")).toBe("true");
    const described = document.getElementById(button.getAttribute("aria-describedby") ?? "");
    expect(described?.textContent).toBe(MEMBERS_ONLY);
    expect(screen.getByText(/sign in with a member account/)).toBeTruthy();
    await expectNoCriticalIssues(view.container);
  });

  it("cannot tick a profile for comparison, and says why", async () => {
    renderApp("/workspace");
    const table = await screen.findByRole("table");
    const boxes = within(table).getAllByRole("checkbox") as HTMLInputElement[];
    expect(boxes.every((box) => box.disabled)).toBe(true);
    const completed = boxes[7] as HTMLInputElement;
    const why = document.getElementById(completed.getAttribute("aria-describedby") ?? "");
    expect(why?.textContent).toBe(MEMBERS_ONLY);
  });

  it("does not offer the first-profile call to action", async () => {
    mocks.listRuns.mockResolvedValue(ok({ items: [] }));
    renderApp("/workspace");
    await screen.findByRole("heading", { name: "No profile yet" });
    expect(screen.queryByRole("link", { name: "Start your first profile" })).toBeNull();
  });

  it("states the reason in French", async () => {
    const { initI18n } = await import("../i18n");
    await initI18n("fr");
    renderApp("/workspace");
    await screen.findByRole("table");
    const button = screen.getByRole("button", { name: "Nouveau profil" });
    const described = document.getElementById(button.getAttribute("aria-describedby") ?? "");
    expect(described?.textContent).toBe(
      "Le contenu des profils n'est visible que par les membres de l'organisation.",
    );
  });

  it("leaves a member's workspace unchanged", async () => {
    mocks.getCurrentUser.mockResolvedValue(ok(member));
    mocks.listRuns.mockResolvedValue(ok({ items: rows }));
    mocks.getOrganisation.mockResolvedValue(ok(organisation()));
    renderApp("/workspace");
    expect(await screen.findByRole("link", { name: "Supplier 7" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "New profile" })).toBeTruthy();
  });
});

describe("workspace in French and accessibility", () => {
  it("renders in French with no critical accessibility issue", async () => {
    const { initI18n } = await import("../i18n");
    await initI18n("fr");
    mocks.listRuns.mockResolvedValue(ok({ items: rows }));
    mocks.getOrganisation.mockResolvedValue(
      ok(organisation({ run_refusal_reason: "quota_reached" })),
    );
    const view = renderApp("/workspace");
    await screen.findByRole("table");
    expect(screen.getByText("Terminée")).toBeTruthy();
    expect(screen.getAllByText("27/10/2026").length).toBe(8);
    expect(screen.getByRole("button", { name: "Nouveau profil" })).toBeTruthy();
    expect(screen.getByText(/Profils restants : 4 sur 9/)).toBeTruthy();
    await expectNoCriticalIssues(view.container);
  });

  it("renders the filled state with no critical issue", async () => {
    mocks.listRuns.mockResolvedValue(ok({ items: rows }));
    mocks.getOrganisation.mockResolvedValue(ok(organisation()));
    const view = renderApp("/workspace");
    await screen.findByRole("table");
    await expectNoCriticalIssues(view.container);
  });
});

describe("safeNext", () => {
  it("rejects control characters, external and public targets", () => {
    expect(safeNext("/workspace?x=1")).toBe("/workspace?x=1");
    for (const bad of [
      "/%09/evil",
      "/\t/evil",
      "/a\nb",
      "/a\u0000b",
      "//evil",
      "/a\\b",
      "https://x",
      "/login",
      "/invitations",
      "/invitations/old-token",
    ]) {
      expect(safeNext(bad === "/%09/evil" ? decodeURIComponent(bad) : bad)).toBeNull();
    }
  });
});

describe("delete a profile from the list (#43)", () => {
  const three = [
    run("run-a", "Forgeline Components SAS", "completed", "2026-10-14T10:00:00Z"),
    run("run-b", "Kestrel Polymers GmbH", "running", "2026-10-09T10:00:00Z"),
    run("run-c", "Halden Castings AB", "failed", "2026-10-02T10:00:00Z"),
  ];
  const deleteButton = (name: string) =>
    screen.getByRole("button", { name: new RegExp(`^Delete….*the profile of ${name}$`) });

  beforeEach(() => {
    mocks.listRuns.mockResolvedValue(ok({ items: three }));
    mocks.getOrganisation.mockResolvedValue(ok(organisation()));
  });

  it("offers Delete… on every row; the step names the supplier and run date, keeps the focus inside, and Escape returns it", async () => {
    const user = userEvent.setup();
    renderApp("/workspace");
    await screen.findByRole("table");
    for (const item of three) expect(deleteButton(item.supplier_name as string)).toBeTruthy();
    const opener = deleteButton("Forgeline Components SAS");
    opener.focus();
    await user.keyboard("{Enter}");
    const dialog = await screen.findByRole("dialog", { name: "Delete this profile?" });
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    expect(dialog.textContent).toContain("Forgeline Components SAS (run of Oct 14, 2026)");
    expect(dialog.textContent).toContain(
      "for every member of Corvane Group. This cannot be undone.",
    );
    await waitFor(() => expect(document.activeElement?.textContent).toBe("Delete this profile?"));
    // Focus order of the mock-up: title, Cancel, Delete profile, then back to Cancel.
    await user.tab();
    expect(document.activeElement?.textContent).toBe("Cancel");
    await user.tab();
    const confirm = within(dialog).getByRole("button", { name: "Delete profile" });
    expect(document.activeElement).toBe(confirm);
    expect(confirm.className).toContain("btn-primary"); // cobalt, as the mock-up
    await user.tab();
    expect(document.activeElement?.textContent).toBe("Cancel");
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(confirm);
    await expectNoCriticalIssues(document.body);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(opener);
    expect(mocks.deleteRun).not.toHaveBeenCalled();
  });

  it("Cancel closes the step without deleting and returns the focus", async () => {
    const user = userEvent.setup();
    renderApp("/workspace");
    await screen.findByRole("table");
    const opener = deleteButton("Kestrel Polymers GmbH");
    await user.click(opener);
    await user.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(opener);
    expect(mocks.deleteRun).not.toHaveBeenCalled();
  });

  it("deletes the profile: the row goes, the quota does not change, and the confirmation with the time is focused", async () => {
    mocks.deleteRun.mockResolvedValue(ok(null));
    const user = userEvent.setup();
    renderApp("/workspace");
    await screen.findByRole("table");
    await user.click(deleteButton("Forgeline Components SAS"));
    await user.click(await screen.findByRole("button", { name: "Delete profile" }));
    expect(mocks.deleteRun).toHaveBeenCalledWith("run-a");
    const status = await screen.findByText(/^Deletion confirmed\./);
    const region = status.closest("[role=status]") as HTMLElement;
    expect(region.textContent).toMatch(
      /The profile of Forgeline Components SAS and its source text, facts, assessment statements and buyer inputs were deleted on [A-Z][a-z]{2} \d{1,2}, \d{4}, \d{2}:\d{2} UTC\./,
    );
    await waitFor(() => expect(document.activeElement).toBe(region));
    expect(screen.queryByRole("link", { name: "Forgeline Components SAS" })).toBeNull();
    expect(screen.getByRole("link", { name: "Kestrel Polymers GmbH" })).toBeTruthy();
    expect(screen.getByText(/Profiles remaining: 4 of 9/)).toBeTruthy();
    expect(mocks.listRuns).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("says plainly when the profile is already gone, and reads the list again", async () => {
    mocks.deleteRun.mockResolvedValue(fail("not_found", 404));
    const user = userEvent.setup();
    renderApp("/workspace");
    await screen.findByRole("table");
    await user.click(deleteButton("Halden Castings AB"));
    mocks.listRuns.mockResolvedValue(ok({ items: three.slice(0, 2) }));
    await user.click(await screen.findByRole("button", { name: "Delete profile" }));
    const message = await screen.findByText(/This profile no longer exists/);
    await waitFor(() => expect(mocks.listRuns).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(document.activeElement).toBe(message.closest("[role=status]")));
    expect(screen.queryByRole("link", { name: "Halden Castings AB" })).toBeNull();
  });

  it("announces an error in the step and keeps it open when the deletion fails", async () => {
    mocks.deleteRun.mockResolvedValue(fail("unavailable", 503));
    const user = userEvent.setup();
    renderApp("/workspace");
    await screen.findByRole("table");
    await user.click(deleteButton("Forgeline Components SAS"));
    await user.click(await screen.findByRole("button", { name: "Delete profile" }));
    const dialog = screen.getByRole("dialog");
    const alert = await within(dialog).findByRole("alert");
    expect(alert.textContent).toBe(
      "Error: the profile could not be deleted. Nothing was deleted. Try again in a few minutes.",
    );
    expect(screen.getByRole("link", { name: "Forgeline Components SAS" })).toBeTruthy();
    await expectNoCriticalIssues(document.body);
  });

  it("is not offered to a hosted administrator (#203)", async () => {
    mocks.getCurrentUser.mockResolvedValue(ok(admin));
    mocks.getOrganisation.mockResolvedValue(
      ok(organisation({ run_refusal_reason: "members_only" })),
    );
    renderApp("/workspace");
    await screen.findByRole("table");
    expect(screen.queryByRole("button", { name: /^Delete…/ })).toBeNull();
  });

  it("works in French", async () => {
    const { initI18n } = await import("../i18n");
    await initI18n("fr");
    mocks.deleteRun.mockResolvedValue(ok(null));
    const user = userEvent.setup();
    renderApp("/workspace");
    await screen.findByRole("table");
    await user.click(
      screen.getByRole("button", { name: /^Supprimer….*le profil de Forgeline Components SAS$/ }),
    );
    const dialog = await screen.findByRole("dialog", { name: "Supprimer ce profil ?" });
    expect(dialog.textContent).toContain("(analyse du 14/10/2026)");
    expect(dialog.textContent).toContain("Cette action est irréversible.");
    await user.click(within(dialog).getByRole("button", { name: "Supprimer le profil" }));
    expect(await screen.findByText(/^Suppression confirmée\./)).toBeTruthy();
    expect(
      screen.getByText(/ont été supprimés le \d{2}\/\d{2}\/\d{4} \d{2}:\d{2} UTC\./),
    ).toBeTruthy();
  });
});
