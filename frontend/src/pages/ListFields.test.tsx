// A list field on the card, the demo card and the comparison (#230, mock-ups 230-card-production-sites and
// 230-comparison-production-sites): one row per entry, the label once with the count, the position of the
// next rows for assistive technology, the values joined in the header details, each entry reviewed on its
// own, and a comparison cell with the count and every entry.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ComparisonRun, DemoProfile, DemoRun, Fact, ProfileDefinition } from "../lib/api";
import { fieldRows, groupFacts } from "../lib/factGroups";
import {
  CARD_PATH,
  makeAssessment,
  makeDefinition,
  makeFact,
  makeField,
  makeInputs,
  makeNotFound,
  makeRun,
} from "../test/cardFixtures";
import { expectNoSeriousIssues, fail, member, ok, renderApp } from "../test/utils";

const mocks = vi.hoisted(() => ({
  getCurrentUser: vi.fn(),
  getOrganisation: vi.fn(),
  listRuns: vi.fn(),
  getRun: vi.fn(),
  listRunFacts: vi.fn(),
  getProfileDefinition: vi.fn(),
  getRunAssessment: vi.fn(),
  getRunBuyerInputs: vi.fn(),
  reviewFact: vi.fn(),
  listRunFailures: vi.fn(),
  listRunSources: vi.fn(),
  getDisclosure: vi.fn(),
  getComparison: vi.fn(),
  getDemoProfiles: vi.fn(),
  getDemoProfile: vi.fn(),
  getDemoComparison: vi.fn(),
  getDemoProfileDefinition: vi.fn(),
  downloadDemoProfilePdf: vi.fn(),
}));

vi.mock("../lib/api", () => ({ api: mocks, setUnauthorizedHandler: vi.fn() }));

const SECTION = "production_footprint";
const PLANTS = "production_sites";

/** The fixtures' definition with a "Production footprint" section holding a list field. */
const definition = (language: "en" | "fr" = "en"): ProfileDefinition => {
  const base = makeDefinition(language);
  const fr = language === "fr";
  return {
    ...base,
    sections: [
      ...base.sections.slice(0, 1),
      {
        id: SECTION,
        label: fr ? "Empreinte de production" : "Production footprint",
        fields: [
          makeField(PLANTS, fr ? "Usines de production" : "Production sites", {
            header_detail: true,
          }),
          makeField("main_products", fr ? "Produits principaux" : "Main products"),
        ],
      },
      ...base.sections.slice(1),
    ],
  };
};

const plant = (n: number, value: string, changes: Partial<Fact> = {}): Fact =>
  makeFact(PLANTS, SECTION, {
    id: `plant-${n}`,
    value,
    quote: `Quote for ${value}`,
    // A source of its own: each entry carries its own note number.
    source_id: `88888888-8888-4888-8888-88888888888${n}`,
    source_url: `https://source-${n}.example/plants`,
    publisher: `source-${n}.example`,
    ...changes,
  });

const threePlants = (): Fact[] => [
  plant(1, "Montclair-sur-Loire, France"),
  plant(2, "Penang, Malaysia", {
    source_type: "third_party",
    publisher: "packaging-weekly.example",
  }),
  plant(3, "Hamburg-Harburg, Germany", { group_level: "Aldermoor Group SE" }),
];

const cardFacts = (plants: Fact[]): Fact[] => [
  makeFact("legal_form", "company_overview", { value: "SAS" }),
  makeFact("founding_year", "company_overview", { value: "1987" }),
  makeNotFound("employee_count", "company_overview"),
  ...plants,
  makeFact("main_products", SECTION, { value: "Closures" }),
  makeFact("quality_management", "certifications", { value: "EN 9100:2018" }),
  makeNotFound("environmental_management", "certifications"),
];

/** The text of the label cell of a ledger row. */
const labelOf = (row: Element | undefined): string =>
  row?.querySelector(".f-label")?.textContent ?? "";

const ledger = () => {
  const list = screen.getByRole("list", { name: "Production footprint" });
  return within(list).getAllByRole("listitem");
};

beforeEach(async () => {
  for (const mock of Object.values(mocks)) mock.mockReset();
  mocks.getCurrentUser.mockResolvedValue(ok(member));
  mocks.getDisclosure.mockResolvedValue(ok({ language: "en", text: "disclosure" }));
  mocks.getOrganisation.mockResolvedValue(ok(null));
  mocks.listRunFailures.mockResolvedValue(fail("not_found", 404));
  mocks.listRunSources.mockResolvedValue(fail("not_found", 404));
  mocks.listRuns.mockResolvedValue(ok({ items: [makeRun()] }));
  mocks.getRunAssessment.mockResolvedValue(ok(makeAssessment()));
  mocks.getRunBuyerInputs.mockResolvedValue(ok(makeInputs()));
  mocks.getRun.mockResolvedValue(ok(makeRun({ proposed_facts: 6 })));
  mocks.listRunFacts.mockResolvedValue(ok({ items: cardFacts(threePlants()) }));
  mocks.getProfileDefinition.mockImplementation(async (language: "en" | "fr") =>
    ok(definition(language)),
  );
  const { initI18n } = await import("../i18n");
  await initI18n("en");
});

async function openCard() {
  renderApp(CARD_PATH);
  return screen.findByRole("article", { name: "Corvane Précision SAS" });
}

describe("the grouping helper", () => {
  it("keeps the API order and gives each entry its position", () => {
    const facts = cardFacts(threePlants());
    const byField = groupFacts(facts);
    expect(byField.get(PLANTS)?.map((fact) => fact.id)).toEqual(["plant-1", "plant-2", "plant-3"]);
    const fields = definition().sections[1]?.fields ?? [];
    const rows = fieldRows(fields, byField);
    expect(rows.map((row) => [row.field.id, row.fact?.id, row.n, row.total])).toEqual([
      [PLANTS, "plant-1", 1, 3],
      [PLANTS, "plant-2", 2, 3],
      [PLANTS, "plant-3", 3, 3],
      ["main_products", "fact-main_products", 1, 1],
    ]);
    expect(fieldRows(fields, new Map())[0]).toMatchObject({ fact: null, n: 1, total: 1 });
  });
});

describe("the card", () => {
  it("shows one row per entry, the label once with the count, and the position of the next rows", async () => {
    const panel = await openCard();

    const rows = ledger();
    expect(rows).toHaveLength(4); // three plants and main products
    const [first, second, third] = rows;
    expect(labelOf(first)).toBe("Production sites3 entries");
    expect(within(first as HTMLElement).getByText("3 entries")).toBeTruthy();
    expect(within(first as HTMLElement).getByText("Montclair-sur-Loire, France")).toBeTruthy();
    // Rows 2 and 3: an empty label cell, named for assistive technology.
    expect(screen.getByRole("listitem", { name: "Production sites, 2 of 3" })).toBe(second);
    expect(screen.getByRole("listitem", { name: "Production sites, 3 of 3" })).toBe(third);
    expect(labelOf(second)).toBe("Production sites, 2 of 3"); // visually hidden only
    expect(second?.querySelector(".f-label > .vh")).not.toBeNull();
    expect(within(second as HTMLElement).getByText("Third-party source")).toBeTruthy();
    expect(within(third as HTMLElement).getByText("Group level: Aldermoor Group SE")).toBeTruthy();
    // Each row has its own review actions.
    expect(
      within(second as HTMLElement).getByRole("button", {
        name: "Approve Production sites, 2 of 3",
      }),
    ).toBeTruthy();
    // The header details: the values in entry order, separated by " · ".
    const details = panel.querySelector("dl.trio");
    expect(details?.textContent).toContain(
      "Montclair-sur-Loire, France1 · Penang, Malaysia2 · Hamburg-Harburg, Germany3",
    );
    // The profile meta counts the list field once; the kicker counts the proposed entries.
    // Seven fact fields, five with evidence: the three plants count as one field, never three.
    expect(within(panel).getByText("7 fields · 5 found")).toBeTruthy();
    expect(within(panel).getByText("6 facts proposed")).toBeTruthy();
    await expectNoSeriousIssues(panel);
  });

  it("shows a field with one entry exactly as before, without a count", async () => {
    mocks.listRunFacts.mockResolvedValue(ok({ items: cardFacts([plant(1, "Lyon, France")]) }));
    await openCard();

    const rows = ledger();
    expect(rows).toHaveLength(2);
    expect(labelOf(rows[0])).toBe("Production sites");
    expect(within(rows[0] as HTMLElement).getByText("Lyon, France")).toBeTruthy();
    expect(screen.queryByText(/entries/)).toBeNull();
    expect(screen.queryByText(/, 1 of 1/)).toBeNull();
  });

  it("shows a list field with no entry once, as No public evidence found", async () => {
    mocks.listRunFacts.mockResolvedValue(ok({ items: cardFacts([makeNotFound(PLANTS, SECTION)]) }));
    await openCard();

    const rows = ledger();
    expect(rows).toHaveLength(2);
    expect(within(rows[0] as HTMLElement).getByText("No public evidence found")).toBeTruthy();
    expect(screen.queryByText(/entries/)).toBeNull();
  });

  it("reviews entry 2 and updates that row only", async () => {
    const user = userEvent.setup();
    await openCard();
    const approved: Fact = {
      ...(threePlants()[1] as Fact),
      status: "approved",
      version: 2,
      reviewed_by: "u1",
      reviewed_by_email: member.email,
      reviewed_at: "2026-11-12T09:00:00Z",
    };
    mocks.reviewFact.mockResolvedValue(ok(approved));
    mocks.getRun.mockResolvedValue(ok(makeRun({ proposed_facts: 5 })));
    const second = screen.getByRole("listitem", { name: "Production sites, 2 of 3" });

    await user.click(
      within(second).getByRole("button", { name: "Approve Production sites, 2 of 3" }),
    );

    expect(mocks.reviewFact).toHaveBeenCalledWith("plant-2", { status: "approved", version: 1 });
    await waitFor(() => expect(within(second).getByText("Approved")).toBeTruthy());
    const [first, , third] = ledger();
    expect(within(first as HTMLElement).getByText("Proposed")).toBeTruthy();
    expect(within(third as HTMLElement).getByText("Proposed")).toBeTruthy();
    expect(within(first as HTMLElement).queryByText("Approved")).toBeNull();
    expect(within(third as HTMLElement).queryByText("Approved")).toBeNull();
  });

  it("names the count and the position in French with the definition's label", async () => {
    mocks.getRun.mockResolvedValue(ok(makeRun({ proposed_facts: 6, profile_language: "fr" })));
    renderApp(CARD_PATH);
    await screen.findByRole("article", { name: "Corvane Précision SAS" });

    const list = await screen.findByRole("list", { name: "Empreinte de production" });
    expect(within(list).getByText("3 entrées")).toBeTruthy();
    expect(screen.getByRole("listitem", { name: "Usines de production, 2 sur 3" })).toBeTruthy();
  });
});

// --- the demo card ---------------------------------------------------------------------------------

const DEMO_ID = "00000000-0000-4000-8000-000000000001";
const demoRun = (): DemoRun => ({
  id: DEMO_ID,
  supplier_name: "Forgeline 1",
  supplier_website: "https://forgeline.example",
  supplier_country: "FR",
  supplier_sector: "Precision forging",
  natural_person: false,
  status: "completed",
  identity_to_verify: false,
  uncovered_sections: [],
  partial_explanation: null,
  excluded_sources: [],
  proposed_facts: 3,
  finished_at: "2026-10-14T10:00:00Z",
  profile_definition_hash: null,
});

describe("the demo card", () => {
  it("shows three entries as three rows with one label and the count", async () => {
    mocks.getCurrentUser.mockResolvedValue(fail("unauthorized", 401));
    const profile: DemoProfile = {
      run: demoRun(),
      facts: cardFacts(threePlants()),
      assessment: makeAssessment(),
      sources: [],
      disclaimer: "Demo disclaimer.",
    };
    mocks.getDemoProfile.mockResolvedValue(ok(profile));
    mocks.getDemoProfiles.mockResolvedValue(
      ok({ items: [demoRun()], disclaimer: "Demo disclaimer." }),
    );
    mocks.getDemoProfileDefinition.mockImplementation(async (language: "en" | "fr") =>
      ok(definition(language)),
    );
    renderApp(`/demo/profiles/${DEMO_ID}`);
    await screen.findByRole("heading", { name: "Forgeline 1" });

    const rows = ledger();
    expect(rows).toHaveLength(4);
    expect(rows.map(labelOf)).toEqual([
      "Production sites3 entries",
      "Production sites, 2 of 3",
      "Production sites, 3 of 3",
      "Main products",
    ]);
    expect(within(rows[0] as HTMLElement).getByText("3 entries")).toBeTruthy();
    expect(screen.getByRole("listitem", { name: "Production sites, 3 of 3" })).toBe(rows[2]);
  });
});

// --- the comparison ----------------------------------------------------------------------------------

const ID = (n: number) => `00000000-0000-4000-8000-00000000000${n}`;
const column = (n: number, plants: Fact[]): ComparisonRun => ({
  run: makeRun({ id: ID(n), supplier_name: `Supplier ${n}`, proposed_facts: n }),
  facts: plants.map((fact) => ({ ...fact, id: `${fact.id}-${n}` })),
});

describe("the comparison", () => {
  it("starts a cell of 2 or more entries with the count, then every entry; one and none as before", async () => {
    mocks.getOrganisation.mockResolvedValue(
      ok({
        name: "Atelier Nord",
        status: "active",
        seat_limit: null,
        profile_quota: null,
        profiles_remaining: null,
        run_refusal_reason: null,
        access_ends_at: null,
        comparison_max_profiles: 6,
      }),
    );
    const approved = plant(2, "Penang, Malaysia", {
      status: "approved",
      reviewed_by_email: "member@example.org",
      reviewed_at: "2026-11-12T09:00:00Z",
    });
    const plants = [threePlants()[0] as Fact, approved, threePlants()[2] as Fact];
    mocks.getComparison.mockResolvedValue(
      ok({
        items: [
          column(1, plants),
          column(2, [plant(1, "Lüdenscheid, Germany")]),
          column(3, [makeNotFound(PLANTS, SECTION)]),
        ],
      }),
    );
    const { container } = renderApp(`/compare?runs=${ID(1)},${ID(2)},${ID(3)}`);

    const grid = await screen.findByRole("grid", { name: "Comparison of 3 profiles" });
    const row = within(grid).getByRole("rowheader", { name: "Production sites" })
      .parentElement as HTMLElement;
    const [first, second, third] = within(row).getAllByRole("gridcell");
    const cell = within(first as HTMLElement);
    expect(cell.getByText("3 entries")).toBeTruthy();
    for (const value of [
      "Montclair-sur-Loire, France",
      "Penang, Malaysia",
      "Hamburg-Harburg, Germany",
    ]) {
      expect(cell.getByText(value)).toBeTruthy();
    }
    expect(cell.getAllByRole("button", { name: /Nov|Oct/ })).toHaveLength(3); // a chip per entry
    expect(cell.getByText("Approved")).toBeTruthy();
    expect(cell.getAllByText("Proposed")).toHaveLength(2);
    expect(cell.getByText(/Approved by member@example.org on/)).toBeTruthy();
    expect(cell.getByText("Group level: Aldermoor Group SE")).toBeTruthy();
    expect(within(second as HTMLElement).queryByText(/entries/)).toBeNull();
    expect(within(second as HTMLElement).getByText("Lüdenscheid, Germany")).toBeTruthy();
    expect(within(third as HTMLElement).getByText("No public evidence found")).toBeTruthy();
    await expectNoSeriousIssues(container);
  });
});
