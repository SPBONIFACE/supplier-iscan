// The "Group" tag in front of a group-level value (#234, mock-up 230-card-production-sites, `.scope`):
// on the supplier card only, in the fact row and the header details row, for a fact whose `group_scope` is
// "group". A sister-entity fact (#209, `other_entity`) and an entity fact get none; the comparison shows
// none (mock-up 230-comparison-production-sites), only the existing "Group level: <name>" label.
import { screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ComparisonRun, Fact, ProfileDefinition } from "../lib/api";
import {
  CARD_PATH,
  makeAssessment,
  makeDefinition,
  makeFact,
  makeField,
  makeInputs,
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
}));

vi.mock("../lib/api", () => ({ api: mocks, setUnauthorizedHandler: vi.fn() }));

const SECTION = "production_footprint";
const PLANTS = "production_sites";
const GROUP = "Aldermoor Group SE";
const SISTER = "Aldermoor UK Ltd";

/** The fixtures' definition with a "Production footprint" section: a list field shown in the header
 * details, and a field that is not. */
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
    source_id: `88888888-8888-4888-8888-88888888888${n}`,
    source_url: `https://source-${n}.example/plants`,
    publisher: `source-${n}.example`,
    ...changes,
  });

/** An entity plant, a group plant and a sister-entity plant, and a group-level fact of another field. */
const facts = (): Fact[] => [
  makeFact("legal_form", "company_overview", { value: "SAS" }),
  plant(1, "Montclair-sur-Loire, France"),
  plant(2, "Hamburg-Harburg, Germany", { group_level: GROUP, group_scope: "group" }),
  plant(3, "Leeds, United Kingdom", { group_level: SISTER, group_scope: "other_entity" }),
  makeFact("main_products", SECTION, {
    value: "Closures",
    group_level: GROUP,
    group_scope: "group",
  }),
];

const ledger = (name = "Production footprint") =>
  within(screen.getByRole("list", { name })).getAllByRole("listitem");

/** The text of the tag of an element, or null when it has none. */
const tagOf = (element: Element | undefined): string | null =>
  element?.querySelector(".scope")?.textContent ?? null;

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
  mocks.getRun.mockResolvedValue(ok(makeRun({ proposed_facts: 5 })));
  mocks.listRunFacts.mockResolvedValue(ok({ items: facts() }));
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

describe("the card, fact row", () => {
  it("puts the Group tag in front of a group-level value, and none on an entity or sister-entity fact", async () => {
    const panel = await openCard();

    const [entity, group, sister, products] = ledger();
    const value = group?.querySelector(".f-value");
    // As the mock-up: <span class="scope">Group</span> first, then the value.
    expect(value?.firstElementChild?.outerHTML).toBe('<span class="scope">Group</span>');
    expect(value?.textContent).toBe("GroupHamburg-Harburg, Germany");
    // The source line keeps "Group level: <name>".
    expect(within(group as HTMLElement).getByText(`Group level: ${GROUP}`)).toBeTruthy();
    expect(tagOf(entity)).toBeNull();
    // Another entity of the group (#209): its "Group level" label, never the tag.
    expect(tagOf(sister)).toBeNull();
    expect(within(sister as HTMLElement).getByText(`Group level: ${SISTER}`)).toBeTruthy();
    // Every group-level fact, not only production sites.
    expect(tagOf(products)).toBe("Group");
    await expectNoSeriousIssues(panel);
  });

  it("says Groupe in French", async () => {
    mocks.getRun.mockResolvedValue(ok(makeRun({ proposed_facts: 5, profile_language: "fr" })));
    renderApp(CARD_PATH);
    await screen.findByRole("article", { name: "Corvane Précision SAS" });
    await screen.findByRole("list", { name: "Empreinte de production" });

    const [, group, sister] = ledger("Empreinte de production");
    expect(tagOf(group)).toBe("Groupe");
    expect(tagOf(sister)).toBeNull();
  });

  it("shows no tag when the fact carries no group scope", async () => {
    mocks.listRunFacts.mockResolvedValue(
      ok({ items: [plant(1, "Lyon, France"), makeFact("main_products", SECTION)] }),
    );
    const panel = await openCard();

    expect(panel.querySelector(".scope")).toBeNull();
  });
});

describe("the card, header details row", () => {
  it("puts the Group tag in front of the group-level plant only", async () => {
    const panel = await openCard();

    const details = panel.querySelector("dl.trio");
    expect(details?.querySelectorAll(".scope")).toHaveLength(1);
    expect(details?.textContent).toContain(
      "Montclair-sur-Loire, France1 · GroupHamburg-Harburg, Germany2 · Leeds, United Kingdom3",
    );
  });

  it("says Groupe in French", async () => {
    mocks.getRun.mockResolvedValue(ok(makeRun({ proposed_facts: 5, profile_language: "fr" })));
    renderApp(CARD_PATH);
    const panel = await screen.findByRole("article", { name: "Corvane Précision SAS" });
    await screen.findByRole("list", { name: "Empreinte de production" });

    const tags = Array.from(panel.querySelectorAll("dl.trio .scope"));
    expect(tags.map((tag) => tag.textContent)).toEqual(["Groupe"]);
  });
});

describe("the comparison", () => {
  it("shows no tag, only the Group level label, for group, sister-entity and entity facts", async () => {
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
    const ID = (n: number) => `00000000-0000-4000-8000-00000000000${n}`;
    const column = (n: number, items: Fact[]): ComparisonRun => ({
      run: makeRun({ id: ID(n), supplier_name: `Supplier ${n}`, proposed_facts: n }),
      facts: items.map((fact) => ({ ...fact, id: `${fact.id}-${n}` })),
    });
    mocks.getComparison.mockResolvedValue(
      ok({ items: [column(1, facts()), column(2, [plant(1, "Lyon, France")])] }),
    );
    const { container } = renderApp(`/compare?runs=${ID(1)},${ID(2)}`);

    const grid = await screen.findByRole("grid", { name: "Comparison of 2 profiles" });
    expect(within(grid).getByText("Hamburg-Harburg, Germany")).toBeTruthy();
    expect(within(grid).getAllByText(`Group level: ${GROUP}`).length).toBeGreaterThan(0);
    expect(within(grid).getByText(`Group level: ${SISTER}`)).toBeTruthy();
    expect(container.querySelector(".scope")).toBeNull();
    expect(within(grid).queryByText("Group")).toBeNull();
  });
});
