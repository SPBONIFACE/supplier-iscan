// The organisation activation and renewal screen (#41; mock-ups 07-activation-documents,
// 07-activation-ready and 07-activation-confirmed). While the organisation is pending activation,
// or must renew its acceptance after a material change, its members come here before anything
// else. The legal entity, the document language, a download of every current document, and the
// unticked authority box come before the confirmation. The authority statement is the API's (the
// instance's content file); the authority-box wording and the legal content of the renewal message
// are the owner's (src/content/acceptance-text.json). Nothing here drafts regulatory text.
import { type FormEvent, useEffect, useId, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router";
import { useAuth } from "../auth/AuthContext";
import {
  ACTIVATION_PATH,
  homePath,
  ORGANISATION_PATH,
  requiredGate,
  safeNext,
} from "../auth/paths";
import { DocumentDownload } from "../components/DocumentDownload";
import { Button, FormField, LoadingIndicator, MessageBanner } from "../components/ui";
import { acceptanceText } from "../content/acceptanceText";
import {
  type Acceptance,
  api,
  type DocumentVersion,
  type FieldError,
  type Language,
  type OrganisationActivation,
} from "../lib/api";
import { countryOptions } from "../lib/countries";
import { countryName, formatDate, formatDateTime } from "../lib/format";
import { useTitle } from "../lib/useTitle";

const NAMES: Record<Language, string> = { en: "English", fr: "Français" };

type Errors = { legalName?: string; country?: string; registrationId?: string; box?: string };

type Confirmed = {
  acceptance: Acceptance;
  documents: DocumentVersion[];
  renewal: boolean;
};

/** "PDF", "DOCX"…: the kind of file, from its name or its media type. */
function fileKind(document: DocumentVersion): string {
  const extension = /\.([A-Za-z0-9]{1,10})$/.exec(document.file_name)?.[1];
  if (extension) return extension.toUpperCase();
  return document.media_type === "application/pdf" ? "PDF" : document.media_type;
}

const fieldOf = (error: FieldError): keyof Errors | null => {
  const field = String(error.field ?? "");
  if (field.endsWith("legal_name")) return "legalName";
  if (field.endsWith("registration_id")) return "registrationId";
  if (field.endsWith("country")) return "country";
  if (field.endsWith("authority_confirmed")) return "box";
  return null;
};

export function ActivationPage() {
  const { t, i18n } = useTranslation();
  const { user, setUser, signOut } = useAuth();
  const [params] = useSearchParams();
  const next = safeNext(params.get("next"));
  const uiLanguage: Language = i18n.language === "fr" ? "fr" : "en";

  const [language, setLanguage] = useState<Language>(uiLanguage);
  const [data, setData] = useState<OrganisationActivation | null>(null);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "unavailable">("loading");
  const [attempt, setAttempt] = useState(0);
  const [legalName, setLegalName] = useState("");
  const [registrationId, setRegistrationId] = useState("");
  const [country, setCountry] = useState("");
  const prefilled = useRef(false);
  const [downloaded, setDownloaded] = useState<ReadonlySet<string>>(new Set());
  const [ticked, setTicked] = useState(false);
  const [errors, setErrors] = useState<Errors>({});
  const [submitting, setSubmitting] = useState(false);
  const [problem, setProblem] = useState<"unavailable" | "outdated" | null>(null);
  const [notRepresentative, setNotRepresentative] = useState(false);
  const [confirmed, setConfirmed] = useState<Confirmed | null>(null);
  const banner = useRef<HTMLDivElement>(null);
  const nameRef = useRef<HTMLInputElement>(null);
  const registrationRef = useRef<HTMLInputElement>(null);
  const countryRef = useRef<HTMLSelectElement>(null);
  const boxRef = useRef<HTMLInputElement>(null);
  const countryId = useId();
  const languageId = useId();
  const reasonId = useId();
  const statementId = useId();
  const countries = useMemo(() => countryOptions(uiLanguage), [uiLanguage]);
  useTitle(t("activation.title"));

  useEffect(() => {
    let current = true;
    setLoadState("loading");
    void api.getOrganisationActivation(language).then(async (result) => {
      if (!current) return;
      if (result.ok) {
        if (result.data.status === "active") {
          // Already active (another member confirmed meanwhile): the routing takes over.
          const me = await api.getCurrentUser();
          if (current && me.ok) setUser(me.data);
          return;
        }
        setData(result.data);
        setLoadState("ready");
        const entity = result.data.legal_entity;
        if (entity && !prefilled.current) {
          // A renewal repeats the steps with the legal entity recorded earlier.
          prefilled.current = true;
          setLegalName(entity.legal_name);
          setCountry(entity.country);
          setRegistrationId(entity.registration_id ?? "");
        }
      } else if (result.kind === "conflict") {
        // Self-hosted: there is no activation. The routing never sends anyone here then.
        const me = await api.getCurrentUser();
        if (current && me.ok) setUser(me.data);
        else if (current) setLoadState("unavailable");
      } else if (result.kind !== "unauthorized") {
        setLoadState("unavailable");
      }
    });
    return () => {
      current = false;
    };
  }, [language, attempt, setUser]);

  useEffect(() => {
    if (problem) banner.current?.focus();
  }, [problem]);

  if (!user) return null; // the protected route sends a signed-out user to sign in
  if (!confirmed && requiredGate(user) !== ACTIVATION_PATH) {
    return <Navigate to={next ?? homePath(user)} replace />;
  }

  const signOutButton = (
    <Button variant="text" onClick={() => void signOut()}>
      {t("nav.signOut")}
    </Button>
  );

  // "Data and access" stays reachable while the organisation is held here (#250); the route guard
  // lets a gated member open it, and only it.
  const organisationLink = (
    <p>
      <Link className="btn btn-text" to={ORGANISATION_PATH}>
        {t("nav.organisation")}
      </Link>
    </p>
  );

  if (confirmed) {
    return <ConfirmedView confirmed={confirmed} next={next} />;
  }

  if (!data) {
    return loadState === "unavailable" ? (
      <div className="center">
        <h1>{t("activation.title")}</h1>
        <MessageBanner kind="error">
          <p>{t("activation.loadError")}</p>
          <p>
            <Button variant="secondary" onClick={() => setAttempt((n) => n + 1)}>
              {t("common.retry")}
            </Button>
          </p>
        </MessageBanner>
        <p className="form-actions">{signOutButton}</p>
        {organisationLink}
      </div>
    ) : (
      <LoadingIndicator />
    );
  }

  const renewal = data.status === "acceptance_renewal_required";

  // First activation by the representative only (owner decision, 11 Dec 2026).
  if (notRepresentative || !data.can_confirm) {
    return (
      <div className="center">
        <span className="micro eyebrow">{t("activation.eyebrow")}</span>
        <h1>{t("activation.notRepresentativeTitle")}</h1>
        <MessageBanner kind="note">
          <p>{t("activation.notRepresentativeBody")}</p>
        </MessageBanner>
        <p className="form-actions">{signOutButton}</p>
        {organisationLink}
      </div>
    );
  }

  const shown = loadState === "ready" && data.language === language;
  const documents = data.documents;
  const listed = documents.flatMap((entry) => (entry.document ? [entry.document] : []));
  const allDownloaded =
    shown && data.complete && listed.length > 0 && listed.every((d) => downloaded.has(d.id));
  const entityFilled = legalName.trim() !== "" && country !== "";
  const ready = shown && data.complete && allDownloaded && entityFilled && ticked;
  const reason = !shown
    ? t("activation.reasonLoading")
    : !data.complete
      ? t("activation.reasonMissing")
      : !allDownloaded
        ? t("activation.reasonDownload")
        : !entityFilled
          ? t("activation.reasonEntity")
          : !ticked
            ? t("activation.reasonBox")
            : null;

  function changeLanguage(value: Language) {
    setLanguage(value);
    setDownloaded(new Set()); // downloads count for the language shown only
  }

  async function confirm() {
    if (submitting || !data) return;
    if (!ready) {
      // Say what is missing, at the first place to fix.
      const found: Errors = {
        legalName: legalName.trim() ? undefined : t("activation.legalNameRequired"),
        country: country ? undefined : t("activation.countryRequired"),
      };
      setErrors(found);
      if (found.legalName) nameRef.current?.focus();
      else if (found.country) countryRef.current?.focus();
      else if (allDownloaded && !ticked) boxRef.current?.focus();
      return;
    }
    setErrors({});
    setProblem(null);
    setSubmitting(true);
    const result = await api.activateOrganisation({
      legal_entity: {
        legal_name: legalName.trim(),
        country,
        registration_id: registrationId.trim() || null,
      },
      language,
      document_version_ids: listed.map((d) => d.id),
      authority_confirmed: true,
    });
    setSubmitting(false);
    if (result.ok) {
      setConfirmed({ acceptance: result.data, documents: listed, renewal });
      return;
    }
    if (result.kind === "unauthorized") return; // the shell sends the member to sign in
    if (result.kind === "refused" && result.accessReason === "not_organisation_representative") {
      setNotRepresentative(true);
      return;
    }
    if (result.kind === "conflict") {
      // New versions were published meanwhile (or the organisation is already active): reload.
      setProblem("outdated");
      setDownloaded(new Set());
      setAttempt((n) => n + 1);
      return;
    }
    if (result.kind === "validation") {
      const found: Errors = {};
      for (const error of result.errors) {
        const field = fieldOf(error);
        if (field) found[field] = t(`activation.invalid.${field}`);
      }
      if (Object.keys(found).length > 0) {
        setErrors(found);
        if (found.legalName) nameRef.current?.focus();
        else if (found.registrationId) registrationRef.current?.focus();
        else if (found.country) countryRef.current?.focus();
        else boxRef.current?.focus();
        return;
      }
    }
    setProblem("unavailable");
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    void confirm();
  }

  return (
    <div className="activation">
      <div className="pagehead">
        <div className="titles">
          <span className="micro eyebrow">
            {t(renewal ? "activation.eyebrowRenewal" : "activation.eyebrow")}
          </span>
          <h1>{t("activation.title")}</h1>
          <p className="prose">{t("activation.intro")}</p>
        </div>
      </div>
      {problem ? (
        <MessageBanner kind="error" bannerRef={banner}>
          <p>{t(problem === "outdated" ? "activation.outdated" : "activation.unavailable")}</p>
          {problem === "unavailable" ? (
            <p>
              <Button variant="secondary" onClick={() => void confirm()}>
                {t("common.retry")}
              </Button>
            </p>
          ) : null}
        </MessageBanner>
      ) : null}
      {renewal && data.renewal ? (
        <div className="flag acceptance-flag">
          <span className="micro">{t("activation.renewalLabel")}</span>
          <p>
            {t("activation.renewalBody", {
              date: formatDate(data.renewal.accepted_at, uiLanguage),
            })}
          </p>
          <ul>
            {data.renewal.changed.map((change) => (
              <li key={change.kind}>
                {t("activation.changed", {
                  title: t(`documents.kind.${change.kind}`),
                  accepted: change.accepted.version,
                  current: change.current.version,
                  language: NAMES[change.current.language],
                })}
              </li>
            ))}
          </ul>
          <p lang={uiLanguage}>{acceptanceText("organisationRenewal", uiLanguage)}</p>
        </div>
      ) : null}
      <form className="sidecol" noValidate onSubmit={onSubmit}>
        <ol className="steps">
          <li>
            <div>
              <h2>{t("activation.entityHeading")}</h2>
              <div className="grid2">
                <FormField
                  label={t("activation.legalName")}
                  value={legalName}
                  onChange={(event) => setLegalName(event.target.value)}
                  error={errors.legalName}
                  inputRef={nameRef}
                  autoComplete="organization"
                  maxLength={300}
                  required
                />
                <FormField
                  label={t("activation.registrationId")}
                  value={registrationId}
                  onChange={(event) => setRegistrationId(event.target.value)}
                  error={errors.registrationId}
                  help={t("activation.registrationIdHelp")}
                  maxLength={100}
                  inputRef={registrationRef}
                />
                <div className={errors.country ? "fld err" : "fld"}>
                  <label htmlFor={countryId}>{t("activation.country")}</label>
                  <select
                    id={countryId}
                    ref={countryRef}
                    value={country}
                    onChange={(event) => setCountry(event.target.value)}
                    aria-invalid={errors.country ? true : undefined}
                    aria-describedby={errors.country ? `${countryId}-error` : undefined}
                    required
                  >
                    <option value="">{t("activation.countryNone")}</option>
                    {countries.map((option) => (
                      <option key={option.code} value={option.code}>
                        {option.name}
                      </option>
                    ))}
                  </select>
                  {errors.country ? (
                    <span className="errmsg" id={`${countryId}-error`}>
                      {errors.country}
                    </span>
                  ) : null}
                </div>
              </div>
            </div>
          </li>
          <li>
            <div>
              <h2>{t("activation.languageHeading")}</h2>
              <div className="fld">
                <label htmlFor={languageId}>{t("activation.language")}</label>
                <select
                  id={languageId}
                  value={language}
                  onChange={(event) => changeLanguage(event.target.value === "fr" ? "fr" : "en")}
                  aria-describedby={`${languageId}-help`}
                >
                  <option value="en" lang="en">
                    {NAMES.en}
                  </option>
                  <option value="fr" lang="fr">
                    {NAMES.fr}
                  </option>
                </select>
                <span className="help" id={`${languageId}-help`}>
                  {t("activation.languageHelp")}
                </span>
              </div>
            </div>
          </li>
          <li>
            <div>
              <h2>{t("activation.documentsHeading")}</h2>
              <p className="help">{t("activation.documentsIntro")}</p>
              {shown ? (
                <>
                  {data.complete ? null : (
                    <MessageBanner kind="note">
                      <p>{t("activation.missing", { language: NAMES[language] })}</p>
                    </MessageBanner>
                  )}
                  <ul className="doc-list">
                    {documents.map((entry) => {
                      const title = t(`documents.kind.${entry.kind}`);
                      const version = entry.document;
                      return (
                        <li key={entry.kind}>
                          <span className="t">{title}</span>
                          {version ? (
                            <>
                              <span className="meta">
                                {t("activation.documentMeta", {
                                  version: version.version,
                                  language: NAMES[version.language],
                                  kind: fileKind(version),
                                })}
                              </span>
                              <DocumentDownload
                                document={version}
                                label={t("activation.download")}
                                accessibleLabel={t("activation.downloadNamed", {
                                  title,
                                  version: version.version,
                                })}
                                showDone
                                done={downloaded.has(version.id)}
                                onDownloaded={(id) =>
                                  setDownloaded((before) => new Set(before).add(id))
                                }
                              />
                            </>
                          ) : (
                            <span className="meta">
                              {t("activation.notPublished", { language: NAMES[language] })}
                            </span>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                </>
              ) : loadState === "unavailable" ? (
                <MessageBanner kind="error">
                  <p>{t("activation.loadError")}</p>
                  <p>
                    <Button variant="secondary" onClick={() => setAttempt((n) => n + 1)}>
                      {t("common.retry")}
                    </Button>
                  </p>
                </MessageBanner>
              ) : (
                <LoadingIndicator />
              )}
            </div>
          </li>
          <li>
            <div>
              <h2>{t("activation.authorityHeading")}</h2>
              <div className={errors.box ? "authority err" : "authority"}>
                <label className="choice">
                  <input
                    type="checkbox"
                    ref={boxRef}
                    checked={ticked}
                    onChange={(event) => setTicked(event.target.checked)}
                    aria-describedby={statementId}
                    aria-invalid={errors.box ? true : undefined}
                  />
                  <span lang={uiLanguage}>{acceptanceText("authorityBox", uiLanguage)}</span>
                </label>
                <p className="statement" id={statementId} lang={data.language}>
                  {data.authority_statement}
                </p>
                {errors.box ? <span className="errmsg">{errors.box}</span> : null}
              </div>
              <p className="meta">{t("activation.neverTicked")}</p>
              <div className="form-actions">
                <Button variant="secondary" onClick={() => void signOut()}>
                  {t("activation.cancel")}
                </Button>
                <button
                  type="submit"
                  className="btn btn-primary"
                  aria-disabled={!ready || submitting ? "true" : undefined}
                  aria-describedby={reason ? reasonId : undefined}
                  aria-busy={submitting || undefined}
                >
                  {submitting
                    ? t("activation.submitting")
                    : t(renewal ? "activation.submitRenewal" : "activation.submit")}
                </button>
                {reason ? (
                  <span className="reason" id={reasonId}>
                    {reason}
                  </span>
                ) : null}
              </div>
              {organisationLink}
            </div>
          </li>
        </ol>
        <aside aria-label={t("activation.recordedHeading")}>
          <span className="micro">{t("activation.recordedHeading")}</span>
          <p>{t("activation.recordedBody")}</p>
          <p>{t("activation.recordedPackage")}</p>
        </aside>
      </form>
    </div>
  );
}

/** The record of the acceptance just made (read-only), then the way into the workspace. */
function ConfirmedView({ confirmed, next }: { confirmed: Confirmed; next: string | null }) {
  const { t, i18n } = useTranslation();
  const { user, setUser } = useAuth();
  const navigate = useNavigate();
  const [opening, setOpening] = useState(false);
  const [openFailed, setOpenFailed] = useState(false);
  const uiLanguage: Language = i18n.language === "fr" ? "fr" : "en";
  if (!user) return null;
  const { acceptance, documents: accepted } = confirmed;
  const entity = acceptance.legal_entity;
  // The account-use rules may come next: the current user says so, and the routing follows.
  const open = async () => {
    if (opening) return;
    setOpening(true);
    setOpenFailed(false);
    const me = await api.getCurrentUser();
    setOpening(false);
    if (me.ok) {
      setUser(me.data);
      navigate(next ?? homePath(me.data), { replace: true });
    } else if (me.kind !== "unauthorized") {
      setOpenFailed(true);
    }
  };
  return (
    <div className="activation">
      <div className="pagehead">
        <div className="titles">
          <span className="micro eyebrow">
            {t(confirmed.renewal ? "activation.eyebrowRenewal" : "activation.eyebrow")}
          </span>
          <h1>
            {t(confirmed.renewal ? "activation.renewedTitle" : "activation.confirmedTitle", {
              name: entity?.legal_name ?? "",
            })}
          </h1>
        </div>
      </div>
      <MessageBanner kind="note">
        <p>{t(confirmed.renewal ? "activation.renewedBody" : "activation.confirmedBody")}</p>
      </MessageBanner>
      {openFailed ? (
        <MessageBanner kind="error">
          <p>{t("activation.openFailed")}</p>
        </MessageBanner>
      ) : null}
      <section className="acceptance-record">
        <h2>{t("activation.recordHeading")}</h2>
        <dl className="kv">
          <dt>{t("activation.acceptedBy")}</dt>
          <dd>{user.email}</dd>
          {entity ? (
            <>
              <dt>{t("activation.entityHeading")}</dt>
              <dd>
                {[
                  entity.legal_name,
                  entity.registration_id,
                  countryName(entity.country, uiLanguage),
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </dd>
            </>
          ) : null}
          <dt>{t("activation.authorityStatement")}</dt>
          <dd>{t("activation.authorityConfirmed")}</dd>
          <dt>{t("activation.time")}</dt>
          <dd>{formatDateTime(acceptance.accepted_at, uiLanguage)}</dd>
          <dt>{t("activation.languageRecorded")}</dt>
          <dd>{NAMES[acceptance.language]}</dd>
          <dt>{t("activation.versions")}</dt>
          <dd>
            <ul className="plain">
              {accepted.map((d) => (
                <li key={d.id}>
                  {t("activation.versionLine", {
                    title: t(`documents.kind.${d.kind}`),
                    version: d.version,
                  })}
                </li>
              ))}
            </ul>
          </dd>
        </dl>
        <p className="help">{t("activation.packageNote")}</p>
        <div className="form-actions">
          <Button
            onClick={() => void open()}
            loading={opening}
            loadingLabel={t("activation.opening")}
          >
            {openFailed ? t("common.retry") : t("activation.open")}
          </Button>
        </div>
      </section>
    </div>
  );
}
