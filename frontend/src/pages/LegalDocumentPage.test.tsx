// The published privacy notice and legal notices, linked from every page's footer (#238). Only
// marked placeholder documents are used.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../i18n";
import type { DocumentKind, DocumentVersion, Language } from "../lib/api";
import { expectNoCriticalIssues, fail, member, ok, renderApp } from "../test/utils";

const mocks = vi.hoisted(() => ({
  getCurrentUser: vi.fn(),
  getCurrentDocument: vi.fn(),
  downloadDocumentFile: vi.fn(),
  listRuns: vi.fn(),
  getOrganisation: vi.fn(),
}));

vi.mock("../lib/api", () => ({ api: mocks, setUnauthorizedHandler: vi.fn() }));

const PLACEHOLDER_FILE = "[Placeholder: privacy notice, to be supplied by the owner]";

const version = (over: Partial<DocumentVersion> = {}): DocumentVersion => ({
  id: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
  kind: "privacy_notice",
  language: "en",
  version: "1.0",
  material: true,
  content_hash: "0".repeat(64),
  published_at: "2026-11-30T09:00:00Z",
  file_name: "privacy-notice-placeholder.pdf",
  media_type: "application/pdf",
  size_bytes: PLACEHOLDER_FILE.length,
  current: true,
  ...over,
});

/** Published in these languages only. */
const publishedIn = (...languages: Language[]) =>
  mocks.getCurrentDocument.mockImplementation(async (kind: DocumentKind, lang: Language) =>
    languages.includes(lang) ? ok(version({ kind, language: lang })) : fail("not_found", 404),
  );

const where = () => screen.getByTestId("where").textContent;
const saved: string[] = [];

beforeEach(async () => {
  vi.clearAllMocks();
  saved.length = 0;
  await i18n.changeLanguage("en");
  mocks.getCurrentUser.mockResolvedValue(fail("unauthorized", 401));
  mocks.listRuns.mockResolvedValue(ok({ items: [] }));
  mocks.getOrganisation.mockResolvedValue(ok(null));
  publishedIn("en", "fr");
  mocks.downloadDocumentFile.mockResolvedValue(
    ok({ blob: new Blob([PLACEHOLDER_FILE]), filename: "privacy-notice-placeholder.pdf" }),
  );
  URL.createObjectURL = vi.fn(() => "blob:test");
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    saved.push(this.download);
  });
});

describe("published legal documents", () => {
  it("shows the privacy notice in the UI language, without a session, and downloads it", async () => {
    const user = userEvent.setup();
    renderApp("/legal/privacy-notice");
    expect(await screen.findByRole("heading", { level: 1, name: "Privacy notice" })).toBeTruthy();
    expect(await screen.findByText(/Version 1\.0 · English · published Nov 30, 2026/)).toBeTruthy();
    expect(where()).toBe("/legal/privacy-notice");
    expect(mocks.getCurrentDocument).toHaveBeenCalledWith("privacy_notice", "en");
    await user.click(screen.getByRole("button", { name: "Download Privacy notice, version 1.0" }));
    await waitFor(() => expect(saved).toEqual(["privacy-notice-placeholder.pdf"]));
    expect(mocks.downloadDocumentFile).toHaveBeenCalledWith(version().id);
    // The download helper releases the file after a moment: wait for it before the test ends.
    await waitFor(() => expect(URL.revokeObjectURL).toHaveBeenCalled(), { timeout: 3000 });
  });

  it("shows the legal notices, signed in too", async () => {
    mocks.getCurrentUser.mockResolvedValue(ok(member));
    renderApp("/legal/legal-notices");
    expect(await screen.findByRole("heading", { level: 1, name: "Legal notices" })).toBeTruthy();
    expect(await screen.findByText(/Version 1\.0 · English/)).toBeTruthy();
    expect(mocks.getCurrentDocument).toHaveBeenCalledWith("legal_notices", "en");
    expect(await screen.findByRole("navigation", { name: "Main" })).toBeTruthy();
  });

  it("offers the other language when the notice is not published in the UI language", async () => {
    publishedIn("fr");
    const user = userEvent.setup();
    renderApp("/legal/privacy-notice");
    expect(await screen.findByText("This document is not published in English.")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Show it in Français" }));
    expect(await screen.findByText(/Version 1\.0 · Français/)).toBeTruthy();
    expect(
      screen.getByText(
        "Shown in Français: this document is not published in the interface language.",
      ),
    ).toBeTruthy();
    expect(mocks.getCurrentDocument).toHaveBeenLastCalledWith("privacy_notice", "fr");
  });

  it("says plainly that a notice published in no language is not yet published", async () => {
    publishedIn();
    renderApp("/legal/legal-notices");
    const note = await screen.findByText("Not yet published.");
    expect(note.closest("[role]")?.getAttribute("role")).toBe("status");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Page not found" })).toBeNull();
    expect(screen.getByRole("heading", { level: 1, name: "Legal notices" })).toBeTruthy();
    expect(mocks.getCurrentDocument).toHaveBeenCalledWith("legal_notices", "en");
    expect(mocks.getCurrentDocument).toHaveBeenCalledWith("legal_notices", "fr");
  });

  it("shows a plain error with a retry action when the API fails", async () => {
    mocks.getCurrentDocument.mockResolvedValueOnce(fail("unavailable", 503));
    const user = userEvent.setup();
    renderApp("/legal/privacy-notice");
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("could not be loaded");
    await user.click(within(alert).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/Version 1\.0 · English/)).toBeTruthy();
  });

  it("works in French", async () => {
    await i18n.changeLanguage("fr");
    publishedIn("en");
    renderApp("/legal/legal-notices");
    expect(await screen.findByRole("heading", { level: 1, name: "Mentions légales" })).toBeTruthy();
    expect(await screen.findByText("Ce document n’est pas publié en Français.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "L’afficher en English" })).toBeTruthy();
  });

  it("can be used with the keyboard alone", async () => {
    publishedIn("fr");
    const user = userEvent.setup();
    renderApp("/legal/privacy-notice");
    const offer = await screen.findByRole("button", { name: "Show it in Français" });
    offer.focus();
    await user.keyboard("{Enter}");
    const download = await screen.findByRole("button", {
      name: "Download Privacy notice, version 1.0",
    });
    download.focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(saved).toEqual(["privacy-notice-placeholder.pdf"]));
    await waitFor(() => expect(URL.revokeObjectURL).toHaveBeenCalled(), { timeout: 3000 });
  });
});

describe("accessibility of the legal document pages (axe, no critical issue)", () => {
  for (const language of ["en", "fr"] as const) {
    it(`published, other language and not published in ${language}`, async () => {
      await i18n.changeLanguage(language);
      const published = renderApp("/legal/privacy-notice");
      await screen.findByText(/Version 1\.0/);
      await expectNoCriticalIssues(published.container);
      published.unmount();

      publishedIn(language === "en" ? "fr" : "en");
      const elsewhere = renderApp("/legal/privacy-notice");
      await screen.findByRole("button", { name: /Show it|L’afficher/ });
      await expectNoCriticalIssues(elsewhere.container);
      elsewhere.unmount();

      publishedIn();
      const none = renderApp("/legal/legal-notices");
      await screen.findByText(/Not yet published|Pas encore publié/);
      await expectNoCriticalIssues(none.container);
    });
  }
});
