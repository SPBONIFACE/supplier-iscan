"""No completeness claim from one fact (#191, spec F8): a statement claiming a single or sole
production site or plant is rejected and counted, unless a cited fact's quote states it. Pure
functions, no database, no provider."""

from typing import Any

import pytest

from app.assessment.rules import (
    ASSESSMENT_KINDS,
    RECOMMENDATION_KINDS,
    FactView,
    Tally,
    claims_single_site,
    validate,
)
from app.llm_schemas import AssessmentStatement

PLANT = "00000000-0000-4000-8000-000000000011"
ISO = "00000000-0000-4000-8000-000000000012"
SOLE = "00000000-0000-4000-8000-000000000013"
UNIQUE_FR = "00000000-0000-4000-8000-000000000014"

FACTS = {
    PLANT: FactView(PLANT, "production_sites", "proposed", "Sarrebourg", "our plant in Sarrebourg"),
    ISO: FactView(ISO, "quality_management", "proposed", "ISO 9001", "certified ISO 9001"),
    SOLE: FactView(
        SOLE, "production_sites", "proposed", "Leeds", "Leeds is our only production site"
    ),
    UNIQUE_FR: FactView(
        UNIQUE_FR, "production_sites", "approved", "Sarrebourg", "notre site unique de Sarrebourg"
    ),
}

CLAIMS_EN = [
    "Supply continuity rests on a single site.",
    "The supplier has only one plant.",
    "Its sole production facility is in Sarrebourg.",
    "A single-site supplier exposes the buyer to a local disruption.",
    "Supply rests on a single production site.",
    "The plant in Sarrebourg is the only production site of the supplier.",
]
CLAIMS_FR = [
    "Site de production unique : la production est localisée sur un seul site.",
    "Le fournisseur dispose d'un site unique.",
    "La production est localisée sur un seul site.",
    "Sa seule usine est à Sarrebourg.",
    "Un fournisseur monosite présente un risque de rupture.",
    "Un fournisseur mono-site présente un risque.",
]
# Claims that merely mention a source are still claims (QA, #191 fix round).
CLAIMS_WITH_A_SOURCE = [
    "The supplier has a single production site, as cited in the annual report.",
    "The supplier operates a single production site (cited in fact production_sites).",
    "Le fournisseur dispose d'un site unique, mentionné dans son rapport annuel.",
    "Single-site supplier, evidenced by its website.",
    "The supplier has only one plant that is cited in the sources.",
    # A definite form takes the single site for granted, whatever follows (QA, second round).
    "The only production site, Leeds, is cited in the annual report.",
    "The sole plant, Leeds, is documented in the annual report.",
    "The single production site is mentioned in the annual report.",
    "Le seul site de production, Sarrebourg, est mentionné dans le rapport annuel.",
    "Le site unique, Sarrebourg, est cité dans le rapport annuel.",
    "L'unique usine est citée dans le rapport annuel.",
    "Its sole production site, Leeds, is cited in the annual report.",
    "La seule usine est citée dans le rapport annuel.",
]
# The evidence-gap wording QA checked in the second round: counting what the sources show.
EVIDENCE_GAPS = [
    "Only one production site, Leeds, is evidenced; the second-site criterion cannot be assessed.",
    "Only one production site appears in the public evidence found.",
    "Only one plant is cited in the sources found.",
    "Only one site is documented; other sites may exist.",
    "Whether other sites exist is unknown: only one production site is evidenced.",
    "Only one production site, Leeds, has been cited in the public sources.",
    "Un seul site est cité dans les sources.",
    "Seul un site est cité dans les sources.",
    "Un seul site de production, Sarrebourg, est mentionné ; les autres sont inconnus.",
    "Une seule usine est mentionnée dans les sources.",
    "Une seule usine apparaît dans les sources.",
    "Un seul site figure dans les sources publiques.",
    "A single production site is evidenced in the public sources.",
]
NEUTRAL = [
    *EVIDENCE_GAPS,
    "The supplier operates a production plant in Sarrebourg, France.",
    "Only one production site, Leeds, is evidenced; the second-site criterion cannot be assessed.",
    "Only one production site appears in the public evidence found.",
    "Only one plant is cited in the sources found.",
    "Un seul site est cité dans les sources.",
    "Un seul site de production, Sarrebourg, est mentionné ; les autres sont inconnus.",
    "Un site de production à Sarrebourg est cité dans les sources.",
    "Seul le site de Sarrebourg est cité dans les sources publiques.",
    "Le fournisseur exploite une usine à Sarrebourg.",
    "The quality management system is certified to ISO 9001.",
]


def statement(text: str, kind: str = "weakness", cited: list[str] | None = None) -> Any:
    values: dict[str, Any] = {"kind": kind, "text": text, "cited_fact_ids": cited or [PLANT]}
    if kind == "risk_indicator":
        values["level"] = "medium"
    if kind == "next_action":
        values["timing"] = "within three months"
    return AssessmentStatement.model_validate(values)


def run(items: list[AssessmentStatement], kinds: tuple[str, ...] = ASSESSMENT_KINDS) -> Any:
    tally = Tally()
    kept = validate(items, kinds, FACTS, None, "en", tally)
    return kept, tally


@pytest.mark.parametrize("text", CLAIMS_EN + CLAIMS_FR + CLAIMS_WITH_A_SOURCE)
def test_the_wording_is_recognised_in_english_and_french(text: str) -> None:
    assert claims_single_site(text)


@pytest.mark.parametrize("text", NEUTRAL)
def test_neutral_wording_and_wording_about_the_evidence_are_not_claims(text: str) -> None:
    assert not claims_single_site(text)


@pytest.mark.parametrize("text", CLAIMS_EN + CLAIMS_FR + CLAIMS_WITH_A_SOURCE)
def test_a_claim_from_one_plant_fact_is_rejected_and_counted(text: str) -> None:
    kept, tally = run([statement(text, "risk_indicator")])
    assert kept == [] and tally.rejected == 1


def test_a_recommendation_with_the_claim_is_rejected_too() -> None:
    item = statement(
        "Ask for a business continuity plan, given its single production site.",
        "next_action",
        [PLANT, ISO],
    )
    kept, tally = run([item], RECOMMENDATION_KINDS)
    assert kept == [] and tally.rejected == 1


def test_the_claim_is_kept_when_a_cited_quote_states_it() -> None:
    kept, tally = run(
        [
            statement("Supply rests on a single production site.", cited=[SOLE, ISO]),
            statement("La production est localisée sur un seul site.", cited=[UNIQUE_FR]),
        ]
    )
    assert len(kept) == 2 and tally.rejected == 0


def test_a_quote_that_states_it_must_be_cited_by_the_statement() -> None:
    # The fact exists in the run, but the statement cites only the plain plant fact.
    kept, tally = run([statement("Supply rests on a single production site.", cited=[PLANT])])
    assert kept == [] and tally.rejected == 1


def test_the_neutral_statement_is_kept_next_to_the_rejected_ones() -> None:
    kept, tally = run(
        [
            statement("The supplier operates a production plant in Sarrebourg.", "strength"),
            statement("Supply continuity rests on a single production site.", "risk_indicator"),
            statement("Site de production unique : la production est localisée sur un seul site."),
        ]
    )
    assert [item.text for item in kept] == [
        "The supplier operates a production plant in Sarrebourg."
    ]
    assert tally.rejected == 2
