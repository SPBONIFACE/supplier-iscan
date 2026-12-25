"""The official French company register, one company by its SIREN.

Public service `recherche-entreprises.api.gouv.fr` (INSEE Sirene and the annual accounts of the
INPI), reusable under the Licence Ouverte 2.0 with its source named. No key. It allows 7 requests
per second and answers 429 with `Retry-After` beyond that; the polite client waits.

Personal data: the names of the directors are never requested (`minimal=true` leaves them out and
`include` names the only other parts). A company that is one person (a sole trader), or whose
register entry is not public, gives nothing.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.registries.gleif import clean_text
from app.registries.http import PoliteHttpClient, RegistryUnavailable

API_URL = "https://recherche-entreprises.api.gouv.fr/search"
INCLUDED = "siege,complements,finances"

# INSEE, catégories juridiques: the usual forms of a company. Another code shows no legal form.
LEGAL_FORMS = {
    "5202": "Société en nom collectif",
    "5306": "Société en commandite simple",
    "5308": "Société en commandite par actions",
    "5458": "SARL coopérative de production (SCOP)",
    "5499": "SARL, société à responsabilité limitée",
    "5599": "SA à conseil d'administration",
    "5699": "SA à directoire",
    "5710": "SAS, société par actions simplifiée",
    "5800": "Société européenne",
    "6220": "Groupement d'intérêt économique (GIE)",
}
# INSEE, tranches d'effectif salarié. "NN" and "00" say nothing about a size: left out.
STAFF_BANDS = {
    "01": "1 ou 2 salariés",
    "02": "3 à 5 salariés",
    "03": "6 à 9 salariés",
    "11": "10 à 19 salariés",
    "12": "20 à 49 salariés",
    "21": "50 à 99 salariés",
    "22": "100 à 199 salariés",
    "31": "200 à 249 salariés",
    "32": "250 à 499 salariés",
    "41": "500 à 999 salariés",
    "42": "1 000 à 1 999 salariés",
    "51": "2 000 à 4 999 salariés",
    "52": "5 000 à 9 999 salariés",
    "53": "10 000 salariés et plus",
}


def siren_of(registered_as: str | None) -> str | None:
    """The SIREN in a registration number: nine digits with a valid check digit, or None."""
    digits = re.sub(r"[\s.]", "", registered_as or "")
    if not re.fullmatch(r"[0-9]{9}", digits) or digits == "000000000":
        return None
    doubled = [int(d) * (1 + at % 2) for at, d in enumerate(digits)]
    return digits if sum(n - 9 if n > 9 else n for n in doubled) % 10 == 0 else None


@dataclass(frozen=True)
class FrenchCompany:
    siren: str
    name: str
    active: bool
    closed_on: str | None
    legal_form: str | None
    created_on: str | None
    address: str | None
    staff: str | None
    staff_year: str | None
    open_sites: int | None
    accounts_year: str | None
    turnover: int | None
    net_result: int | None


def _amount(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return round(value)


def _public(value: object) -> str | None:
    """The text, or None when the register hides it (`[NON-DIFFUSIBLE]`, `[PROTÉGÉ]`)."""
    text = clean_text(value)
    return None if text is None or text.startswith("[") else text


def parse_company(record: Any, siren: str) -> FrenchCompany | None:
    """The company of this SIREN, or None when the record is another's, is not public, or is a
    person's."""
    if not isinstance(record, Mapping) or record.get("siren") != siren:
        return None
    extra = record.get("complements")
    if (
        record.get("statut_diffusion") != "O"
        # A category starting with 1 is a person in business ("entrepreneur individuel").
        or str(record.get("nature_juridique") or "1").startswith("1")
        or (isinstance(extra, Mapping) and extra.get("est_entrepreneur_individuel"))
    ):
        return None
    name = _public(record.get("nom_raison_sociale")) or _public(record.get("nom_complet"))
    if name is None:
        return None
    seat = record.get("siege")
    accounts = record.get("finances")
    year = max((str(y) for y in accounts), default=None) if isinstance(accounts, Mapping) else None
    figures = accounts.get(year) if isinstance(accounts, Mapping) else None
    figures = figures if isinstance(figures, Mapping) else {}
    sites = record.get("nombre_etablissements_ouverts")
    return FrenchCompany(
        siren=siren,
        name=name,
        active=record.get("etat_administratif") == "A",
        closed_on=clean_text(record.get("date_fermeture")),
        legal_form=LEGAL_FORMS.get(str(record.get("nature_juridique"))),
        created_on=clean_text(record.get("date_creation")),
        address=_public(seat.get("adresse")) if isinstance(seat, Mapping) else None,
        staff=STAFF_BANDS.get(str(record.get("tranche_effectif_salarie"))),
        staff_year=clean_text(record.get("annee_tranche_effectif_salarie")),
        open_sites=sites if isinstance(sites, int) else None,
        accounts_year=year,
        turnover=_amount(figures.get("ca")),
        net_result=_amount(figures.get("resultat_net")),
    )


async def fetch_company(http: PoliteHttpClient, siren: str) -> FrenchCompany | None:
    """Raises ``RegistryUnavailable`` when the register cannot be read."""
    answer = await http.get_json(
        API_URL, {"q": siren, "minimal": "true", "include": INCLUDED, "per_page": "1"}
    )
    results = answer.get("results") if isinstance(answer, Mapping) else None
    if not isinstance(results, list):
        raise RegistryUnavailable("french_register", "unexpected answer")
    return next((c for c in (parse_company(r, siren) for r in results) if c is not None), None)
