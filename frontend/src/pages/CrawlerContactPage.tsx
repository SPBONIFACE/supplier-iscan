// The public crawler contact page (#238; mock-ups 07-crawler-contact and .fr, without the form,
// which comes after beta). Reachable without a session, signed in and from the demo. Its route is
// the path of CRAWLER_CONTACT_URL, the address the crawler's User-Agent carries. The crawler
// statement and the takedown procedure are the owner's text from the API's content file, shown
// unchanged; the honoured signals are the facts listed in the approved mock-up.
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { LEGAL_DOCUMENT_PATHS } from "../auth/paths";
import { Button, LoadingIndicator, MessageBanner } from "../components/ui";
import { api, type CrawlerContact, type Language } from "../lib/api";
import { useTitle } from "../lib/useTitle";

type Load =
  | { state: "loading" }
  | { state: "ready"; contact: CrawlerContact }
  | { state: "unavailable" };

/** Owner text: paragraphs are separated by a blank line; single line breaks are kept. */
function OwnerText({ text, language }: { text: string; language: Language }) {
  const paragraphs = text
    .split(/\n\s*\n/)
    .map((paragraph) => paragraph.trim())
    .filter(Boolean);
  return (
    <div className="owner-text prose" lang={language}>
      {paragraphs.map((paragraph, index) => (
        // The text is fixed for the page's lifetime: the position is a stable key.
        <p key={`${index}-${paragraph.length}`}>{paragraph}</p>
      ))}
    </div>
  );
}

const SIGNALS = ["robots", "tdm", "suppression"] as const;

export function CrawlerContactPage() {
  const { t, i18n } = useTranslation();
  const language: Language = i18n.language === "fr" ? "fr" : "en";
  const [load, setLoad] = useState<Load>({ state: "loading" });
  const [attempt, setAttempt] = useState(0);
  useTitle(t("crawler.eyebrow"));

  useEffect(() => {
    let current = true;
    setLoad({ state: "loading" });
    void api.getCrawlerContact(language).then((result) => {
      if (!current) return;
      setLoad(result.ok ? { state: "ready", contact: result.data } : { state: "unavailable" });
    });
    return () => {
      current = false;
    };
  }, [language, attempt]);

  if (load.state !== "ready") {
    return (
      <div className="crawler">
        <div className="pagehead">
          <div className="titles">
            <h1>{t("crawler.eyebrow")}</h1>
          </div>
        </div>
        {load.state === "loading" ? (
          <LoadingIndicator />
        ) : (
          <MessageBanner kind="error">
            <p>{t("crawler.loadError")}</p>
            <p>
              <Button variant="secondary" onClick={() => setAttempt((n) => n + 1)}>
                {t("common.retry")}
              </Button>
            </p>
          </MessageBanner>
        )}
      </div>
    );
  }

  const { contact } = load;
  return (
    <div className="crawler">
      <div className="pagehead">
        <div className="titles">
          <span className="micro eyebrow">{t("crawler.eyebrow")}</span>
          <h1>{t("crawler.title", { service: contact.service_name })}</h1>
          <p className="prose sec-text">{t("crawler.intro", { service: contact.service_name })}</p>
        </div>
      </div>
      <div className="sidecol">
        <div className="crawler-main">
          <section className="crawler-sect" aria-labelledby="crawler-identifies">
            <h2 id="crawler-identifies">{t("crawler.identifiesHeading")}</h2>
            <p className="help">{t("crawler.userAgent")}</p>
            <code className="ua">{contact.user_agent}</code>
            <p className="help">{t("crawler.linkNote")}</p>
          </section>
          <section className="crawler-sect" aria-labelledby="crawler-honours">
            <h2 id="crawler-honours">{t("crawler.honoursHeading")}</h2>
            <ul className="honour">
              {SIGNALS.map((signal) => (
                <li key={signal}>
                  <strong>{t(`crawler.${signal}Name`)}</strong>
                  <span>{t(`crawler.${signal}`)}</span>
                </li>
              ))}
            </ul>
            <OwnerText text={contact.crawler_statement} language={contact.language} />
          </section>
          <section className="crawler-sect" aria-labelledby="crawler-takedown">
            <h2 id="crawler-takedown">{t("crawler.takedownHeading")}</h2>
            <OwnerText text={contact.takedown_procedure} language={contact.language} />
          </section>
        </div>
        <aside aria-label={t("crawler.contactRegion")}>
          <span className="micro">{t("crawler.contactLabel")}</span>
          <p>
            <a href={`mailto:${contact.contact_email}`}>{contact.contact_email}</a>
          </p>
          <p className="sec-text">
            {t("crawler.operatorBefore")}
            <Link to={LEGAL_DOCUMENT_PATHS.legal_notices}>{t("crawler.operatorLink")}</Link>
            {t("crawler.operatorAfter")}
          </p>
        </aside>
      </div>
    </div>
  );
}
