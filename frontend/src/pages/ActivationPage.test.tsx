// The organisation activation and renewal screens and their routing (#41). Only marked placeholder
// documents and the placeholder authority statement are used.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../i18n";
import type { CurrentUser, DocumentVersion, Language, OrganisationActivation } from "../lib/api";
import { admin, expectNoCriticalIssues, fail, member, ok, renderApp } from "../test/utils";

const mocks = vi.hoisted(() => ({
  login: vi.fn(),
  logout: vi.fn(),
  getCurrentUser: vi.fn(),
  getOrganisation: vi.fn(),
  listRuns: vi.fn(),
  getCurrentDocument: vi.fn(),
  downloadDocumentFile: vi.fn(),
  acceptAccountRules: vi.fn(),
  getOrganisationActivation: vi.fn(),
  activateOrganisation: vi.fn(),
  getLatestOrganisationDataDeletion: vi.fn(),
  listAdminOrganisations: vi.fn(),
}));

vi.mock("../lib/api", () => ({ api: mocks, setUnauthorizedHandler: vi.fn() }));

const pending: CurrentUser = { ...member, organisation_acceptance_required: "activation" };
const renewing: CurrentUser = { ...member, organisation_acceptance_required: "renewal" };
const statement = (language: Language) =>
  `[Placeholder: authority statement (${language}), to be supplied by the owner]`;

const ids = {
  terms: { en: "10000000-0000-4000-8000-000000000001", fr: "10000000-0000-4000-8000-000000000002" },
  data_processing: {
    en: "20000000-0000-4000-8000-000000000001",
    fr: "20000000-0000-4000-8000-000000000002",
  },
};

const doc = (
  kind: "terms" | "data_processing",
  language: Language,
  over: Partial<DocumentVersion> = {},
): DocumentVersion => ({
  id: ids[kind][language],
  kind,
  language,
  version: kind === "terms" ? "2.1" : "1.4",
  material: true,
  content_hash: "0".repeat(64),
  published_at: "2026-10-20T09:00:00Z",
  file_name: `${kind}-placeholder.pdf`,
  media_type: "application/pdf",
  size_bytes: 40,
  current: true,
  ...over,
});

const activation = (
  language: Language,
  over: Partial<OrganisationActivation> = {},
): OrganisationActivation => ({
  status: "pending_activation",
  can_confirm: true,
  language,
  documents: [
    { kind: "terms", document: doc("terms", language) },
    { kind: "data_processing", document: doc("data_processing", language) },
  ],
  complete: true,
  authority_statement: statement(language),
  legal_entity: null,
  renewal: null,
  ...over,
});

const recorded = {
  id: "30000000-0000-4000-8000-000000000001",
  kind: "organisation",
  organisation_id: member.organisation_id,
  user_id: member.id,
  legal_entity: { legal_name: "Placeholder Entity SAS", country: "FR", registration_id: null },
  authority_statement: statement("en"),
  document_version_ids: [ids.terms.en, ids.data_processing.en],
  language: "en",
  accepted_at: "2026-10-28T09:12:00Z",
};

const where = () => screen.getByTestId("where").textContent;
const confirmButton = (name = "Confirm and activate") => screen.getByRole("button", { name });
const downloads = () => screen.getAllByRole("button", { name: /^Download .*, version/ });

beforeEach(async () => {
  vi.clearAllMocks();
  await i18n.changeLanguage("en");
  mocks.getCurrentUser.mockResolvedValue(ok(pending));
  mocks.getOrganisation.mockResolvedValue(ok(null));
  mocks.listRuns.mockResolvedValue(ok({ items: [] }));
  mocks.getOrganisationActivation.mockImplementation(async (lang: Language) =>
    ok(activation(lang)),
  );
  mocks.activateOrganisation.mockResolvedValue(ok(recorded));
  mocks.downloadDocumentFile.mockResolvedValue(
    ok({
      blob: new Blob(["[Placeholder: document, to be supplied by the owner]"]),
      filename: "x.pdf",
    }),
  );
  URL.createObjectURL = vi.fn(() => "blob:test");
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
});

/** Fills the legal entity, downloads every document and ticks the box. */
async function fillAll(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByLabelText("Legal name"), "Placeholder Entity SAS");
  await user.selectOptions(screen.getByLabelText("Country"), "FR");
  for (const button of downloads()) await user.click(button);
  await waitFor(() => expect(screen.getAllByText("Downloaded")).toHaveLength(2));
  await user.click(screen.getByRole("checkbox"));
}

describe("routing to the activation screen", () => {
  it("sends a member of a pending organisation there after sign-in, before anything else", async () => {
    mocks.getCurrentUser.mockResolvedValue(fail("unauthorized", 401));
    mocks.login.mockResolvedValue(ok({ ...pending, account_rules_acceptance_required: true }));
    const user = userEvent.setup();
    renderApp("/login?next=%2Fprofiles%2Fnew");
    await user.type(await screen.findByLabelText("Email"), "rep@example.org");
    await user.type(screen.getByLabelText("Password"), "x");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(
      await screen.findByRole("heading", { name: "Accept the terms for your organisation" }),
    ).toBeTruthy();
    expect(where()).toBe("/activation?next=%2Fprofiles%2Fnew");
    expect(screen.queryByRole("navigation", { name: "Main" })).toBeNull();
    // The account-use rules come only after activation.
    expect(mocks.getCurrentDocument).not.toHaveBeenCalled();
  });

  it("goes on to the account-use rules after activation, then to the page asked for", async () => {
    mocks.getCurrentDocument.mockResolvedValue(fail("unavailable", 503));
    const user = userEvent.setup();
    renderApp("/activation?next=%2Fcompare");
    await screen.findAllByText("Download");
    await fillAll(user);
    await user.click(confirmButton());
    await screen.findByRole("heading", { name: "Placeholder Entity SAS is activated" });
    mocks.getCurrentUser.mockResolvedValue(
      ok({ ...member, account_rules_acceptance_required: true }),
    );
    await user.click(screen.getByRole("button", { name: "Open the workspace" }));
    expect(await screen.findByRole("heading", { name: "Account-use rules" })).toBeTruthy();
    expect(where()).toBe("/account-rules?next=%2Fcompare");
  });

  it("never shows the screens to an administrator or a member of an active (or self-hosted) organisation", async () => {
    mocks.getCurrentUser.mockResolvedValue(ok(member)); // self-hosted: always null
    const first = renderApp("/activation");
    await screen.findByRole("heading", { name: "Profiles" });
    first.unmount();
    mocks.getCurrentUser.mockResolvedValue(ok(admin));
    mocks.listAdminOrganisations.mockResolvedValue(fail("unavailable", 503));
    renderApp("/activation");
    await screen.findByRole("heading", { name: "Organisations" });
    expect(mocks.activateOrganisation).not.toHaveBeenCalled();
  });

  it("sends a member to the renewal screen while the organisation must renew its acceptance", async () => {
    mocks.getCurrentUser.mockResolvedValue(ok(renewing));
    mocks.getOrganisationActivation.mockResolvedValue(
      ok(activation("en", { status: "acceptance_renewal_required" })),
    );
    renderApp("/workspace");
    expect(await screen.findByText("Renewed acceptance")).toBeTruthy();
    expect(where()).toBe("/activation?next=%2Fworkspace");
    expect(mocks.listRuns).not.toHaveBeenCalled();
  });
});

describe("activation screen", () => {
  it("lists the current terms and data processing versions with a download each", async () => {
    renderApp("/activation");
    const items = await screen.findAllByRole("listitem");
    const list = items.map((item) => item.textContent ?? "").join(" | ");
    expect(list).toContain("Terms of service");
    expect(list).toContain("v2.1 · English · PDF");
    expect(list).toContain("Data processing agreement");
    expect(list).toContain("v1.4 · English · PDF");
    expect(downloads().map((b) => b.getAttribute("aria-label"))).toEqual([
      "Download Terms of service, version 2.1",
      "Download Data processing agreement, version 1.4",
    ]);
    // The authority statement is the API's, shown as returned.
    expect(screen.getByText(statement("en"))).toBeTruthy();
    expect(
      screen.getByLabelText(
        "[Placeholder: authority box wording (en), to be supplied by the owner]",
      ),
    ).toBe(screen.getByRole("checkbox"));
  });

  it("keeps confirm disabled until every document is downloaded, the entity filled and the box ticked", async () => {
    const user = userEvent.setup();
    renderApp("/activation");
    await screen.findAllByText("Download");
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(false);
    expect(confirmButton().getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText("Download every document to confirm.")).toBeTruthy();

    await user.click(downloads()[0] as HTMLElement);
    await screen.findByText("Downloaded");
    expect(confirmButton().getAttribute("aria-disabled")).toBe("true");
    await user.click(downloads()[1] as HTMLElement);
    await waitFor(() => expect(screen.getAllByText("Downloaded")).toHaveLength(2));
    expect(screen.getByText("Enter the legal name and the country to confirm.")).toBeTruthy();

    await user.type(screen.getByLabelText("Legal name"), "Placeholder Entity SAS");
    await user.selectOptions(screen.getByLabelText("Country"), "FR");
    expect(screen.getByText("Tick the authority box to confirm.")).toBeTruthy();
    await user.click(confirmButton());
    expect(mocks.activateOrganisation).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(screen.getByRole("checkbox"));

    await user.click(screen.getByRole("checkbox"));
    expect(confirmButton().getAttribute("aria-disabled")).toBeNull();
    expect(mocks.downloadDocumentFile).toHaveBeenCalledWith(ids.terms.en);
    expect(mocks.downloadDocumentFile).toHaveBeenCalledWith(ids.data_processing.en);
  });

  it("flags an empty legal name inline and sends nothing", async () => {
    const user = userEvent.setup();
    renderApp("/activation");
    await screen.findAllByText("Download");
    await user.click(confirmButton());
    expect(screen.getByText("Error: enter the legal name.")).toBeTruthy();
    expect(screen.getByLabelText("Legal name").getAttribute("aria-invalid")).toBe("true");
    expect(document.activeElement).toBe(screen.getByLabelText("Legal name"));
    expect(mocks.activateOrganisation).not.toHaveBeenCalled();
  });

  it("records the acceptance with the exact versions and shows the record", async () => {
    const user = userEvent.setup();
    renderApp("/activation");
    await screen.findAllByText("Download");
    await user.type(screen.getByLabelText("Registration number (optional)"), "  ");
    await fillAll(user);
    await user.click(confirmButton());
    expect(mocks.activateOrganisation).toHaveBeenCalledWith({
      legal_entity: { legal_name: "Placeholder Entity SAS", country: "FR", registration_id: null },
      language: "en",
      document_version_ids: [ids.terms.en, ids.data_processing.en],
      authority_confirmed: true,
    });
    expect(
      await screen.findByRole("heading", { name: "Placeholder Entity SAS is activated" }),
    ).toBeTruthy();
    expect(screen.getByText(/^Activation confirmed\./)).toBeTruthy();
    const record = screen.getByRole("heading", { name: "Record of acceptance" }).closest("section");
    expect(record?.textContent).toContain("marie@example.org");
    expect(record?.textContent).toContain("Placeholder Entity SAS · France");
    expect(record?.textContent).toContain("Oct 28, 2026, 09:12 UTC");
    expect(record?.textContent).toContain("Terms of service v2.1");
    expect(record?.textContent).toContain("Data processing agreement v1.4");
  });

  it("resets the downloads when the document language changes", async () => {
    const user = userEvent.setup();
    renderApp("/activation");
    await screen.findAllByText("Download");
    await fillAll(user);
    expect(confirmButton().getAttribute("aria-disabled")).toBeNull();
    await user.selectOptions(screen.getByLabelText("Language of the documents you accept"), "fr");
    await waitFor(() => expect(mocks.getOrganisationActivation).toHaveBeenLastCalledWith("fr"));
    await screen.findByText("v2.1 · Français · PDF");
    expect(screen.queryByText("Downloaded")).toBeNull();
    expect(confirmButton().getAttribute("aria-disabled")).toBe("true");
    for (const button of downloads()) await user.click(button);
    await waitFor(() => expect(screen.getAllByText("Downloaded")).toHaveLength(2));
    await user.click(confirmButton());
    expect(mocks.activateOrganisation).toHaveBeenCalledWith(
      expect.objectContaining({
        language: "fr",
        document_version_ids: [ids.terms.fr, ids.data_processing.fr],
      }),
    );
  });

  it("says when a document is missing in the chosen language and keeps confirm disabled", async () => {
    mocks.getOrganisationActivation.mockResolvedValue(
      ok(
        activation("en", {
          complete: false,
          documents: [
            { kind: "terms", document: doc("terms", "en") },
            { kind: "data_processing", document: null },
          ],
        }),
      ),
    );
    const user = userEvent.setup();
    renderApp("/activation");
    expect(
      await screen.findByText(
        /A document is not published in English, so the organisation cannot be activated/,
      ),
    ).toBeTruthy();
    expect(screen.getByText("Not published in English")).toBeTruthy();
    await user.type(screen.getByLabelText("Legal name"), "Placeholder Entity SAS");
    await user.selectOptions(screen.getByLabelText("Country"), "FR");
    await user.click(downloads()[0] as HTMLElement);
    await user.click(screen.getByRole("checkbox"));
    expect(confirmButton().getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByText("A document is missing in this language.")).toBeTruthy();
    await user.click(confirmButton());
    expect(mocks.activateOrganisation).not.toHaveBeenCalled();
  });

  it("shows a plain message to a member who is not the representative", async () => {
    mocks.getOrganisationActivation.mockResolvedValue(ok(activation("en", { can_confirm: false })));
    renderApp("/activation");
    expect(
      await screen.findByRole("heading", { name: "Your organisation is not activated yet" }),
    ).toBeTruthy();
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("button", { name: "Confirm and activate" })).toBeNull();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeTruthy();
  });

  it("shows the same message when the API refuses a confirmation (not the representative)", async () => {
    mocks.activateOrganisation.mockResolvedValue({
      ...fail("refused", 403),
      accessReason: "not_organisation_representative",
    });
    const user = userEvent.setup();
    renderApp("/activation");
    await screen.findAllByText("Download");
    await fillAll(user);
    await user.click(confirmButton());
    expect(
      await screen.findByRole("heading", { name: "Your organisation is not activated yet" }),
    ).toBeTruthy();
  });

  it("reloads the current versions with a message on a 409, the downloads reset", async () => {
    mocks.activateOrganisation.mockResolvedValueOnce(fail("conflict", 409));
    const user = userEvent.setup();
    renderApp("/activation");
    await screen.findAllByText("Download");
    await fillAll(user);
    mocks.getOrganisationActivation.mockResolvedValue(
      ok(
        activation("en", {
          documents: [
            { kind: "terms", document: doc("terms", "en", { id: ids.terms.fr, version: "2.2" }) },
            { kind: "data_processing", document: doc("data_processing", "en") },
          ],
        }),
      ),
    );
    await user.click(confirmButton());
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("the documents changed since this page was opened");
    expect(await screen.findByText("v2.2 · English · PDF")).toBeTruthy();
    expect(screen.queryByText("Downloaded")).toBeNull();
    expect(confirmButton().getAttribute("aria-disabled")).toBe("true");
    // The legal entity is kept.
    expect((screen.getByLabelText("Legal name") as HTMLInputElement).value).toBe(
      "Placeholder Entity SAS",
    );
  });

  it("shows a plain error with a retry action when the API fails", async () => {
    mocks.activateOrganisation.mockResolvedValueOnce(fail("unavailable", 503));
    const user = userEvent.setup();
    renderApp("/activation");
    await screen.findAllByText("Download");
    await fillAll(user);
    await user.click(confirmButton());
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("could not be recorded");
    expect(document.activeElement).toBe(alert);
    await user.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(
      await screen.findByRole("heading", { name: "Placeholder Entity SAS is activated" }),
    ).toBeTruthy();
    expect(mocks.activateOrganisation).toHaveBeenCalledTimes(2);
  });

  it("shows a plain error with a retry action when the screen cannot be loaded", async () => {
    mocks.getOrganisationActivation
      .mockResolvedValueOnce(fail("unavailable", 503))
      .mockImplementation(async (lang: Language) => ok(activation(lang)));
    const user = userEvent.setup();
    renderApp("/activation");
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("could not be loaded");
    await user.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findAllByText("Download")).toHaveLength(2);
  });

  it("shows a field refused by the API (422) inline", async () => {
    mocks.activateOrganisation.mockResolvedValueOnce(
      fail("validation", 422, [{ field: "legal_entity.legal_name", message: "x" }]),
    );
    const user = userEvent.setup();
    renderApp("/activation");
    await screen.findAllByText("Download");
    await fillAll(user);
    await user.click(confirmButton());
    expect(await screen.findByText(/the legal name is not valid/)).toBeTruthy();
    expect(screen.getByLabelText("Legal name").getAttribute("aria-invalid")).toBe("true");
  });

  it("can be completed with the keyboard alone", async () => {
    const user = userEvent.setup();
    renderApp("/activation");
    await screen.findAllByText("Download");
    screen.getByLabelText("Legal name").focus();
    await user.keyboard("Placeholder Entity SAS");
    await user.tab(); // registration number
    await user.tab(); // country
    expect(document.activeElement).toBe(screen.getByLabelText("Country"));
    await user.selectOptions(screen.getByLabelText("Country"), "FR");
    await user.tab(); // document language
    await user.tab(); // first download
    expect(document.activeElement).toBe(downloads()[0]);
    await user.keyboard("{Enter}");
    await screen.findByText("Downloaded");
    await user.tab();
    expect(document.activeElement).toBe(downloads()[1]);
    await user.keyboard("{Enter}");
    await waitFor(() => expect(screen.getAllByText("Downloaded")).toHaveLength(2));
    await user.tab();
    expect(document.activeElement).toBe(screen.getByRole("checkbox"));
    await user.keyboard(" ");
    await user.tab(); // cancel
    await user.tab(); // confirm
    expect(document.activeElement).toBe(confirmButton());
    await user.keyboard("{Enter}");
    expect(
      await screen.findByRole("heading", { name: "Placeholder Entity SAS is activated" }),
    ).toBeTruthy();
  });

  it("works in French", async () => {
    await i18n.changeLanguage("fr");
    renderApp("/activation");
    expect(
      await screen.findByRole("heading", {
        name: "Accepter les conditions pour votre organisation",
      }),
    ).toBeTruthy();
    expect(mocks.getOrganisationActivation).toHaveBeenCalledWith("fr");
    expect(await screen.findByText(statement("fr"))).toBeTruthy();
    expect(screen.getByRole("button", { name: "Confirmer et activer" })).toBeTruthy();
  });
});

describe("renewal screen", () => {
  const renewalData = (lang: Language) =>
    activation(lang, {
      status: "acceptance_renewal_required",
      legal_entity: {
        legal_name: "Placeholder Entity SAS",
        country: "FR",
        registration_id: "PLACEHOLDER-123",
      },
      renewal: {
        accepted_at: "2026-09-02T10:00:00Z",
        language: "en",
        changed: [
          {
            kind: "terms",
            accepted: doc("terms", "en", { version: "2.0", current: false }),
            current: doc("terms", "en"),
          },
        ],
      },
    });

  beforeEach(() => {
    mocks.getCurrentUser.mockResolvedValue(ok(renewing));
    mocks.getOrganisationActivation.mockImplementation(async (lang: Language) =>
      ok(renewalData(lang)),
    );
  });

  it("repeats the steps with the legal entity prefilled and states which documents changed", async () => {
    renderApp("/activation");
    expect(await screen.findByText("Renewed acceptance needed")).toBeTruthy();
    expect(screen.getByText(/accepted its documents on Sep 2, 2026/)).toBeTruthy();
    expect(
      screen.getByText("Terms of service: version 2.0 replaced by version 2.1 (English)"),
    ).toBeTruthy();
    expect(
      screen.getByText(
        "[Placeholder: organisation documents renewal message, legal content (en), to be supplied by the owner]",
      ),
    ).toBeTruthy();
    expect((screen.getByLabelText("Legal name") as HTMLInputElement).value).toBe(
      "Placeholder Entity SAS",
    );
    expect((screen.getByLabelText("Country") as HTMLSelectElement).value).toBe("FR");
    expect(
      (screen.getByLabelText("Registration number (optional)") as HTMLInputElement).value,
    ).toBe("PLACEHOLDER-123");
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(false);
  });

  it("records the renewed acceptance by any member", async () => {
    mocks.activateOrganisation.mockResolvedValue(
      ok({ ...recorded, legal_entity: renewalData("en").legal_entity }),
    );
    const user = userEvent.setup();
    renderApp("/activation");
    await screen.findByText("Renewed acceptance needed");
    for (const button of downloads()) await user.click(button);
    await waitFor(() => expect(screen.getAllByText("Downloaded")).toHaveLength(2));
    await user.click(screen.getByRole("checkbox"));
    await user.click(confirmButton("Confirm the new acceptance"));
    expect(mocks.activateOrganisation).toHaveBeenCalledWith(
      expect.objectContaining({
        legal_entity: {
          legal_name: "Placeholder Entity SAS",
          country: "FR",
          registration_id: "PLACEHOLDER-123",
        },
      }),
    );
    expect(
      await screen.findByRole("heading", { name: "Acceptance renewed for Placeholder Entity SAS" }),
    ).toBeTruthy();
    mocks.getCurrentUser.mockResolvedValue(ok(member));
    await user.click(screen.getByRole("button", { name: "Open the workspace" }));
    expect(await screen.findByRole("heading", { name: "Profiles" })).toBeTruthy();
  });
});

describe("link to Organisation from the activation screen (#250)", () => {
  const organisationLink = () => screen.getByRole("link", { name: "Organisation" });

  for (const language of ["en", "fr"] as const) {
    it(`shows the link on the activation, renewal and not-representative forms in ${language}`, async () => {
      await i18n.changeLanguage(language);
      mocks.getOrganisationActivation.mockImplementation(async (lang: Language) =>
        ok(activation(lang)),
      );
      const first = renderApp("/activation");
      await screen.findByRole("checkbox");
      expect(organisationLink().getAttribute("href")).toBe("/organisation");
      first.unmount();

      mocks.getCurrentUser.mockResolvedValue(ok(renewing));
      mocks.getOrganisationActivation.mockImplementation(async (lang: Language) =>
        ok(activation(lang, { status: "acceptance_renewal_required" })),
      );
      const renewal = renderApp("/activation");
      await screen.findByRole("checkbox");
      expect(organisationLink().getAttribute("href")).toBe("/organisation");
      renewal.unmount();

      mocks.getCurrentUser.mockResolvedValue(ok(pending));
      mocks.getOrganisationActivation.mockImplementation(async (lang: Language) =>
        ok(activation(lang, { can_confirm: false })),
      );
      renderApp("/activation");
      await screen.findByRole("heading", {
        name:
          language === "en"
            ? "Your organisation is not activated yet"
            : "Votre organisation n’est pas encore activée",
      });
      expect(organisationLink().getAttribute("href")).toBe("/organisation");
    });
  }

  it("comes after the main action in the tab order and opens /organisation", async () => {
    mocks.getOrganisation.mockResolvedValue(fail("unavailable", 503));
    mocks.getLatestOrganisationDataDeletion.mockResolvedValue(fail("not_found", 404));
    const user = userEvent.setup();
    renderApp("/activation");
    await user.click(await screen.findByRole("checkbox"));
    await user.tab(); // cancel
    await user.tab();
    expect(document.activeElement).toBe(confirmButton());
    await user.tab();
    expect(document.activeElement).toBe(organisationLink());
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("heading", { level: 1 })).toBeTruthy();
    expect(where()).toBe("/organisation");
    expect(mocks.activateOrganisation).not.toHaveBeenCalled();
  });
});

describe("accessibility of the activation screens (axe, no critical issue)", () => {
  for (const language of ["en", "fr"] as const) {
    it(`activation, error, confirmation, renewal and not-representative in ${language}`, async () => {
      await i18n.changeLanguage(language);
      const user = userEvent.setup();
      mocks.activateOrganisation.mockResolvedValueOnce(fail("unavailable", 503));
      const first = renderApp("/activation");
      await screen.findByRole("checkbox");
      await expectNoCriticalIssues(first.container);
      await user.type(screen.getByLabelText(/Legal name|Raison sociale/), "Placeholder Entity SAS");
      await user.selectOptions(screen.getByLabelText(/^(Country|Pays)$/), "FR");
      for (const button of screen.getAllByRole("button", { name: /version/ }))
        await user.click(button);
      await user.click(screen.getByRole("checkbox"));
      await user.click(
        screen.getByRole("button", { name: /Confirm and activate|Confirmer et activer/ }),
      );
      await screen.findByRole("alert");
      await expectNoCriticalIssues(first.container);
      await user.click(screen.getByRole("button", { name: /Try again|Réessayer/ }));
      await screen.findByRole("heading", { name: /Record of acceptance|Enregistrement/ });
      await expectNoCriticalIssues(first.container);
      first.unmount();

      mocks.getCurrentUser.mockResolvedValue(ok(renewing));
      mocks.getOrganisationActivation.mockResolvedValue(
        ok(
          activation(language, {
            status: "acceptance_renewal_required",
            legal_entity: {
              legal_name: "Placeholder Entity SAS",
              country: "FR",
              registration_id: null,
            },
            renewal: {
              accepted_at: "2026-09-02T10:00:00Z",
              language,
              changed: [
                {
                  kind: "data_processing",
                  accepted: doc("data_processing", language, { version: "1.3" }),
                  current: doc("data_processing", language),
                },
              ],
            },
          }),
        ),
      );
      const renewal = renderApp("/activation");
      await screen.findByRole("checkbox");
      await expectNoCriticalIssues(renewal.container);
      renewal.unmount();

      mocks.getCurrentUser.mockResolvedValue(ok(pending));
      mocks.getOrganisationActivation.mockResolvedValue(
        ok(activation(language, { can_confirm: false })),
      );
      const other = renderApp("/activation");
      await screen.findByRole("button", { name: /Sign out|Se déconnecter/ });
      await expectNoCriticalIssues(other.container);
    });
  }
});
