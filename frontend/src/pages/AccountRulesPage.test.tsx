// The account-use rules screen and its routing (#41). Only marked placeholder documents are used.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../i18n";
import type { CurrentUser, DocumentVersion } from "../lib/api";
import { admin, expectNoCriticalIssues, fail, member, ok, renderApp } from "../test/utils";

const mocks = vi.hoisted(() => ({
  login: vi.fn(),
  logout: vi.fn(),
  getCurrentUser: vi.fn(),
  getOrganisation: vi.fn(),
  listRuns: vi.fn(),
  getComparison: vi.fn(),
  getProfileDefinition: vi.fn(),
  getCurrentDocument: vi.fn(),
  downloadDocumentFile: vi.fn(),
  acceptAccountRules: vi.fn(),
  getOrganisationActivation: vi.fn(),
  activateOrganisation: vi.fn(),
  getLatestOrganisationDataDeletion: vi.fn(),
  listAdminOrganisations: vi.fn(),
}));

vi.mock("../lib/api", () => ({ api: mocks, setUnauthorizedHandler: vi.fn() }));

const PLACEHOLDER_FILE = "[Placeholder: account-use rules, to be supplied by the owner]";
const BOX_EN =
  "[Placeholder: account-use rules acceptance box wording (en), version 2.0, to be supplied by the owner]";

const mustAccept: CurrentUser = { ...member, account_rules_acceptance_required: true };
const mustRenew: CurrentUser = { ...mustAccept, account_rules_renewal: true };

const rules = (over: Partial<DocumentVersion> = {}): DocumentVersion => ({
  id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
  kind: "account_rules",
  language: "en",
  version: "2.0",
  material: true,
  content_hash: "0".repeat(64),
  published_at: "2026-10-26T09:00:00Z",
  file_name: "account-rules-placeholder.pdf",
  media_type: "application/pdf",
  size_bytes: PLACEHOLDER_FILE.length,
  current: true,
  ...over,
});

const where = () => screen.getByTestId("where").textContent;
const acceptButton = () => screen.getByRole("button", { name: "Accept and continue" });
const box = () => screen.getByRole("checkbox");
const saved: string[] = [];

beforeEach(async () => {
  vi.clearAllMocks();
  saved.length = 0;
  await i18n.changeLanguage("en");
  mocks.getCurrentUser.mockResolvedValue(ok(mustAccept));
  mocks.getOrganisation.mockResolvedValue(ok(null));
  mocks.listRuns.mockResolvedValue(ok({ items: [] }));
  mocks.getCurrentDocument.mockImplementation(async (_kind: string, lang: "en" | "fr") =>
    ok(rules({ language: lang })),
  );
  mocks.acceptAccountRules.mockResolvedValue(ok({ id: "x" }));
  mocks.downloadDocumentFile.mockResolvedValue(
    ok({ blob: new Blob([PLACEHOLDER_FILE]), filename: "account-rules-placeholder.pdf" }),
  );
  URL.createObjectURL = vi.fn(() => "blob:test");
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    saved.push(this.download);
  });
});

describe("routing to the account-use rules", () => {
  it("sends a member who must accept there after sign-in, then to the page asked for", async () => {
    mocks.getCurrentUser.mockResolvedValue(fail("unauthorized", 401));
    mocks.login.mockResolvedValue(ok(mustAccept));
    const user = userEvent.setup();
    renderApp("/login?next=%2Fcompare");
    await user.type(await screen.findByLabelText("Email"), "marie@example.org");
    await user.type(screen.getByLabelText("Password"), "x");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Account-use rules" })).toBeTruthy();
    expect(where()).toBe("/account-rules?next=%2Fcompare");
    await user.click(await screen.findByRole("checkbox"));
    await user.click(acceptButton());
    expect(await screen.findByRole("heading", { name: "Comparison" })).toBeTruthy();
    expect(where()).toBe("/compare");
    expect(mocks.acceptAccountRules).toHaveBeenCalledWith(rules().id, "en");
  });

  it("keeps a member who must accept out of the workspace and its navigation", async () => {
    renderApp("/workspace");
    await screen.findByRole("checkbox");
    expect(where()).toBe("/account-rules?next=%2Fworkspace");
    expect(screen.queryByRole("navigation", { name: "Main" })).toBeNull();
    expect(mocks.listRuns).not.toHaveBeenCalled();
  });

  it("lands in the workspace when no page was asked for", async () => {
    const user = userEvent.setup();
    renderApp("/");
    await user.click(await screen.findByRole("checkbox"));
    await user.click(acceptButton());
    expect(await screen.findByRole("heading", { name: "Profiles" })).toBeTruthy();
    expect(where()).toBe("/workspace");
  });

  it("sends a member who has nothing to accept, and an administrator, away from the screen", async () => {
    mocks.getCurrentUser.mockResolvedValue(ok(member));
    const first = renderApp("/account-rules");
    await screen.findByRole("heading", { name: "Profiles" });
    first.unmount();
    mocks.getCurrentUser.mockResolvedValue(ok(admin));
    mocks.listAdminOrganisations.mockResolvedValue(fail("unavailable", 503));
    renderApp("/account-rules");
    await screen.findByRole("heading", { name: "Organisations" });
    expect(mocks.acceptAccountRules).not.toHaveBeenCalled();
  });

  it("comes only after activation while the organisation is pending", async () => {
    mocks.getCurrentUser.mockResolvedValue(
      ok({ ...mustAccept, organisation_acceptance_required: "activation" }),
    );
    mocks.getOrganisationActivation.mockResolvedValue(fail("unavailable", 503));
    renderApp("/account-rules");
    await waitFor(() => expect(where()).toBe("/activation"));
    expect(screen.queryByRole("heading", { name: "Account-use rules" })).toBeNull();
    expect(mocks.getCurrentDocument).not.toHaveBeenCalled();
  });
});

describe("account-use rules screen", () => {
  it("shows the title, version, language and download, with the box unticked and confirm disabled", async () => {
    renderApp("/account-rules");
    await screen.findByRole("checkbox");
    expect(screen.getByText(/Version 2\.0 · English · published Oct 26, 2026/)).toBeTruthy();
    expect((box() as HTMLInputElement).checked).toBe(false);
    expect(acceptButton().getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText("Tick the box to accept.")).toBeTruthy();
    // The box wording is the owner's, from the content file: a marked placeholder until then.
    expect(screen.getByLabelText(BOX_EN)).toBe(box());
  });

  it("sends nothing while the box is unticked", async () => {
    const user = userEvent.setup();
    renderApp("/account-rules");
    await screen.findByRole("checkbox");
    await user.click(acceptButton());
    expect(mocks.acceptAccountRules).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(box());
    await user.click(box());
    expect(acceptButton().getAttribute("aria-disabled")).toBeNull();
  });

  it("downloads the exact file of the version shown", async () => {
    const user = userEvent.setup();
    renderApp("/account-rules");
    await user.click(
      await screen.findByRole("button", {
        name: "Download the account-use rules, version 2.0",
      }),
    );
    await waitFor(() => expect(saved).toEqual(["account-rules-placeholder.pdf"]));
    expect(mocks.downloadDocumentFile).toHaveBeenCalledWith(rules().id);
  });

  it("states on a renewal that a new version replaces the one accepted earlier", async () => {
    mocks.getCurrentUser.mockResolvedValue(ok(mustRenew));
    renderApp("/account-rules");
    await screen.findByRole("checkbox");
    expect(screen.getByText("Renewed acceptance needed")).toBeTruthy();
    expect(
      screen.getByText(
        /Version 2\.0 of the account-use rules replaces the version you accepted earlier/,
      ),
    ).toBeTruthy();
    expect(
      screen.getByText(
        "[Placeholder: account-use rules renewal message, legal content (en), to be supplied by the owner]",
      ),
    ).toBeTruthy();
  });

  it("does not show the renewal message to a member accepting for the first time", async () => {
    renderApp("/account-rules");
    await screen.findByRole("checkbox");
    expect(screen.queryByText("Renewed acceptance needed")).toBeNull();
  });

  it("reloads the current version with a message on a 409, the box unticked", async () => {
    mocks.acceptAccountRules.mockResolvedValueOnce(fail("conflict", 409));
    mocks.getCurrentDocument
      .mockResolvedValueOnce(ok(rules()))
      .mockResolvedValueOnce(
        ok(rules({ id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", version: "2.1" })),
      );
    const user = userEvent.setup();
    renderApp("/account-rules");
    await screen.findByText(/Version 2\.0 ·/);
    await user.click(box());
    await user.click(acceptButton());
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("a newer version of the account-use rules was published");
    expect(await screen.findByText(/Version 2\.1 ·/)).toBeTruthy();
    expect((box() as HTMLInputElement).checked).toBe(false);
    await user.click(box());
    await user.click(acceptButton());
    await waitFor(() =>
      expect(mocks.acceptAccountRules).toHaveBeenLastCalledWith(
        "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        "en",
      ),
    );
  });

  it("shows a plain error with a retry action when the API fails", async () => {
    mocks.acceptAccountRules.mockResolvedValueOnce(fail("unavailable", 503));
    const user = userEvent.setup();
    renderApp("/account-rules?next=%2Fcompare");
    await screen.findByRole("checkbox");
    await user.click(box());
    await user.click(acceptButton());
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("could not be recorded");
    expect(document.activeElement).toBe(alert);
    await user.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "Comparison" })).toBeTruthy();
    expect(mocks.acceptAccountRules).toHaveBeenCalledTimes(2);
  });

  it("shows a plain error with a retry action when the rules cannot be loaded", async () => {
    mocks.getCurrentDocument
      .mockResolvedValueOnce(fail("unavailable", 503))
      .mockResolvedValueOnce(ok(rules()));
    const user = userEvent.setup();
    renderApp("/account-rules");
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("could not be loaded");
    await user.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/Version 2\.0 ·/)).toBeTruthy();
  });

  it("says when no version exists in the UI language and offers the other language", async () => {
    mocks.getCurrentDocument.mockImplementation(async (_kind: string, lang: "en" | "fr") =>
      lang === "en" ? fail("not_found", 404) : ok(rules({ language: "fr", version: "1.0" })),
    );
    const user = userEvent.setup();
    renderApp("/account-rules");
    expect(
      await screen.findByText("The account-use rules are not published in English."),
    ).toBeTruthy();
    expect(screen.queryByRole("checkbox")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Show them in Français" }));
    expect(await screen.findByText(/Version 1\.0 · Français/)).toBeTruthy();
    // The box wording follows the document language.
    expect(box().closest("label")?.querySelector("[lang='fr']")).toBeTruthy();
    await user.click(box());
    await user.click(acceptButton());
    await waitFor(() => expect(mocks.acceptAccountRules).toHaveBeenCalledWith(rules().id, "fr"));
  });

  it("can be completed with the keyboard alone", async () => {
    const user = userEvent.setup();
    renderApp("/account-rules");
    await screen.findByRole("checkbox");
    box().focus();
    await user.keyboard(" ");
    expect((box() as HTMLInputElement).checked).toBe(true);
    await user.tab();
    expect(document.activeElement).toBe(acceptButton());
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("heading", { name: "Profiles" })).toBeTruthy();
  });

  it("works in French", async () => {
    await i18n.changeLanguage("fr");
    renderApp("/account-rules");
    expect(
      await screen.findByRole("heading", { name: "Règles d’utilisation du compte" }),
    ).toBeTruthy();
    expect(mocks.getCurrentDocument).toHaveBeenCalledWith("account_rules", "fr");
    expect(await screen.findByRole("button", { name: "Accepter et continuer" })).toBeTruthy();
  });
});

describe("link to Organisation from the account-use rules (#250)", () => {
  const organisationLink = () => screen.getByRole("link", { name: "Organisation" });

  for (const language of ["en", "fr"] as const) {
    it(`shows the link on the first-acceptance and renewal forms in ${language}`, async () => {
      await i18n.changeLanguage(language);
      const first = renderApp("/account-rules");
      await screen.findByRole("checkbox");
      expect(organisationLink().getAttribute("href")).toBe("/organisation");
      first.unmount();

      mocks.getCurrentUser.mockResolvedValue(ok(mustRenew));
      renderApp("/account-rules");
      await screen.findByRole("checkbox");
      expect(organisationLink().getAttribute("href")).toBe("/organisation");
    });
  }

  it("comes after the main action in the tab order and opens /organisation", async () => {
    mocks.getOrganisation.mockResolvedValue(fail("unavailable", 503));
    mocks.getLatestOrganisationDataDeletion.mockResolvedValue(fail("not_found", 404));
    const user = userEvent.setup();
    renderApp("/account-rules");
    await user.click(await screen.findByRole("checkbox"));
    await user.tab();
    expect(document.activeElement).toBe(acceptButton());
    await user.tab(); // sign out
    await user.tab();
    expect(document.activeElement).toBe(organisationLink());
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("heading", { level: 1 })).toBeTruthy();
    expect(where()).toBe("/organisation");
    expect(mocks.acceptAccountRules).not.toHaveBeenCalled();
  });
});

describe("accessibility of the account-use rules screen (axe, no critical issue)", () => {
  for (const language of ["en", "fr"] as const) {
    it(`first acceptance, renewal and error in ${language}`, async () => {
      await i18n.changeLanguage(language);
      const first = renderApp("/account-rules");
      await screen.findByRole("checkbox");
      await expectNoCriticalIssues(first.container);
      first.unmount();

      mocks.getCurrentUser.mockResolvedValue(ok(mustRenew));
      mocks.acceptAccountRules.mockResolvedValue(fail("unavailable", 503));
      const renewal = renderApp("/account-rules");
      await screen.findByRole("checkbox");
      await expectNoCriticalIssues(renewal.container);
      const user = userEvent.setup();
      await user.click(screen.getByRole("checkbox"));
      await user.click(screen.getByRole("button", { name: /Accept|Accepter/ }));
      await screen.findByRole("alert");
      await expectNoCriticalIssues(renewal.container);
    });
  }
});
