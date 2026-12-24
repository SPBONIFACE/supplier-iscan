"""The public crawler contact page (#238; spec F2 and § Data protection and source safeguards).

    GET /public/crawler-contact?lang=en|fr     public: what the contact page shows

Site owners and people named in sources find there who crawls them and how to object. The page
shows the User-Agent the crawler sends (it links to the page, `CRAWLER_CONTACT_URL`), the published
contact address (`CRAWLER_CONTACT_EMAIL`) and two texts: the crawler statement and the
rights-complaint and takedown procedure. Those texts are regulatory text supplied by the owner from
reviewed sources, never written here: they are read at startup from a content file
(`CRAWLER_CONTACT_TEXT_FILE`, the shipped marked placeholder when unset) validated against its
published schema, and returned unchanged. An invalid or missing file stops startup, naming it; so
does a missing contact address or contact URL (checked when the application starts).
"""

from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict

from app.auth.access import PUBLIC
from app.config import ConfigurationError, Settings, require_crawler_contact
from app.content import CONTENT_DIR, load_content_file
from app.crawl.permissions import crawler_user_agent
from app.errors import SERVICE_UNAVAILABLE
from app.settings_dependency import CurrentSettings

EXAMPLE_FILE = CONTENT_DIR / "crawler-contact-text.example.json"
SCHEMA = "crawler-contact-text.schema.json"
LANGUAGES = ("en", "fr")
# The product's name as the page shows it (the User-Agent carries its token form).
SERVICE_NAME = "Supplier iScan"

Language = Literal["en", "fr"]


class CrawlerContactTexts(BaseModel):
    """The owner's two texts in one language."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    crawler_statement: str
    takedown_procedure: str


def load_crawler_contact_texts(settings: Settings) -> dict[str, CrawlerContactTexts]:
    """The texts per language. Raises ConfigurationError for an invalid or missing file."""
    path = Path(settings.crawler_contact_text_file) if settings.crawler_contact_text_file else None
    document = load_content_file(path or EXAMPLE_FILE, SCHEMA, "Crawler contact text file")
    return {
        language: CrawlerContactTexts.model_validate(document[language]) for language in LANGUAGES
    }


class CrawlerContactOut(BaseModel):
    """Mirrors components/schemas/CrawlerContact."""

    model_config = ConfigDict(extra="forbid")

    language: Language
    service_name: str
    user_agent: str
    contact_url: str
    contact_email: str
    crawler_statement: str
    takedown_procedure: str


router = APIRouter(prefix="/public", tags=["public"], dependencies=[PUBLIC])


@router.get("/crawler-contact", response_model=CrawlerContactOut)
def get_crawler_contact(
    lang: Language, request: Request, settings: CurrentSettings
) -> CrawlerContactOut:
    try:
        url, email = require_crawler_contact(settings)
    except ConfigurationError:
        # Only an application whose startup did not run can get here: startup stops without them.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, detail=SERVICE_UNAVAILABLE
        ) from None
    texts: dict[str, CrawlerContactTexts] = request.app.state.crawler_contact_texts
    return CrawlerContactOut(
        language=lang,
        service_name=SERVICE_NAME,
        user_agent=crawler_user_agent(url),
        contact_url=url,
        contact_email=email,
        crawler_statement=texts[lang].crawler_statement,
        takedown_procedure=texts[lang].takedown_procedure,
    )
