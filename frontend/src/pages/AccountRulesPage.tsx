// The account-use rules screen (#41; mock-ups 07-account-rules and 07-account-rules-renewal). A
// member who must accept the current account-use rules comes here before the workspace, and
// reaches the page asked for once they have accepted. The rules are the owner's file, offered for
// download unchanged; the acceptance-box wording and the legal content of the renewal message come
// from the owner's content file (src/content/acceptance-text.json), never from code.
import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router";
import { useAuth } from "../auth/AuthContext";
import {
  ACCOUNT_RULES_PATH,
  homePath,
  ORGANISATION_PATH,
  requiredGate,
  safeNext,
} from "../auth/paths";
import { DocumentDownload } from "../components/DocumentDownload";
import { Button, LoadingIndicator, MessageBanner } from "../components/ui";
import { acceptanceText } from "../content/acceptanceText";
import { api, type DocumentVersion, type Language } from "../lib/api";
import { formatDate } from "../lib/format";
import { useTitle } from "../lib/useTitle";

const NAMES: Record<Language, string> = { en: "English", fr: "Français" };
const other = (language: Language): Language => (language === "en" ? "fr" : "en");

type Load =
  | { state: "loading" }
  | { state: "ready"; document: DocumentVersion }
  | { state: "missing" }
  | { state: "unavailable" };

export function AccountRulesPage() {
  const { t, i18n } = useTranslation();
  const { user, setUser, signOut } = useAuth();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const next = safeNext(params.get("next"));
  const uiLanguage: Language = i18n.language === "fr" ? "fr" : "en";
  // The other language, when the rules are not published in the UI language and the member asks
  // for them in the other one. Changing the UI language goes back to the UI language.
  const [chosen, setChosen] = useState<{ ui: Language; document: Language } | null>(null);
  const language = chosen?.ui === uiLanguage ? chosen.document : uiLanguage;
  const [load, setLoad] = useState<Load>({ state: "loading" });
  const [attempt, setAttempt] = useState(0);
  const [ticked, setTicked] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [problem, setProblem] = useState<"unavailable" | "outdated" | null>(null);
  const banner = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLInputElement>(null);
  const reasonId = useId();
  useTitle(t("accountRules.title"));

  useEffect(() => {
    let current = true;
    setLoad({ state: "loading" });
    void api.getCurrentDocument("account_rules", language).then((result) => {
      if (!current) return;
      setTicked(false); // a box is never ticked for a version not yet shown
      if (result.ok) setLoad({ state: "ready", document: result.data });
      else if (result.kind === "not_found") setLoad({ state: "missing" });
      else if (result.kind !== "unauthorized") setLoad({ state: "unavailable" });
    });
    return () => {
      current = false;
    };
  }, [language, attempt]);

  useEffect(() => {
    if (problem) banner.current?.focus();
  }, [problem]);

  if (!user) return null; // the protected route sends a signed-out user to sign in
  if (requiredGate(user) !== ACCOUNT_RULES_PATH) {
    return <Navigate to={next ?? homePath(user)} replace />;
  }
  const signedIn = user;

  async function accept() {
    if (submitting || load.state !== "ready") return;
    if (!ticked) {
      box.current?.focus();
      return;
    }
    const { document } = load;
    setSubmitting(true);
    setProblem(null);
    const result = await api.acceptAccountRules(document.id, document.language);
    setSubmitting(false);
    if (result.ok) {
      setUser({
        ...signedIn,
        account_rules_acceptance_required: false,
        account_rules_renewal: false,
      });
      navigate(next ?? homePath(signedIn), { replace: true });
      return;
    }
    if (result.kind === "unauthorized") return; // the shell sends the member to sign in
    if (result.kind === "conflict") {
      // A newer version was published meanwhile: show it, the box unticked.
      setProblem("outdated");
      setAttempt((n) => n + 1);
      return;
    }
    if (result.kind === "refused" && result.accessReason !== "account_rules_not_accepted") {
      // The organisation must be activated or renew its acceptance first: the routing takes over.
      const me = await api.getCurrentUser();
      if (me.ok) {
        setUser(me.data);
        return;
      }
    }
    setProblem("unavailable");
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    void accept();
  }

  const problemBanner = problem ? (
    <MessageBanner kind="error" bannerRef={banner}>
      <p>{t(problem === "outdated" ? "accountRules.outdated" : "accountRules.unavailable")}</p>
      {problem === "unavailable" ? (
        <p>
          <Button variant="secondary" onClick={() => void accept()}>
            {t("common.retry")}
          </Button>
        </p>
      ) : null}
    </MessageBanner>
  ) : null;

  const signOutButton = (
    <Button variant="text" onClick={() => void signOut()}>
      {t("nav.signOut")}
    </Button>
  );

  // "Data and access" stays reachable while the member is held here (#250); the route guard lets a
  // gated member open it, and only it.
  const organisationLink = (
    <p>
      <Link className="btn btn-text" to={ORGANISATION_PATH}>
        {t("nav.organisation")}
      </Link>
    </p>
  );

  if (load.state === "loading") {
    return (
      <div className="center acceptance">
        <h1>{t("accountRules.title")}</h1>
        {problemBanner}
        <LoadingIndicator />
      </div>
    );
  }

  if (load.state === "unavailable") {
    return (
      <div className="center acceptance">
        <h1>{t("accountRules.title")}</h1>
        <MessageBanner kind="error">
          <p>{t("accountRules.loadError")}</p>
          <p>
            <Button variant="secondary" onClick={() => setAttempt((n) => n + 1)}>
              {t("common.retry")}
            </Button>
          </p>
        </MessageBanner>
        <p className="form-actions">{signOutButton}</p>
        {organisationLink}
      </div>
    );
  }

  if (load.state === "missing") {
    const offered = language === uiLanguage ? other(uiLanguage) : null;
    return (
      <div className="center acceptance">
        <h1>{t("accountRules.title")}</h1>
        <MessageBanner kind="note">
          <p>
            {offered
              ? t("accountRules.missing", { language: NAMES[language] })
              : t("accountRules.missingBoth")}
          </p>
        </MessageBanner>
        <div className="form-actions">
          {offered ? (
            <Button
              variant="secondary"
              onClick={() => setChosen({ ui: uiLanguage, document: offered })}
            >
              <span lang={offered}>
                {t("accountRules.showOther", { language: NAMES[offered] })}
              </span>
            </Button>
          ) : null}
          {signOutButton}
        </div>
        {organisationLink}
      </div>
    );
  }

  const { document } = load;
  const meta = t("accountRules.meta", {
    version: document.version,
    language: NAMES[document.language],
    date: formatDate(document.published_at, uiLanguage),
  });

  return (
    <div className="center acceptance">
      <h1>{t("accountRules.title")}</h1>
      {problemBanner}
      {signedIn.account_rules_renewal ? (
        <div className="flag acceptance-flag">
          <span className="micro">{t("accountRules.renewalLabel")}</span>
          <p>{t("accountRules.renewalBody", { version: document.version })}</p>
          <p lang={document.language}>{acceptanceText("accountRulesRenewal", document.language)}</p>
        </div>
      ) : null}
      {document.language !== uiLanguage ? (
        <p className="help">
          {t("accountRules.otherLanguage", { language: NAMES[document.language] })}
        </p>
      ) : null}
      <p className="meta acceptance-meta">
        {meta} ·{" "}
        <DocumentDownload
          document={document}
          label={t("accountRules.download")}
          accessibleLabel={t("accountRules.downloadNamed", { version: document.version })}
        />
      </p>
      <form className="form" noValidate onSubmit={onSubmit}>
        <label className="choice">
          <input
            type="checkbox"
            ref={box}
            checked={ticked}
            onChange={(event) => setTicked(event.target.checked)}
          />
          <span lang={document.language}>
            {acceptanceText("accountRulesBox", document.language, { version: document.version })}
          </span>
        </label>
        <div className="form-actions">
          <button
            type="submit"
            className="btn btn-primary"
            aria-disabled={!ticked || submitting ? "true" : undefined}
            aria-describedby={ticked ? undefined : reasonId}
            aria-busy={submitting || undefined}
          >
            {submitting ? t("accountRules.submitting") : t("accountRules.submit")}
          </button>
          {ticked ? null : (
            <span className="reason" id={reasonId}>
              {t("accountRules.tickToAccept")}
            </span>
          )}
          {signOutButton}
        </div>
        {organisationLink}
      </form>
    </div>
  );
}
