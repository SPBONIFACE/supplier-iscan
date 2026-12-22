import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DataDeletionRequest, MemberOrganisation } from "../lib/api";
import { admin, expectNoCriticalIssues, fail, member, ok, renderApp } from "../test/utils";
import { POLL_INTERVAL_MS } from "./OrganisationPage";

const mocks = vi.hoisted(() => ({
  getCurrentUser: vi.fn(),
  getOrganisation: vi.fn(),
  getLatestOrganisationDataDeletion: vi.fn(),
  previewOrganisationDataDeletion: vi.fn(),
  requestOrganisationDataDeletion: vi.fn(),
  getOrganisationDataDeletion: vi.fn(),
  listRuns: vi.fn(),
  getOrganisationActivation: vi.fn(),
}));

vi.mock("../lib/api", () => ({ api: mocks, setUnauthorizedHandler: vi.fn() }));

const where = () => screen.getByTestId("where").textContent;

const organisation = (changes: Partial<MemberOrganisation> = {}): MemberOrganisation => ({
  name: "Corvane Group",
  status: "active",
  seat_limit: 4,
  profile_quota: 9,
  profiles_remaining: 4,
  run_refusal_reason: null,
  access_ends_at: "2027-03-31T00:00:00Z",
  comparison_max_profiles: 10,
  ...changes,
});

const counts = {
  profiles: 14,
  source_documents: 612,
  facts: 1284,
  assessment_statements: 203,
  buyer_inputs: 37,
  identity_chats: 15,
};

const request = (changes: Partial<DataDeletionRequest> = {}): DataDeletionRequest => ({
  id: "77777777-7777-4777-8777-777777777777",
  status: "pending",
  requested_by: member.id,
  requested_by_email: member.email,
  requested_at: "2026-10-28T10:58:00Z",
  completed_at: null,
  counts: null,
  ...changes,
});
const completed = (changes: Partial<DataDeletionRequest> = {}) =>
  request({ status: "completed", completed_at: "2026-10-28T11:03:00Z", counts, ...changes });

const MISMATCH =
  "Error: the name does not match the organisation's name. Type it exactly, with its capitals and spaces.";

const requestButton = () => screen.getByRole("button", { name: "Request deletion of all data…" });

beforeEach(() => {
  for (const mock of Object.values(mocks)) mock.mockReset();
  mocks.getCurrentUser.mockResolvedValue(ok(member));
  mocks.getOrganisation.mockResolvedValue(ok(organisation()));
  mocks.getLatestOrganisationDataDeletion.mockResolvedValue(fail("not_found", 404));
  mocks.previewOrganisationDataDeletion.mockResolvedValue(ok(counts));
});

afterEach(() => {
  vi.useRealTimers();
});

describe("Data and access page", () => {
  it("shows the access end and profiles used, no seats line, and the request button", async () => {
    const view = renderApp("/organisation");
    expect(await screen.findByRole("heading", { name: "Data and access", level: 1 })).toBeTruthy();
    await screen.findByText("Mar 31, 2027");
    expect(screen.getByText("5 of 9")).toBeTruthy();
    expect(screen.queryByText(/Seats/)).toBeNull();
    expect(
      screen.getByRole("heading", { name: "Delete all of the organisation's data", level: 2 }),
    ).toBeTruthy();
    expect(requestButton()).toBeTruthy();
    expect(screen.getByRole("link", { name: "Organisation" }).getAttribute("aria-current")).toBe(
      "page",
    );
    await expectNoCriticalIssues(view.container);
  });

  it("says when the access has no end and no quota", async () => {
    mocks.getOrganisation.mockResolvedValue(
      ok(organisation({ access_ends_at: null, profile_quota: null, profiles_remaining: null })),
    );
    renderApp("/organisation");
    expect(await screen.findByText("No end date")).toBeTruthy();
    expect(screen.getByText("No profile quota")).toBeTruthy();
  });
});

describe("Data and access, confirmation step", () => {
  it("shows the preview counts and enables Delete all data only once the exact name is typed", async () => {
    const user = userEvent.setup();
    renderApp("/organisation");
    await screen.findByText("Mar 31, 2027");
    const opener = requestButton();
    await user.click(opener);
    const dialog = await screen.findByRole("dialog", {
      name: "Delete all of Corvane Group's data?",
    });
    await within(dialog).findByText("1,284");
    for (const [label, value] of [
      ["Profiles", "14"],
      ["Source documents", "612"],
      ["Facts", "1,284"],
      ["Assessment statements", "203"],
      ["Buyer inputs", "37"],
      ["Identity chats", "15"],
    ]) {
      const term = within(dialog).getByText(label as string);
      expect(term.tagName).toBe("DT");
      expect(term.nextElementSibling?.textContent).toBe(value);
    }
    expect(dialog.textContent).toContain("This cannot be undone. All members lose these profiles.");
    await waitFor(() =>
      expect(document.activeElement?.textContent).toBe("Delete all of Corvane Group's data?"),
    );
    // Focus order of the mock-up: name field, Cancel, Delete all data.
    await user.tab();
    const field = within(dialog).getByLabelText("Type the organisation name to confirm");
    expect(document.activeElement).toBe(field);
    await user.tab();
    expect(document.activeElement?.textContent).toBe("Cancel");
    await user.tab();
    const confirm = within(dialog).getByRole("button", { name: "Delete all data" });
    expect(document.activeElement).toBe(confirm);
    expect(confirm.className).toContain("btn-primary");
    expect(confirm.getAttribute("aria-disabled")).toBe("true");
    expect(within(dialog).getByText("Type the exact organisation name.").id).toBe(
      confirm.getAttribute("aria-describedby"),
    );
    await user.click(confirm);
    expect(mocks.requestOrganisationDataDeletion).not.toHaveBeenCalled();
    await user.type(field, "corvane group");
    expect(confirm.getAttribute("aria-disabled")).toBe("true");
    await user.clear(field);
    await user.type(field, "Corvane Group");
    expect(confirm.getAttribute("aria-disabled")).toBeNull();
    await expectNoCriticalIssues(document.body);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(opener);
    expect(mocks.requestOrganisationDataDeletion).not.toHaveBeenCalled();
  });

  it("announces a preview that cannot be loaded, and offers only Cancel", async () => {
    mocks.previewOrganisationDataDeletion.mockResolvedValue(fail("unavailable", 503));
    const user = userEvent.setup();
    renderApp("/organisation");
    await screen.findByText("Mar 31, 2027");
    await user.click(requestButton());
    const dialog = await screen.findByRole("dialog");
    expect((await within(dialog).findByRole("alert")).textContent).toContain(
      "the data to delete could not be counted",
    );
    expect(within(dialog).queryByRole("button", { name: "Delete all data" })).toBeNull();
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("Data and access, request and progress", () => {
  it("requests the deletion, shows progress, polls until completed, then shows the confirmation with counts and time", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mocks.requestOrganisationDataDeletion.mockResolvedValue(ok(request()));
    mocks.getOrganisationDataDeletion.mockResolvedValueOnce(ok(request()));
    mocks.getOrganisationDataDeletion.mockResolvedValue(ok(completed()));
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderApp("/organisation");
    await screen.findByText("Mar 31, 2027");
    await user.click(requestButton());
    const dialog = await screen.findByRole("dialog");
    await user.type(
      await within(dialog).findByLabelText("Type the organisation name to confirm"),
      "Corvane Group{Enter}",
    );
    expect(mocks.requestOrganisationDataDeletion).toHaveBeenCalledWith("Corvane Group");
    expect(screen.queryByRole("dialog")).toBeNull();
    const progress = await screen.findByText(
      "Deletion requested on Oct 28, 2026, 10:58 UTC by marie@example.org · in progress",
    );
    const region = progress.closest("[role=status]") as HTMLElement;
    await waitFor(() => expect(document.activeElement).toBe(region));
    // No second request while one is pending.
    expect(screen.queryByRole("button", { name: /Request deletion/ })).toBeNull();

    await act(() => vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS));
    expect(mocks.getOrganisationDataDeletion).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/in progress/)).toBeTruthy();
    await act(() => vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS));
    expect(mocks.getOrganisationDataDeletion).toHaveBeenCalledTimes(2);
    expect(mocks.getOrganisationDataDeletion).toHaveBeenCalledWith(request().id);

    expect(await screen.findByText("Deletion confirmed.")).toBeTruthy();
    expect(region.textContent).toContain(
      "All of Corvane Group's profile data was deleted on Oct 28, 2026, 11:03 UTC.",
    );
    const table = screen.getByRole("table", { name: "Deleted items per data class" });
    expect(within(table).getAllByRole("row")).toHaveLength(7);
    expect(within(table).getByText("1,284")).toBeTruthy();
    expect(
      screen.getByText("Request by marie@example.org on Oct 28, 2026, 10:58 UTC"),
    ).toBeTruthy();
    // Owner-approved deviation: no e-mail line and no PDF.
    expect(screen.queryByText(/confirmation was sent/)).toBeNull();
    expect(screen.queryByText(/PDF/)).toBeNull();
    // Polling stopped.
    await act(() => vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 3));
    expect(mocks.getOrganisationDataDeletion).toHaveBeenCalledTimes(2);
  });

  it("stops polling when the page goes", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mocks.getLatestOrganisationDataDeletion.mockResolvedValue(ok(request()));
    mocks.getOrganisationDataDeletion.mockResolvedValue(ok(request()));
    const view = renderApp("/organisation");
    await screen.findByText(/in progress/);
    await act(() => vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS));
    expect(mocks.getOrganisationDataDeletion).toHaveBeenCalledTimes(1);
    view.unmount();
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 3);
    expect(mocks.getOrganisationDataDeletion).toHaveBeenCalledTimes(1);
  });

  it("keeps showing the latest record on a later visit, to every member", async () => {
    mocks.getLatestOrganisationDataDeletion.mockResolvedValue(
      ok(completed({ requested_by: "x", requested_by_email: "camille@example.org" })),
    );
    const view = renderApp("/organisation");
    expect(await screen.findByText("Deletion confirmed.")).toBeTruthy();
    expect(
      screen.getByText("Request by camille@example.org on Oct 28, 2026, 10:58 UTC"),
    ).toBeTruthy();
    expect(screen.getByRole("table", { name: "Deleted items per data class" })).toBeTruthy();
    // New data can be deleted again later.
    expect(requestButton()).toBeTruthy();
    expect(mocks.getOrganisationDataDeletion).not.toHaveBeenCalled();
    await expectNoCriticalIssues(view.container);
  });

  it("names a requester whose account is gone as a former member", async () => {
    mocks.getLatestOrganisationDataDeletion.mockResolvedValue(
      ok(completed({ requested_by: null, requested_by_email: null })),
    );
    renderApp("/organisation");
    expect(
      await screen.findByText("Request by a former member on Oct 28, 2026, 10:58 UTC"),
    ).toBeTruthy();
  });

  it("says plainly that a failed request did not finish, and offers to request it again", async () => {
    mocks.getLatestOrganisationDataDeletion.mockResolvedValue(ok(request({ status: "failed" })));
    mocks.requestOrganisationDataDeletion.mockResolvedValue(
      ok(request({ id: "88888888-8888-4888-8888-888888888888" })),
    );
    const user = userEvent.setup();
    renderApp("/organisation");
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("The deletion could not be completed.");
    expect(alert.textContent).toContain("Request it again to complete it.");
    expect(alert.textContent).not.toMatch(/Error:/);
    await user.click(screen.getByRole("button", { name: "Request deletion again…" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(
      await within(dialog).findByLabelText("Type the organisation name to confirm"),
      "Corvane Group",
    );
    await user.click(within(dialog).getByRole("button", { name: "Delete all data" }));
    expect(await screen.findByText(/in progress/)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows the pending request of another member when the request answers 409", async () => {
    mocks.requestOrganisationDataDeletion.mockResolvedValue({
      ...fail("conflict", 409),
      pendingDeletionId: "99999999-9999-4999-8999-999999999999",
    });
    mocks.getOrganisationDataDeletion.mockResolvedValue(
      ok(
        request({
          id: "99999999-9999-4999-8999-999999999999",
          requested_by_email: "camille@example.org",
        }),
      ),
    );
    const user = userEvent.setup();
    renderApp("/organisation");
    await screen.findByText("Mar 31, 2027");
    await user.click(requestButton());
    const dialog = await screen.findByRole("dialog");
    await user.type(
      await within(dialog).findByLabelText("Type the organisation name to confirm"),
      "Corvane Group{Enter}",
    );
    expect(await screen.findByText(/by camille@example\.org · in progress/)).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("announces an error in the step when the request fails", async () => {
    mocks.requestOrganisationDataDeletion.mockResolvedValue(fail("unavailable", 503));
    const user = userEvent.setup();
    renderApp("/organisation");
    await screen.findByText("Mar 31, 2027");
    await user.click(requestButton());
    const dialog = await screen.findByRole("dialog");
    await user.type(
      await within(dialog).findByLabelText("Type the organisation name to confirm"),
      "Corvane Group{Enter}",
    );
    const message = await within(dialog).findByText(
      "Error: the deletion could not be requested. Nothing was deleted. Try again in a few minutes.",
    );
    expect(message.closest("[role=alert]")).toBeTruthy();
  });
});

describe("Data and access while an acceptance is pending", () => {
  it("is reachable past the routing guard; the server checks the typed name", async () => {
    mocks.getCurrentUser.mockResolvedValue(
      ok({ ...member, organisation_acceptance_required: "renewal" }),
    );
    mocks.getOrganisation.mockResolvedValue({
      ...fail("refused", 403),
      accessReason: "organisation_acceptance_renewal_required",
    });
    mocks.requestOrganisationDataDeletion.mockResolvedValue(
      fail("validation", 422, [{ field: "organisation_name", message: "Does not match." }]),
    );
    const user = userEvent.setup();
    const view = renderApp("/organisation");
    expect(await screen.findByRole("heading", { name: "Data and access", level: 1 })).toBeTruthy();
    expect(where()).toBe("/organisation");
    expect(
      await screen.findByText(
        "The access details are shown again once the pending acceptance is complete.",
      ),
    ).toBeTruthy();
    // The top bar offers this page and sign-out, nothing of the workspace.
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(
      within(nav)
        .getAllByRole("link")
        .map((link) => link.textContent),
    ).toEqual(["Organisation"]);
    expect(screen.getByRole("button", { name: "Sign out" })).toBeTruthy();
    await expectNoCriticalIssues(view.container);

    await user.click(requestButton());
    const dialog = await screen.findByRole("dialog", {
      name: "Delete all of your organisation's data?",
    });
    const field = await within(dialog).findByLabelText("Type the organisation name to confirm");
    await user.type(field, "Corvane Grp{Enter}");
    expect(mocks.requestOrganisationDataDeletion).toHaveBeenCalledWith("Corvane Grp");
    await waitFor(() => expect(document.activeElement).toBe(field));
    expect(field.getAttribute("aria-invalid")).toBe("true");
    const fieldError = dialog.querySelector(".errmsg") as HTMLElement;
    expect(fieldError.textContent).toBe(MISMATCH);
    expect(fieldError.id).toBe(field.getAttribute("aria-describedby")?.split(" ")[0]);
    // Enter keeps the focus in the field, so the error must reach screen readers through an alert.
    expect(within(dialog).getByRole("alert").textContent).toBe(MISMATCH);
  });

  it("announces the name mismatch when the request is sent with the button, and focuses the invalid field", async () => {
    mocks.getCurrentUser.mockResolvedValue(
      ok({ ...member, organisation_acceptance_required: "renewal" }),
    );
    mocks.getOrganisation.mockResolvedValue({
      ...fail("refused", 403),
      accessReason: "organisation_acceptance_renewal_required",
    });
    mocks.requestOrganisationDataDeletion.mockResolvedValue(
      fail("validation", 422, [{ field: "organisation_name", message: "Does not match." }]),
    );
    const user = userEvent.setup();
    renderApp("/organisation");
    await user.click(await screen.findByRole("button", { name: "Request deletion of all data…" }));
    const dialog = await screen.findByRole("dialog");
    const field = await within(dialog).findByLabelText("Type the organisation name to confirm");
    await user.type(field, "Corvane Grp");
    // The live region exists, empty, before the error, so the error is announced when it appears.
    const region = within(dialog).getByRole("alert");
    expect(region.textContent).toBe("");
    const states: string[] = [];
    field.addEventListener("focus", () => states.push(String(field.getAttribute("aria-invalid"))));
    await user.click(within(dialog).getByRole("button", { name: "Delete all data" }));
    await waitFor(() => expect(region.textContent).toBe(MISMATCH));
    await waitFor(() => expect(document.activeElement).toBe(field));
    // The field is already marked invalid when it receives the focus.
    expect(states).toEqual(["true"]);
    // Typing again clears the error, and a second mismatch is announced again.
    await user.type(field, "!");
    expect(region.textContent).toBe("");
    await user.keyboard("{Enter}");
    await waitFor(() => expect(region.textContent).toBe(MISMATCH));
  });

  it("still sends every other page to the acceptance screen", async () => {
    mocks.getCurrentUser.mockResolvedValue(
      ok({ ...member, organisation_acceptance_required: "renewal" }),
    );
    mocks.getOrganisationActivation.mockResolvedValue(fail("unavailable", 503));
    renderApp("/workspace");
    await waitFor(() => expect(where()).toBe("/activation?next=%2Fworkspace"));
    // Let the activation screen settle before the test ends.
    await waitFor(() => expect(mocks.getOrganisationActivation).toHaveBeenCalled());
    await act(async () => {});
    expect(mocks.listRuns).not.toHaveBeenCalled();
  });
});

describe("Data and access for a hosted administrator", () => {
  it("says deletion is for members only and offers no request", async () => {
    mocks.getCurrentUser.mockResolvedValue(ok(admin));
    mocks.getOrganisation.mockResolvedValue(fail("not_found", 404));
    mocks.getLatestOrganisationDataDeletion.mockResolvedValue({
      ...fail("refused", 403),
      reason: "members_only",
    });
    renderApp("/organisation");
    expect(
      await screen.findByText(
        "Deleting the organisation's data is for the members of the organisation only.",
      ),
    ).toBeTruthy();
    await waitFor(() => expect(mocks.getOrganisation).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByRole("button", { name: /Request deletion/ })).toBeNull();
    // Only the members-only message: no access block and no load error beside it.
    expect(screen.queryByText("The access details could not be loaded.")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Access" })).toBeNull();
  });
});

describe("Data and access in French", () => {
  it("shows the page, the step and the record in French", async () => {
    const { initI18n } = await import("../i18n");
    await initI18n("fr");
    mocks.getLatestOrganisationDataDeletion.mockResolvedValue(ok(completed()));
    const user = userEvent.setup();
    renderApp("/organisation");
    expect(await screen.findByRole("heading", { name: "Données et accès", level: 1 })).toBeTruthy();
    expect(await screen.findByText("Suppression confirmée.")).toBeTruthy();
    expect(
      screen.getByText(
        /Toutes les données de profils de Corvane Group ont été supprimées le 28\/10\/2026/,
      ),
    ).toBeTruthy();
    expect(screen.getByText("Demande de marie@example.org le 28/10/2026 10:58 UTC")).toBeTruthy();
    expect(screen.getByText("Conversations d’identification")).toBeTruthy();
    await user.click(
      screen.getByRole("button", { name: "Demander la suppression de toutes les données…" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Supprimer toutes les données de Corvane Group ?",
    });
    expect(
      await within(dialog).findByLabelText("Saisissez le nom de l’organisation pour confirmer"),
    ).toBeTruthy();
    expect(
      within(dialog).getByRole("button", { name: "Supprimer toutes les données" }),
    ).toBeTruthy();
    expect(within(dialog).getByText("Saisissez le nom exact de l’organisation.")).toBeTruthy();
  });
});
