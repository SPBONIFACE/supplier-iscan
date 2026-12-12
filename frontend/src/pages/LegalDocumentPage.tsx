// A published legal document, linked from the footer of every page (#238): the privacy notice or
// the legal notices (GET /documents/{kind}/current, #41). Public: no session. The document is the
// owner's file, offered for download unchanged, in the UI language. When it is not published in
// that language, the other language is offered; when it is not published at all, a plain
// "not yet published" page is shown, never an error page.
import { type ReactNode, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import type { LegalDocumentKind } from "../auth/paths";
import { DocumentDownload } from "../components/DocumentDownload";
import { Button, LoadingIndicator, MessageBanner } from "../components/ui";
import { api, type DocumentVersion, type Language } from "../lib/api";
import { formatDate } from "../lib/format";
import { useTitle } from "../lib/useTitle";

const NAMES: Record<Language, string> = { en: "English", fr: "Français" };
const other = (language: Language): Language => (language === "en" ? "fr" : "en");

type Load =
  | { state: "loading" }
  | { state: "ready"; document: DocumentVersion }
  /** Not in the UI language, but published in the other one. */
  | { state: "elsewhere"; offered: Language }
  | { state: "unpublished" }
  | { state: "unavailable" };

export function LegalDocumentPage({ kind }: { kind: LegalDocumentKind }) {
  const { t, i18n } = useTranslation();
  const uiLanguage: Language = i18n.language === "fr" ? "fr" : "en";
  // The other language, once asked for; changing the UI language goes back to the UI language.
  const [chosen, setChosen] = useState<{ ui: Language; document: Language } | null>(null);
  const language = chosen?.ui === uiLanguage ? chosen.document : uiLanguage;
  const [load, setLoad] = useState<Load>({ state: "loading" });
  const [attempt, setAttempt] = useState(0);
  const title = t(`documents.kind.${kind}`);
  useTitle(title);

  useEffect(() => {
    let current = true;
    setLoad({ state: "loading" });
    const fetchDocument = async (): Promise<Load> => {
      const wanted = await api.getCurrentDocument(kind, language);
      if (wanted.ok) return { state: "ready", document: wanted.data };
      if (wanted.kind !== "not_found") return { state: "unavailable" };
      if (language !== uiLanguage) return { state: "unpublished" };
      const fallback = await api.getCurrentDocument(kind, other(language));
      if (fallback.ok) return { state: "elsewhere", offered: other(language) };
      return fallback.kind === "not_found" ? { state: "unpublished" } : { state: "unavailable" };
    };
    void fetchDocument().then((next) => {
      if (current) setLoad(next);
    });
    return () => {
      current = false;
    };
  }, [kind, language, uiLanguage, attempt]);

  let body: ReactNode;
  if (load.state === "loading") {
    body = <LoadingIndicator />;
  } else if (load.state === "unavailable") {
    body = (
      <MessageBanner kind="error">
        <p>{t("legalDocument.loadError")}</p>
        <p>
          <Button variant="secondary" onClick={() => setAttempt((n) => n + 1)}>
            {t("common.retry")}
          </Button>
        </p>
      </MessageBanner>
    );
  } else if (load.state === "unpublished") {
    body = (
      <MessageBanner kind="note">
        <p>{t("legalDocument.notPublished")}</p>
      </MessageBanner>
    );
  } else if (load.state === "elsewhere") {
    const { offered } = load;
    body = (
      <>
        <MessageBanner kind="note">
          <p>{t("legalDocument.notInLanguage", { language: NAMES[uiLanguage] })}</p>
        </MessageBanner>
        <div className="form-actions">
          <Button
            variant="secondary"
            onClick={() => setChosen({ ui: uiLanguage, document: offered })}
          >
            <span lang={offered}>{t("legalDocument.showOther", { language: NAMES[offered] })}</span>
          </Button>
        </div>
      </>
    );
  } else {
    const { document } = load;
    body = (
      <>
        {document.language !== uiLanguage ? (
          <p className="help">
            {t("legalDocument.otherLanguage", { language: NAMES[document.language] })}
          </p>
        ) : null}
        <p className="meta acceptance-meta">
          {t("legalDocument.meta", {
            version: document.version,
            language: NAMES[document.language],
            date: formatDate(document.published_at, uiLanguage),
          })}{" "}
          ·{" "}
          <DocumentDownload
            document={document}
            label={t("legalDocument.download")}
            accessibleLabel={t("legalDocument.downloadNamed", {
              title,
              version: document.version,
            })}
          />
        </p>
      </>
    );
  }

  return (
    <div className="center acceptance">
      <h1>{title}</h1>
      {body}
    </div>
  );
}
