// "Data and access" (#43; mock-ups 07-delete-org-data, 07-delete-org-data-confirm, 07-delete-org-data-done):
// the access end and the profiles used, the request to delete all of the organisation's profile data,
// its progress, and the latest deletion record (requester, date, counts per data class), shown to every
// member on every later visit. Owner-approved deviations (15 Dec 2026): no "Seats" line, no
// "A confirmation was sent to …" line, no confirmation PDF. Reachable while an acceptance is pending.
import { type FormEvent, Fragment, useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useAuth } from "../auth/AuthContext";
import { requiredGate } from "../auth/paths";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { Button, FormField, LoadingIndicator } from "../components/ui";
import {
  api,
  type DataDeletionCounts,
  type DataDeletionRequest,
  type MemberOrganisation,
} from "../lib/api";
import { formatDate, formatDateTime, formatNumber } from "../lib/format";
import { useTitle } from "../lib/useTitle";

/** How often a pending request is read again (ms). The deletion runs as a queue job. */
export const POLL_INTERVAL_MS = 3000;

const CLASSES: (keyof DataDeletionCounts)[] = [
  "profiles",
  "source_documents",
  "facts",
  "assessment_statements",
  "buyer_inputs",
  "identity_chats",
];

type Access =
  | { kind: "loading" }
  | { kind: "ready"; organisation: MemberOrganisation }
  | { kind: "pending" } // an acceptance is pending: GET /organisation answers 403 until it is done
  | { kind: "error" };

type Latest =
  | { kind: "loading" }
  | { kind: "none" }
  | { kind: "ready"; request: DataDeletionRequest }
  | { kind: "members_only" }
  | { kind: "error" };

export function OrganisationPage() {
  const { t, i18n } = useTranslation();
  const { user } = useAuth();
  const [access, setAccess] = useState<Access>({ kind: "loading" });
  const [latest, setLatest] = useState<Latest>({ kind: "loading" });
  const [asking, setAsking] = useState(false);
  const statusRef = useRef<HTMLDivElement>(null);
  const focusStatus = useRef(false);
  const gated = user ? requiredGate(user) !== null : false;
  useTitle(t("deletion.organisation.title"));

  const loadAccess = useCallback(async () => {
    const result = await api.getOrganisation();
    if (result.ok) setAccess({ kind: "ready", organisation: result.data });
    else if (result.kind === "refused" && result.accessReason) setAccess({ kind: "pending" });
    else if (result.kind !== "unauthorized") setAccess({ kind: "error" });
  }, []);

  const loadLatest = useCallback(async () => {
    setLatest({ kind: "loading" });
    const result = await api.getLatestOrganisationDataDeletion();
    if (result.ok) setLatest({ kind: "ready", request: result.data });
    else if (result.kind === "not_found") setLatest({ kind: "none" });
    else if (result.kind === "refused") setLatest({ kind: "members_only" });
    else if (result.kind !== "unauthorized") setLatest({ kind: "error" });
  }, []);

  useEffect(() => {
    void loadAccess();
    void loadLatest();
  }, [loadAccess, loadLatest]);

  // A pending request is read again at a modest interval until it is completed or failed. The timer
  // and any answer still on its way are dropped when the page goes.
  const pendingId =
    latest.kind === "ready" && latest.request.status === "pending" ? latest.request.id : null;
  useEffect(() => {
    if (!pendingId) return;
    let live = true;
    let timer: number | undefined;
    const tick = async () => {
      const result = await api.getOrganisationDataDeletion(pendingId);
      if (!live) return;
      if (result.ok && result.data.status !== "pending") {
        setLatest({ kind: "ready", request: result.data });
        return;
      }
      // Still pending, or not readable for a moment: read again later.
      timer = window.setTimeout(() => void tick(), POLL_INTERVAL_MS);
    };
    timer = window.setTimeout(() => void tick(), POLL_INTERVAL_MS);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [pendingId]);

  // After a request, focus moves to the progress message, which then turns into the confirmation.
  useEffect(() => {
    if (focusStatus.current && latest.kind === "ready") {
      focusStatus.current = false;
      statusRef.current?.focus();
    }
  }, [latest]);

  const onRequested = (request: DataDeletionRequest) => {
    focusStatus.current = true;
    setAsking(false);
    setLatest({ kind: "ready", request });
  };

  const organisationName = access.kind === "ready" ? access.organisation.name : null;
  const request = latest.kind === "ready" ? latest.request : null;
  const requester = request?.requested_by_email ?? t("deletion.organisation.formerMember");

  return (
    <>
      <div className="ph">
        <div>
          <span className="micro eyebrow">{t("deletion.organisation.eyebrow")}</span>
          <h1>{t("deletion.organisation.title")}</h1>
        </div>
      </div>

      {latest.kind === "loading" ? <LoadingIndicator /> : null}
      {latest.kind === "error" ? (
        <div className="msg" role="alert">
          <p>{t("deletion.organisation.loadError")}</p>
          <p>
            <Button variant="secondary" onClick={() => void loadLatest()}>
              {t("common.retry")}
            </Button>
          </p>
        </div>
      ) : null}
      {latest.kind === "members_only" ? (
        <div className="msg" role="status">
          <p>{t("deletion.organisation.membersOnly")}</p>
        </div>
      ) : null}

      {request && request.status !== "failed" ? (
        <div className="msg" role="status" tabIndex={-1} ref={statusRef}>
          {request.status === "pending" ? (
            <>
              <p>
                {t("deletion.organisation.pending", {
                  date: formatDateTime(request.requested_at, i18n.language),
                  requester,
                })}
              </p>
              <p>{t("deletion.organisation.pendingHelp")}</p>
            </>
          ) : (
            <>
              <p>
                <strong>{t("deletion.organisation.doneLead")}</strong>
              </p>
              <p>
                {organisationName
                  ? t("deletion.organisation.done", {
                      organisation: organisationName,
                      date: formatDateTime(
                        request.completed_at ?? request.requested_at,
                        i18n.language,
                      ),
                    })
                  : t("deletion.organisation.doneNoName", {
                      date: formatDateTime(
                        request.completed_at ?? request.requested_at,
                        i18n.language,
                      ),
                    })}
              </p>
            </>
          )}
        </div>
      ) : null}
      {request?.status === "failed" ? (
        <div className="msg" role="alert" tabIndex={-1} ref={statusRef}>
          <p>
            <strong>{t("deletion.organisation.failedLead")}</strong>
          </p>
          <p>
            {t("deletion.organisation.failed", {
              date: formatDateTime(request.requested_at, i18n.language),
              requester,
            })}
          </p>
        </div>
      ) : null}

      {request?.status === "completed" && request.counts ? (
        <section className="sect" aria-labelledby="deleted-h">
          <h2 id="deleted-h">{t("deletion.organisation.whatDeleted")}</h2>
          <CountsTable counts={request.counts} />
          <p className="meta">
            {t("deletion.organisation.requestedBy", {
              requester,
              date: formatDateTime(request.requested_at, i18n.language),
            })}
          </p>
        </section>
      ) : null}

      {/* A hosted administrator sees the members-only message only. */}
      {latest.kind === "members_only" ? null : (
        <section className="sect" aria-labelledby="access-h">
          <h2 id="access-h">{t("deletion.organisation.access")}</h2>
          {access.kind === "loading" ? <LoadingIndicator /> : null}
          {access.kind === "ready" ? <AccessDetails organisation={access.organisation} /> : null}
          {access.kind === "pending" || (access.kind === "error" && gated) ? (
            <p className="prose">{t("deletion.organisation.accessPending")}</p>
          ) : null}
          {access.kind === "error" && !gated ? (
            <p className="prose">{t("deletion.organisation.accessLoadError")}</p>
          ) : null}
        </section>
      )}

      {latest.kind === "none" || (request && request.status !== "pending") ? (
        <section className="sect" aria-labelledby="delete-h">
          <h2 id="delete-h">{t("deletion.organisation.deleteHeading")}</h2>
          <p className="prose">{t("deletion.organisation.deleteIntro")}</p>
          <div className="form-actions">
            <Button variant="secondary" onClick={() => setAsking(true)}>
              {request?.status === "failed"
                ? t("deletion.organisation.requestAgain")
                : t("deletion.organisation.request")}
            </Button>
          </div>
        </section>
      ) : null}

      {asking ? (
        <RequestDialog
          organisationName={organisationName}
          onCancel={() => setAsking(false)}
          onRequested={onRequested}
        />
      ) : null}
    </>
  );
}

function AccessDetails({ organisation }: { organisation: MemberOrganisation }) {
  const { t, i18n } = useTranslation();
  const quota = organisation.profile_quota;
  const used =
    quota === null || organisation.profiles_remaining === null
      ? null
      : Math.max(0, quota - organisation.profiles_remaining);
  return (
    <dl className="kv">
      <dt>{t("deletion.organisation.accessEnds")}</dt>
      <dd>
        {organisation.access_ends_at
          ? formatDate(organisation.access_ends_at, i18n.language)
          : t("deletion.organisation.accessUnlimited")}
      </dd>
      <dt>{t("deletion.organisation.profilesUsed")}</dt>
      <dd>
        {quota === null || used === null
          ? t("deletion.organisation.profilesUnlimited")
          : t("deletion.organisation.profilesUsedOf", {
              used: formatNumber(used, i18n.language),
              quota: formatNumber(quota, i18n.language),
            })}
      </dd>
    </dl>
  );
}

function CountsTable({ counts }: { counts: DataDeletionCounts }) {
  const { t, i18n } = useTranslation();
  return (
    <div className="tw">
      <table className="tbl">
        <caption className="vh">{t("deletion.organisation.caption")}</caption>
        <thead>
          <tr>
            <th scope="col">{t("deletion.organisation.dataClass")}</th>
            <th scope="col" className="num">
              {t("deletion.organisation.deleted")}
            </th>
          </tr>
        </thead>
        <tbody>
          {CLASSES.map((key) => (
            <tr key={key}>
              <td>{t(`deletion.organisation.classes.${key}`)}</td>
              <td className="num">{formatNumber(counts[key], i18n.language)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

type Preview =
  | { kind: "loading" }
  | { kind: "ready"; counts: DataDeletionCounts }
  | { kind: "error" };

/** The confirmation step: the counts from the preview, then the organisation name typed. */
function RequestDialog({
  organisationName,
  onCancel,
  onRequested,
}: {
  /** Null while an acceptance is pending (the organisation is not readable): the server checks the name. */
  organisationName: string | null;
  onCancel: () => void;
  onRequested: (request: DataDeletionRequest) => void;
}) {
  const { t, i18n } = useTranslation();
  const [preview, setPreview] = useState<Preview>({ kind: "loading" });
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [mismatch, setMismatch] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const field = useRef<HTMLInputElement>(null);
  const focusField = useRef(false);
  const whyId = useId();

  // After a 422, the field is focused once it carries aria-invalid and its error message.
  useEffect(() => {
    if (mismatch && focusField.current) {
      focusField.current = false;
      field.current?.focus();
    }
  }, [mismatch]);

  useEffect(() => {
    let live = true;
    void api.previewOrganisationDataDeletion().then((result) => {
      if (!live) return;
      setPreview(result.ok ? { kind: "ready", counts: result.data } : { kind: "error" });
    });
    return () => {
      live = false;
    };
  }, []);

  // The button is enabled once the exact name is typed; when the name cannot be read here, once
  // something is typed (the server compares it and answers 422 on a mismatch).
  const matches = organisationName === null ? typed.length > 0 : typed === organisationName;

  const submit = async (event?: FormEvent) => {
    event?.preventDefault();
    if (busy || !matches || preview.kind !== "ready") return;
    setBusy(true);
    setError(null);
    setMismatch(false);
    const result = await api.requestOrganisationDataDeletion(typed);
    if (result.ok) {
      onRequested(result.data);
      return;
    }
    if (result.pendingDeletionId) {
      // A request made meanwhile (by another member) is pending: show that one.
      const pending = await api.getOrganisationDataDeletion(result.pendingDeletionId);
      if (pending.ok) {
        onRequested(pending.data);
        return;
      }
    }
    setBusy(false);
    if (result.kind === "unauthorized") return; // the app sends the member to sign in
    if (result.kind === "validation") {
      // The alert below announces the error; the field takes the focus once it is marked invalid.
      focusField.current = true;
      setMismatch(true);
      return;
    }
    setError(
      result.kind === "refused"
        ? t("deletion.organisation.membersOnly")
        : t("deletion.organisation.requestError"),
    );
  };

  const title = organisationName
    ? t("deletion.organisation.dialogTitle", { organisation: organisationName })
    : t("deletion.organisation.dialogTitleNoName");

  return (
    <ConfirmDialog title={title} onCancel={onCancel} busy={busy}>
      {({ cancel }) => (
        <>
          {preview.kind === "loading" ? (
            <p role="status">{t("deletion.organisation.previewLoading")}</p>
          ) : null}
          {preview.kind === "error" ? (
            <div className="msg" role="alert">
              <p>{t("deletion.organisation.previewError")}</p>
            </div>
          ) : null}
          {preview.kind === "ready" ? (
            <>
              <dl className="kv">
                {CLASSES.map((key) => (
                  <Fragment key={key}>
                    <dt>{t(`deletion.organisation.classes.${key}`)}</dt>
                    <dd>{formatNumber(preview.counts[key], i18n.language)}</dd>
                  </Fragment>
                ))}
              </dl>
              <p className="prose">{t("deletion.organisation.irreversible")}</p>
              <form noValidate onSubmit={(event) => void submit(event)}>
                <FormField
                  label={t("deletion.organisation.typeName")}
                  value={typed}
                  onChange={(event) => {
                    setTyped(event.target.value);
                    setMismatch(false);
                  }}
                  error={mismatch ? t("deletion.organisation.mismatch") : null}
                  help={organisationName ?? undefined}
                  inputRef={field}
                  autoComplete="off"
                  spellCheck={false}
                />
              </form>
              {/* Always present, so that the error is announced when it appears, whether the
                  request was sent with Enter in the field or with the button. */}
              <p className="vh" role="alert">
                {mismatch ? t("deletion.organisation.mismatch") : ""}
              </p>
            </>
          ) : null}
          {error ? (
            <div className="msg" role="alert">
              <p>{error}</p>
            </div>
          ) : null}
          <div className="form-actions">
            <Button variant="secondary" onClick={cancel} disabled={busy}>
              {t("deletion.organisation.cancel")}
            </Button>
            {preview.kind === "ready" ? (
              <>
                <button
                  type="button"
                  className="btn btn-primary"
                  aria-disabled={!matches || busy ? "true" : undefined}
                  aria-busy={busy || undefined}
                  aria-describedby={matches ? undefined : whyId}
                  onClick={() => void submit()}
                >
                  {busy
                    ? t("deletion.organisation.requesting")
                    : t("deletion.organisation.confirm")}
                </button>
                {matches ? null : (
                  <span className="reason" id={whyId}>
                    {t("deletion.organisation.typeNameWhy")}
                  </span>
                )}
              </>
            ) : null}
          </div>
        </>
      )}
    </ConfirmDialog>
  );
}
