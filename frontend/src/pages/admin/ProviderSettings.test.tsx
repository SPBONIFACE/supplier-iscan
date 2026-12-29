import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setLanguage } from "../../i18n";
import type {
  ProviderConfig,
  ProviderRoleSetting,
  ProviderSettings,
  UsageEvent,
} from "../../lib/api";
import { admin, expectNoCriticalIssues, fail, member, ok, renderApp } from "../../test/utils";

const mocks = vi.hoisted(() => ({
  getCurrentUser: vi.fn(),
  listProviderConfigs: vi.fn(),
  getProviderSettings: vi.fn(),
  putProviderSettings: vi.fn(),
  searchUsageEvents: vi.fn(),
  listAdminOrganisations: vi.fn(),
  listRuns: vi.fn(),
  getOrganisation: vi.fn(),
  setUnauthorizedHandler: vi.fn(),
}));
vi.mock("../../lib/api", () => ({
  api: mocks,
  setUnauthorizedHandler: mocks.setUnauthorizedHandler,
}));

const PATH = "/admin/provider-settings";
const LONG = `long-${"x".repeat(90)}`;

const configuration = (
  id: string,
  roles: ProviderConfig["roles"],
  changes: Partial<ProviderConfig> = {},
): ProviderConfig => ({
  id,
  provider: "google",
  api: "generate_content",
  model_id: `model-${id}`,
  endpoint: "https://llm.example/v1",
  training_setting: "off",
  retention: "0 days",
  region: "EU",
  transfer_mechanism: "none needed",
  verified_at: "2026-10-02T00:00:00Z",
  enabled: true,
  key_setting: "GEMINI_API_KEY",
  roles,
  ...changes,
});
const retrieval = (unusable: ProviderConfig["roles"][number]["unusable"] = []) =>
  [{ role: "retrieval", unusable }] as ProviderConfig["roles"];
const structuring = (unusable: ProviderConfig["roles"][number]["unusable"] = []) =>
  [{ role: "structuring", unusable }] as ProviderConfig["roles"];

const configs = [
  configuration("sonar", retrieval()),
  configuration("sonar-us", retrieval(["not_verified"]), { verified_at: null }),
  configuration("gemini-search", retrieval()),
  configuration("flash", structuring()),
  configuration("flash-off", structuring(["disabled"]), { enabled: false }),
  configuration("claude", structuring(["key_not_set", "no_adapter"]), {
    provider: "anthropic",
    key_setting: "ANTHROPIC_API_KEY",
  }),
  configuration(LONG, structuring()),
];
const list = (items = configs) =>
  ok({
    configs: items,
    key_settings: [
      { name: "GEMINI_API_KEY", present: true },
      { name: "ANTHROPIC_API_KEY", present: false },
    ],
  });

const choice = (
  effective: string,
  changes: Partial<ProviderRoleSetting> = {},
): ProviderRoleSetting => ({
  config_id: null,
  default_config_id: effective,
  effective_config_id: effective,
  updated_by_email: null,
  updated_at: null,
  unusable: [],
  ...changes,
});
const chosen = (id: string, fallback: string, changes: Partial<ProviderRoleSetting> = {}) =>
  choice(fallback, {
    config_id: id,
    effective_config_id: id,
    updated_by_email: "root@example.org",
    updated_at: "2026-10-03T09:00:00Z",
    ...changes,
  });
const settings = (changes: Partial<ProviderSettings> = {}): ProviderSettings => ({
  retrieval: choice("sonar"),
  structuring: choice("flash"),
  ...changes,
});

beforeEach(() => {
  mocks.getCurrentUser.mockResolvedValue(ok(admin));
  mocks.listProviderConfigs.mockResolvedValue(list());
  mocks.getProviderSettings.mockResolvedValue(ok(settings()));
  mocks.putProviderSettings.mockResolvedValue(ok(settings()));
  mocks.listRuns.mockResolvedValue(ok([]));
});

afterEach(async () => {
  vi.clearAllMocks();
  localStorage.clear();
  await setLanguage("en");
});

const radio = (name: string) => screen.findByRole("radio", { name }) as Promise<HTMLInputElement>;
const save = () => screen.getByRole("button", { name: "Save choices" });
const sent = () => mocks.putProviderSettings.mock.calls.map(([body]) => body);

describe("provider settings", () => {
  it("lists every configuration of each role, the defaults and the key settings", async () => {
    const { container } = renderApp(PATH);
    const flash = await radio("flash");

    expect(screen.getAllByRole("radio")).toHaveLength(7);
    expect(screen.getAllByRole("radio").filter((one) => (one as HTMLInputElement).checked)).toEqual(
      [],
    );
    expect(screen.getAllByText("Current: configuration default")).toHaveLength(2);
    expect(screen.getByText("The configuration default applies: flash.")).toBeTruthy();
    const off = await radio("flash-off");
    expect(off.disabled).toBe(true);
    expect(flash.disabled).toBe(false);
    const described = (input: HTMLElement) =>
      document.getElementById(input.getAttribute("aria-describedby") ?? "")?.textContent;
    expect(described(off)).toBe("Disabled in configuration");
    expect(described(await radio("sonar-us"))).toBe("Not verified");
    expect(described(await radio("claude"))).toBe(
      "Key setting ANTHROPIC_API_KEY not set · No adapter for this API",
    );
    const keys = screen.getByRole("heading", { name: "Key settings" }).parentElement as HTMLElement;
    expect(
      within(keys)
        .getAllByRole("listitem")
        .map((one) => one.textContent),
    ).toEqual(["GEMINI_API_KEYPresent", "ANTHROPIC_API_KEYNot set"]);
    // Below 760px the header row is hidden: every cell names its column.
    for (const table of screen.getAllByRole("table")) {
      const headers = within(table)
        .getAllByRole("columnheader")
        .map((header) => header.textContent);
      for (const row of within(table).getAllByRole("row").slice(1)) {
        const cells = within(row).getAllByRole("cell");
        expect(cells.map((cell) => cell.getAttribute("data-label"))).toEqual(headers);
      }
    }
    expect(screen.queryByRole("button", { name: /Reset/ })).toBeNull();
    const navigation = screen.getByRole("navigation", { name: "Main" });
    expect(
      within(navigation)
        .getAllByRole("link")
        .map((link) => link.textContent),
    ).toEqual(["Organisations", "Usage log", "Errors", "Provider settings", "Profiles"]);
    await expectNoCriticalIssues(container);
  });

  it("chooses with the keyboard alone, skipping what cannot be selected, and saves", async () => {
    const user = userEvent.setup();
    mocks.putProviderSettings.mockResolvedValue(
      ok(settings({ structuring: chosen(LONG, "flash") })),
    );
    const { container } = renderApp(PATH);
    const flash = await radio("flash");

    flash.focus();
    await user.keyboard("{ArrowDown}");
    expect((await radio(LONG)).checked).toBe(true); // flash-off and claude are skipped
    save().focus();
    await user.keyboard("{Enter}");

    expect(await screen.findByText(/^Saved\. The choices apply/)).toBeTruthy();
    expect(sent()).toEqual([{ retrieval: null, structuring: LONG }]);
    expect(
      screen.getByText(`Current: ${LONG}, chosen by root@example.org on Oct 3, 2026`),
    ).toBeTruthy();
    await expectNoCriticalIssues(container);
  });

  it("sends one request for a double submit", async () => {
    const user = userEvent.setup();
    mocks.putProviderSettings.mockReturnValue(new Promise(() => {}));
    renderApp(PATH);
    await user.click(await radio("flash"));
    await user.dblClick(save());
    expect(sent()).toHaveLength(1);
  });

  it("resets one role to the default, leaving the other as saved now", async () => {
    const user = userEvent.setup();
    mocks.getProviderSettings.mockResolvedValueOnce(
      ok(settings({ retrieval: chosen("gemini-search", "sonar") })),
    );
    mocks.getProviderSettings.mockResolvedValue(
      ok(
        settings({
          retrieval: chosen("gemini-search", "sonar"),
          structuring: chosen(LONG, "flash"), // saved by someone else since the page was read
        }),
      ),
    );
    mocks.putProviderSettings.mockResolvedValue(
      ok(settings({ structuring: chosen(LONG, "flash") })),
    );
    renderApp(PATH);

    await user.click(
      await screen.findByRole("button", { name: "Reset Retrieval to configuration default" }),
    );

    expect(await screen.findByText(/Retrieval now uses the configuration default/)).toBeTruthy();
    expect(sent()).toEqual([{ retrieval: null, structuring: LONG }]);
    expect(screen.queryByRole("button", { name: /Reset Retrieval/ })).toBeNull();
    expect(document.activeElement?.textContent).toBe("Retrieval");
  });

  it("shows a saved choice that cannot be used as selected, and names a removed one", async () => {
    mocks.getProviderSettings.mockResolvedValue(
      ok(
        settings({
          retrieval: chosen("gone", "sonar", { unusable: ["not_in_file"] }),
          structuring: chosen("flash-off", "flash", { unusable: ["disabled"] }),
        }),
      ),
    );
    const { container } = renderApp(PATH);

    const off = await radio("flash-off");

    expect([off.checked, off.disabled]).toEqual([true, true]);
    const row = off.closest("tr") as HTMLElement;
    expect(within(row).getByText("Cannot be used")).toBeTruthy();
    expect(within(row).getByText("Disabled in configuration")).toBeTruthy();
    expect(screen.getByText(/The saved choice gone is not in the table below/)).toBeTruthy();
    expect(screen.getByText(/Not in the approved list/)).toBeTruthy();
    await expectNoCriticalIssues(container);
    // Untouched, it is sent as saved, so that it does not block the other role.
    await userEvent.click(save());
    expect(sent()).toEqual([{ retrieval: "gone", structuring: "flash-off" }]);
  });

  it("announces a refusal with the reason, saves nothing and reads again", async () => {
    const user = userEvent.setup();
    mocks.putProviderSettings.mockResolvedValue(
      fail("validation", 422, [{ field: "structuring", message: "server words" }]),
    );
    const { container } = renderApp(PATH);
    await user.click(await radio("flash"));
    mocks.listProviderConfigs.mockResolvedValue(
      list(
        configs.map((one) =>
          one.id === "flash" ? configuration("flash", structuring(["disabled"])) : one,
        ),
      ),
    );

    await user.click(save());

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("nothing was saved");
    expect(alert.textContent).toContain(
      "Structuring: flash cannot be selected. Disabled in configuration.",
    );
    await waitFor(() => expect(document.activeElement).toBe(alert));
    expect((await radio("flash")).disabled).toBe(true);
    await expectNoCriticalIssues(container);
  });

  it("says when a save failed", async () => {
    mocks.putProviderSettings.mockResolvedValue(fail("unavailable", 503));
    renderApp(PATH);
    await radio("flash");
    await userEvent.click(save());
    expect((await screen.findByRole("alert")).textContent).toContain("could not be saved");
  });

  it("goes to sign in, and back, when the session ends on save", async () => {
    mocks.putProviderSettings.mockImplementation(async () => {
      // What lib/api.ts does on a 401.
      mocks.setUnauthorizedHandler.mock.calls.findLast(([handler]) => handler)?.[0]();
      return fail("unauthorized", 401);
    });
    renderApp(PATH);
    await radio("flash");
    await userEvent.click(save());
    await waitFor(() =>
      expect(screen.getByTestId("where").textContent).toBe(
        `/login?next=${encodeURIComponent(PATH)}`,
      ),
    );
  });

  it.each([
    ["listProviderConfigs", mocks.listProviderConfigs],
    ["getProviderSettings", mocks.getProviderSettings],
  ])("shows a plain message with retry when %s fails, never a list", async (_, mock) => {
    mock.mockResolvedValueOnce(fail("unavailable", 503));
    const { container } = renderApp(PATH);

    expect((await screen.findByRole("alert")).textContent).toContain("could not be loaded");
    expect(screen.queryByRole("table")).toBeNull();
    await expectNoCriticalIssues(container);

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await radio("flash")).toBeTruthy();
  });

  it("is the not-found page for a member, and asks nothing", async () => {
    mocks.getCurrentUser.mockResolvedValue(ok(member));
    renderApp(PATH);
    expect(await screen.findByRole("heading", { name: /not found/i })).toBeTruthy();
    expect(mocks.listProviderConfigs).not.toHaveBeenCalled();
  });

  it("sends a signed-out visitor to sign in, and back", async () => {
    mocks.getCurrentUser.mockResolvedValue(fail("unauthorized", 401));
    renderApp(PATH);
    await waitFor(() =>
      expect(screen.getByTestId("where").textContent).toBe(
        `/login?next=${encodeURIComponent(PATH)}`,
      ),
    );
  });

  it("is in French", async () => {
    await setLanguage("fr");
    mocks.getProviderSettings.mockResolvedValue(
      ok(settings({ structuring: chosen("flash-off", "flash", { unusable: ["disabled"] }) })),
    );
    const { container } = renderApp(PATH);
    expect(
      await screen.findByRole("heading", { name: "Réglages des fournisseurs d’IA" }),
    ).toBeTruthy();
    expect(await screen.findByText("Choix actuel : configuration par défaut")).toBeTruthy();
    expect(screen.getByText(/enregistré par root@example.org le 03\/10\/2026/)).toBeTruthy();
    expect(screen.getAllByText("Inutilisable").length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Enregistrer les choix" })).toBeTruthy();
    await expectNoCriticalIssues(container);
  });

  it.each([
    ["en", "Provider setting changed", "Retrieval: configuration default → sonar"],
    ["fr", "Réglage de fournisseur modifié", "Recherche : configuration par défaut → sonar"],
  ] as const)("shows a change in the usage log (%s)", async (language, kind, detail) => {
    await setLanguage(language);
    const change: UsageEvent = {
      id: "e1",
      time: "2026-10-28T10:41:00Z",
      kind: "provider_settings_changed",
      organisation_id: null,
      organisation_name: null,
      user_email: "root@example.org",
      run_id: null,
      run_status: null,
      run_counted: null,
      run_cost_eur: null,
      failure: null,
      role: "retrieval",
      previous_config_id: null,
      new_config_id: "sonar",
    };
    mocks.listAdminOrganisations.mockResolvedValue(ok({ organisations: [] }));
    mocks.searchUsageEvents.mockResolvedValue(
      ok({ events: [change], total: 1, next_cursor: null }),
    );
    renderApp("/admin/usage-log");
    const row = within(await screen.findByRole("table")).getAllByRole("row")[1] as HTMLElement;
    expect(
      within(row)
        .getAllByRole("cell")
        .slice(1)
        .map((cell) => cell.textContent),
    ).toEqual(["—", "root@example.org", kind, detail]);
  });
});
