// The public crawler contact page (#238). The owner's texts are marked placeholders only.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../i18n";
import type { CrawlerContact, Language } from "../lib/api";
import { expectNoCriticalIssues, fail, member, ok, renderApp } from "../test/utils";

const mocks = vi.hoisted(() => ({
  getCurrentUser: vi.fn(),
  getCrawlerContact: vi.fn(),
  getDemoProfiles: vi.fn(),
  listRuns: vi.fn(),
  getOrganisation: vi.fn(),
  getCurrentDocument: vi.fn(),
}));

vi.mock("../lib/api", () => ({ api: mocks, setUnauthorizedHandler: vi.fn() }));

const USER_AGENT = "SupplierIScan/1.0 (+https://iscan.example/crawler)";
const statement = (language: Language) =>
  `[Placeholder: crawler statement (${language}), to be supplied by the owner]`;
const procedure = (language: Language) =>
  `[Placeholder: takedown procedure (${language}), to be supplied by the owner]`;

const contact = (language: Language, over: Partial<CrawlerContact> = {}): CrawlerContact => ({
  language,
  service_name: "Supplier iScan",
  user_agent: USER_AGENT,
  contact_url: "https://iscan.example/crawler",
  contact_email: "crawler@iscan.example",
  crawler_statement: statement(language),
  takedown_procedure: procedure(language),
  ...over,
});

const where = () => screen.getByTestId("where").textContent;
const page = () => screen.findByRole("heading", { level: 1, name: /crawler|robot/ });

beforeEach(async () => {
  vi.clearAllMocks();
  await i18n.changeLanguage("en");
  mocks.getCurrentUser.mockResolvedValue(fail("unauthorized", 401));
  mocks.getCrawlerContact.mockImplementation(async (language: Language) => ok(contact(language)));
  mocks.getDemoProfiles.mockResolvedValue(ok({ items: [], disclaimer: "[Placeholder: demo]" }));
  mocks.listRuns.mockResolvedValue(ok({ items: [] }));
  mocks.getOrganisation.mockResolvedValue(ok(null));
  mocks.getCurrentDocument.mockResolvedValue(fail("not_found", 404));
});

describe("crawler contact page", () => {
  it("is public: a signed-out visitor stays on it and sees what the crawler sends and honours", async () => {
    renderApp("/crawler");
    expect(await page()).toBeTruthy();
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(
      "About the Supplier iScan crawler",
    );
    expect(where()).toBe("/crawler");
    expect(mocks.getCrawlerContact).toHaveBeenCalledWith("en");
    // The exact User-Agent of the crawler.
    expect(screen.getByText(USER_AGENT).tagName).toBe("CODE");
    expect(screen.getByText("The link in the User-Agent points to this page.")).toBeTruthy();
    // The honoured signals of the mock-up.
    const honoured = within(screen.getByRole("region", { name: "What it honours" }));
    expect(honoured.getAllByRole("listitem")).toHaveLength(3);
    for (const signal of ["robots.txt", "TDM reservations", "Suppression list"]) {
      expect(honoured.getByText(signal)).toBeTruthy();
    }
    expect(screen.getByText(/blocks aimed at AI crawlers/)).toBeTruthy();
    expect(
      screen.getByText(/tdm-reservation header and \/\.well-known\/tdmrep\.json/),
    ).toBeTruthy();
    // The owner's texts, as returned, in the page language.
    expect(screen.getByText(statement("en")).closest("[lang]")?.getAttribute("lang")).toBe("en");
    expect(screen.getByText(procedure("en"))).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Rights complaint and takedown" })).toBeTruthy();
    // The published contact address.
    const aside = screen.getByRole("complementary", { name: "Contact" });
    const mail = within(aside).getByRole("link", { name: "crawler@iscan.example" });
    expect(mail.getAttribute("href")).toBe("mailto:crawler@iscan.example");
    expect(within(aside).getByRole("link", { name: "legal notices" }).getAttribute("href")).toBe(
      "/legal/legal-notices",
    );
    // No form before beta.
    expect(screen.queryByRole("form")).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("tolerates a trailing slash", async () => {
    renderApp("/crawler/");
    expect(await page()).toBeTruthy();
    expect(screen.getByText(USER_AGENT)).toBeTruthy();
  });

  it("keeps the owner's paragraphs", async () => {
    mocks.getCrawlerContact.mockResolvedValue(
      ok(
        contact("en", {
          takedown_procedure:
            "[Placeholder: takedown procedure, paragraph 1, to be supplied by the owner]\n\n[Placeholder: paragraph 2, to be supplied by the owner]",
        }),
      ),
    );
    renderApp("/crawler");
    const first = await screen.findByText(
      "[Placeholder: takedown procedure, paragraph 1, to be supplied by the owner]",
    );
    expect(first.tagName).toBe("P");
    expect(
      screen.getByText("[Placeholder: paragraph 2, to be supplied by the owner]").tagName,
    ).toBe("P");
  });

  it("is reachable signed in, with the workspace navigation", async () => {
    mocks.getCurrentUser.mockResolvedValue(ok(member));
    renderApp("/crawler");
    expect(await page()).toBeTruthy();
    expect(await screen.findByRole("navigation", { name: "Main" })).toBeTruthy();
    expect(where()).toBe("/crawler");
  });

  it("is reachable from the demo through the footer", async () => {
    const user = userEvent.setup();
    renderApp("/demo");
    const legal = await screen.findByRole("navigation", { name: "Legal" });
    await user.click(within(legal).getByRole("link", { name: "Crawler contact" }));
    expect(await page()).toBeTruthy();
    expect(where()).toBe("/crawler");
  });

  it("shows a plain error with a retry action when the API fails", async () => {
    mocks.getCrawlerContact.mockResolvedValueOnce(fail("unavailable", 503));
    const user = userEvent.setup();
    renderApp("/crawler");
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("could not be loaded");
    await user.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(USER_AGENT)).toBeTruthy();
  });

  it("works in French and follows a language change", async () => {
    await i18n.changeLanguage("fr");
    const user = userEvent.setup();
    renderApp("/crawler");
    expect(
      await screen.findByRole("heading", { level: 1, name: "À propos du robot de Supplier iScan" }),
    ).toBeTruthy();
    expect(mocks.getCrawlerContact).toHaveBeenCalledWith("fr");
    expect(screen.getByText(statement("fr")).closest("[lang]")?.getAttribute("lang")).toBe("fr");
    expect(screen.getByRole("heading", { name: "Ce qu’il respecte" })).toBeTruthy();
    expect(screen.getByText("Réserves de fouille (TDM)")).toBeTruthy();
    expect(screen.getByRole("complementary", { name: "Contact" }).textContent).toContain(
      "Contact publié",
    );
    await user.click(screen.getByRole("button", { name: /English/ }));
    expect(
      await screen.findByRole("heading", { level: 1, name: "About the Supplier iScan crawler" }),
    ).toBeTruthy();
    expect(await screen.findByText(statement("en"))).toBeTruthy();
    expect(mocks.getCrawlerContact).toHaveBeenLastCalledWith("en");
  });

  it("can be used with the keyboard alone, in the mock-up's focus order", async () => {
    const user = userEvent.setup();
    renderApp("/crawler");
    await screen.findByText(USER_AGENT);
    const focusOrder: string[] = [];
    for (let step = 0; step < 9; step += 1) {
      await user.tab();
      const active = document.activeElement as HTMLElement;
      focusOrder.push(active.textContent?.trim() ?? "");
    }
    expect(focusOrder).toEqual([
      "Skip to content",
      "Supplier iScan", // the app shell's brand link
      "EN",
      "FR",
      "crawler@iscan.example",
      "legal notices",
      "Privacy notice",
      "Legal notices",
      "Crawler contact",
    ]);
    // The legal-notices link opens its page with Enter.
    screen.getByRole("link", { name: "legal notices" }).focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(where()).toBe("/legal/legal-notices"));
    expect(await screen.findByText("Not yet published.")).toBeTruthy();
  });
});

describe("accessibility of the crawler contact page (axe, no critical issue)", () => {
  for (const language of ["en", "fr"] as const) {
    it(`page and error in ${language}`, async () => {
      await i18n.changeLanguage(language);
      const view = renderApp("/crawler");
      await screen.findByText(USER_AGENT);
      await expectNoCriticalIssues(view.container);
      view.unmount();

      mocks.getCrawlerContact.mockResolvedValueOnce(fail("unavailable", 503));
      const error = renderApp("/crawler");
      await screen.findByRole("alert");
      await expectNoCriticalIssues(error.container);
    });
  }
});
