"""The French register source of a run (answers mocked, no network)."""

import copy
import json
import uuid
from collections.abc import Iterator, Mapping
from typing import Any
from urllib.parse import urlsplit

import pytest
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from app.collection import gleif_source
from app.collection.french_source import company_page, store_french_source
from app.collection.settings import CollectionSettings
from app.collection.source_store import SourceRecord
from app.collection.stage import make_collection_stage
from app.crawl import build_client
from app.db import Database
from app.extraction.grounding import value_supported
from app.extraction.source_type import classify_source, is_official_register
from app.models import ProfileRun, RunFailure, Source, SupplierIdentity
from app.registries.french_register import siren_of
from app.registries.http import FetchedResponse, FetchError
from app.runs.stages import StageContext
from tests.collection.support import CONTACT, HOST, RESOLVER, html
from tests.factories import create_organisation
from tests.http_client.support import MockSite
from tests.registries.gleif_support import SUB_LEI, FakeGleif, group_answers, lei_record, one
from tests.runs_support import create_run

SIREN = "552081317"  # what `lei_record` gives, written "552 081 317"
RECORD: dict[str, Any] = {
    "siren": SIREN,
    "nom_complet": "ACME FRANCE",
    "nom_raison_sociale": "ACME FRANCE",
    "nombre_etablissements_ouverts": 3,
    "siege": {"adresse": "1 RUE DE LA PAIX 75002 PARIS"},
    "date_creation": "1976-01-01",
    "date_fermeture": None,
    "etat_administratif": "A",
    "nature_juridique": "5710",
    "tranche_effectif_salarie": "31",
    "annee_tranche_effectif_salarie": "2024",
    "statut_diffusion": "O",
    "finances": {
        "2019": {"ca": 1, "resultat_net": 1},
        "2020": {"ca": 77549510, "resultat_net": -711075},
    },
    "complements": {"est_entrepreneur_individuel": False},
    # Never requested; if the service sent it anyway, it must not reach the source.
    "dirigeants": [{"nom": "DURAND", "prenoms": "CAMILLE"}],
}


class FakeRegisters:
    """GLEIF as in its own tests, and the French register's answer (or status, or error)."""

    def __init__(self, french: Any, gleif: Mapping[str, Any] | None = None) -> None:
        self.gleif = FakeGleif(group_answers() if gleif is None else gleif)
        self.french = french
        self.requests: list[tuple[Mapping[str, str], Mapping[str, str]]] = []

    async def __call__(
        self, url: str, params: Mapping[str, str], headers: Mapping[str, str]
    ) -> FetchedResponse:
        if urlsplit(url).hostname != "recherche-entreprises.api.gouv.fr":
            return await self.gleif(url, params, headers)
        self.requests.append((params, headers))
        if isinstance(self.french, Exception):
            raise self.french
        if isinstance(self.french, int):
            return FetchedResponse(self.french, b"{}", {"retry-after": "3600"})
        return FetchedResponse(200, json.dumps({"results": self.french}).encode())


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(gleif_source, "_cache", None)
    yield


def record(**changes: Any) -> dict[str, Any]:
    return {**copy.deepcopy(RECORD), **changes}


def stored_by(fake: FakeRegisters, natural_person: bool = False) -> tuple[list[SourceRecord], Any]:
    stored: list[SourceRecord] = []
    failure = store_french_source(SUB_LEI, natural_person, stored.append, fake)
    return stored, failure


def test_the_source_text_has_the_labelled_lines_and_the_credit() -> None:
    fake = FakeRegisters([record()])

    stored, failure = stored_by(fake)

    assert failure is None
    (source,) = stored
    assert source.url == f"https://annuaire-entreprises.data.gouv.fr/entreprise/{SIREN}"
    assert source.content_type == "text/plain"
    assert source.text.splitlines() == [
        "Raison sociale : ACME FRANCE",
        f"SIREN : {SIREN}",
        "État administratif : entreprise en activité",
        "Forme juridique : SAS, société par actions simplifiée",
        "Date de création de ACME FRANCE (France) : 1976-01-01",
        "Adresse du siège social : 1 RUE DE LA PAIX 75002 PARIS",
        "Effectif salarié de ACME FRANCE en 2024 : 200 à 249 salariés",
        "Établissements ouverts de ACME FRANCE en France : 3",
        "Chiffre d'affaires de ACME FRANCE en 2020 : 77 549 510 EUR",
        "Résultat net de ACME FRANCE en 2020 : -711 075 EUR",
        "Source : Annuaire des Entreprises (INSEE, INPI), Licence Ouverte 2.0",
    ]


def test_the_directors_are_neither_requested_nor_stored() -> None:
    fake = FakeRegisters([record()])

    stored, _failure = stored_by(fake)

    ((params, headers),) = fake.requests
    assert params["q"] == SIREN and params["minimal"] == "true"
    assert "dirigeants" not in params["include"]
    assert "SupplierIScan" in headers["User-Agent"]
    assert "DURAND" not in stored[0].text and "CAMILLE" not in stored[0].text


def test_missing_or_hidden_parts_leave_their_lines_out() -> None:
    stored, _failure = stored_by(
        FakeRegisters(
            [
                record(
                    siege={"adresse": "[NON-DIFFUSIBLE]"},
                    nature_juridique="9999",
                    tranche_effectif_salarie="NN",
                    finances=None,
                    complements=None,
                    nombre_etablissements_ouverts=None,
                    etat_administratif="C",
                    date_fermeture="2025-06-30",
                )
            ]
        )
    )

    assert stored[0].text.splitlines() == [
        "Raison sociale : ACME FRANCE",
        f"SIREN : {SIREN}",
        "État administratif : entreprise cessée depuis le 2025-06-30",
        "Date de création de ACME FRANCE (France) : 1976-01-01",
        "Source : Annuaire des Entreprises (INSEE, INPI), Licence Ouverte 2.0",
    ]


@pytest.mark.parametrize(
    "answer",
    [
        [],
        [record(siren="305524746")],  # another company: a search result is never trusted
        [record(statut_diffusion="P")],
        [record(nature_juridique="1000")],
        [record(complements={"est_entrepreneur_individuel": True})],
        [record(nom_raison_sociale="[NON-DIFFUSIBLE]", nom_complet="[NON-DIFFUSIBLE]")],
    ],
)
def test_another_a_private_or_a_persons_entry_gives_no_source(answer: list[Any]) -> None:
    assert stored_by(FakeRegisters(answer)) == ([], None)


def test_nothing_is_asked_about_a_natural_person_or_without_an_lei() -> None:
    fake = FakeRegisters([record()])

    assert stored_by(fake, natural_person=True) == ([], None)
    assert store_french_source(None, False, lambda _r: None, fake) is None
    assert fake.requests == [] and fake.gleif.paths == []


@pytest.mark.parametrize(
    "entity",
    [
        lei_record(SUB_LEI, "Acme Italia", country="IT", registered_as="552081317"),
        lei_record(SUB_LEI, "Acme France", registered_as="HRB 1234"),
        lei_record(SUB_LEI, "Acme France", registered_as=None),
        503,
    ],
)
def test_no_french_company_number_means_no_request(entity: Any) -> None:
    answer = entity if isinstance(entity, int) else one(entity)
    fake = FakeRegisters([record()], {SUB_LEI: answer})

    assert stored_by(fake) == ([], None)
    assert fake.requests == []


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (FetchError("timeout"), "timeout"),
        (FetchError("unreachable"), "unreachable"),
        (503, "http_error"),
        (429, "http_error"),
        ({"not": "a list"}, "unreachable"),
    ],
)
def test_the_register_failing_stores_nothing_and_is_logged(answer: Any, kind: str) -> None:
    stored, failure = stored_by(FakeRegisters(answer))

    assert stored == []
    assert failure.kind == kind and failure.url == company_page(SIREN)


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        ("305524746", "305524746"),
        ("305 524 746", "305524746"),
        ("305524747", None),
        ("000000000", None),
        ("HRB 1234", None),
        ("30552474600073", None),
        (None, None),
    ],
)
def test_a_siren_has_nine_digits_and_a_valid_check_digit(
    number: str | None, expected: str | None
) -> None:
    assert siren_of(number) == expected


def test_the_source_is_an_official_register_and_its_values_can_be_quoted() -> None:
    assert is_official_register(company_page(SIREN))
    assert classify_source(company_page(SIREN), f"https://{HOST}") == "third_party"
    stored, _failure = stored_by(FakeRegisters([record()]))
    lines = stored[0].text.splitlines()
    assert value_supported("EUR 77,549,510, 2020 (ACME FRANCE)", lines[8])
    assert value_supported("200 to 249, 2024 (ACME FRANCE)", lines[6])
    assert value_supported("Simplified joint-stock company (SAS)", lines[3])


# --- the stage -------------------------------------------------------------------------------


@pytest.mark.parametrize("register_down", [False, True])
def test_the_registers_come_first_and_the_run_goes_on_without_one(
    engine: Engine, register_down: bool
) -> None:
    fake = FakeRegisters(503 if register_down else [record()])
    organisation_id = create_organisation(engine)
    run_id: uuid.UUID = create_run(engine, organisation_id, legal_name="Acme France SAS")
    with Session(engine) as db:
        run = db.get(ProfileRun, run_id)
        assert run is not None
        db.execute(
            update(SupplierIdentity)
            .where(SupplierIdentity.id == run.identity_id)
            .values(website=f"https://{HOST}", registry_ids={"lei": SUB_LEI})
        )
        db.commit()
    site = MockSite({(HOST, "/"): html("<p>Acme France SAS</p>")})
    stage = make_collection_stage(
        CONTACT,
        CollectionSettings(min_delay_seconds=0, backoff_seconds=0),
        client_factory=lambda **kw: build_client(
            CONTACT, resolver=RESOLVER, inner_transport=site.transport, **kw
        ),
        register_fetch=fake,
    )

    context = StageContext(
        run_id, organisation_id, "collection", Database(None, engine), None, lambda: None
    )
    assert stage(context) is None

    with Session(engine) as db:
        urls = list(
            db.scalars(
                select(Source.url).where(Source.run_id == run_id).order_by(Source.fetched_at)
            )
        )
        failed = list(db.scalars(select(RunFailure.url).where(RunFailure.run_id == run_id)))
    page = company_page(SIREN)
    assert urls == [
        gleif_source.record_page(SUB_LEI),
        *([] if register_down else [page]),
        f"https://{HOST}/",
    ]
    assert (page in failed) is register_down
