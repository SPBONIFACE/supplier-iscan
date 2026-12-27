// One organisation (#48; mock-ups 54-org-detail, 54-invitation-revoke-confirm): figures,
// invitations, members, and the accepted package. Never a supplier name or profile content.
import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigate, useParams } from "react-router";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { Button } from "../../components/ui";
import {
  type Acceptance,
  type AdminOrganisationDetail,
  type ApiResult,
  api,
  type InvitationSummary,
} from "../../lib/api";
import { formatDate, formatEuro, formatMonth, formatNumber } from "../../lib/format";
import { saveFile } from "../../lib/saveFile";
import { useTitle } from "../../lib/useTitle";
import { Crumb, errorsPath, Loaded, organisationPath, StatusBadge, useLoad } from "./shared";

type Detail = { organisation: AdminOrganisationDetail; acceptances: Acceptance[] };

const STATUS_BADGE: Record<InvitationSummary["status"], string> = {
  pending: "badge badge--pending",
  used: "badge badge--decided",
  revoked: "badge badge--deleted",
  expired: "badge badge--deleted",
};

/** What is announced after an action; an error is an alert. */
type Note = { text: string; error?: boolean };

export function OrganisationDetailPage() {
  const { organisationId = "" } = useParams();
  const { t } = useTranslation();
  const read = useCallback(async (): Promise<ApiResult<Detail>> => {
    const [organisation, acceptances] = await Promise.all([
      api.getAdminOrganisation(organisationId),
      api.listOrganisationAcceptances(organisationId),
    ]);
    if (!organisation.ok) return organisation;
    if (!acceptances.ok) return acceptances;
    return {
      ok: true,
      data: { organisation: organisation.data, acceptances: acceptances.data.acceptances },
    };
  }, [organisationId]);
  const { load, reload } = useLoad(read);
  useTitle(load.kind === "ready" ? load.data.organisation.name : t("adminConsole.crumb"));
  return (
    <Loaded load={load} reload={reload}>
      {(data) => <Organisation data={data} reload={reload} />}
    </Loaded>
  );
}

function Organisation({ data, reload }: { data: Detail; reload: () => Promise<void> }) {
  const { t, i18n } = useTranslation();
  const language = i18n.language;
  const { organisation, acceptances } = data;
  const location = useLocation();
  const navigate = useNavigate();
  const extendedTo = (location.state as { extendedTo?: string } | null)?.extendedTo;
  const [note, setNote] = useState<Note | null>(
    extendedTo
      ? { text: t("adminConsole.detail.extended", { date: formatDate(extendedTo, language) }) }
      : null,
  );
  const [revoking, setRevoking] = useState<InvitationSummary | null>(null);
  const [downloading, setDownloading] = useState(false);
  const noteRef = useRef<HTMLDivElement>(null);

  // Said once: the date leaves the history entry once read, so a reload does not repeat it.
  useEffect(() => {
    if (extendedTo) navigate(location.pathname, { replace: true, state: null });
  }, [extendedTo, location.pathname, navigate]);

  // A message takes the focus when it appears, so that it is read.
  useEffect(() => {
    if (note) noteRef.current?.focus();
  }, [note]);

  // Newest first, as the API lists them.
  const accepted = acceptances.filter((one) => one.kind === "organisation");
  const latest = accepted[0];
  const first = accepted[accepted.length - 1];
  const month = formatMonth(new Date(), language);

  const ofLimit = (used: number, limit: number | null) =>
    t("adminConsole.of", {
      used: formatNumber(used, language),
      limit: limit === null ? t("adminConsole.unlimited") : formatNumber(limit, language),
    });

  const download = async () => {
    if (downloading) return;
    setDownloading(true);
    setNote(null);
    const result = await api.downloadAcceptancePackage(organisation.id);
    setDownloading(false);
    if (result.ok) saveFile(result.data.blob, result.data.filename);
    else if (result.kind !== "unauthorized") {
      setNote({ text: t("adminConsole.detail.downloadError"), error: true });
    }
  };

  const revoked = (message: Note) => {
    setRevoking(null);
    setNote(message);
    void reload();
  };

  const deletion = organisation.data_deletion;

  return (
    <>
      <div className="ph">
        <div>
          <Crumb to="/admin" label={t("adminConsole.crumb")} />
          <h1 className="anywhere">{organisation.name}</h1>
          <p>
            <StatusBadge organisation={organisation} />
          </p>
          {first && latest?.legal_entity ? (
            <p className="meta">
              {t("adminConsole.detail.activated", {
                date: formatDate(first.accepted_at, language),
                entity: latest.legal_entity.legal_name,
              })}
            </p>
          ) : null}
        </div>
        <div className="ph-actions">
          <Button
            variant="secondary"
            disabled={!latest}
            disabledReason={t("adminConsole.detail.afterActivation")}
            loading={downloading}
            loadingLabel={t("adminConsole.detail.downloading")}
            onClick={() => void download()}
          >
            {t("adminConsole.detail.download")}
          </Button>
          <Link className="btn btn-primary" to={`${organisationPath(organisation.id)}/invite`}>
            {t("adminConsole.detail.createInvitation")}
          </Link>
        </div>
      </div>

      {note ? (
        <div className="msg" role={note.error ? "alert" : "status"} tabIndex={-1} ref={noteRef}>
          <p>{note.text}</p>
        </div>
      ) : null}

      <dl className="figures">
        <div>
          <dt className="micro">{t("adminConsole.detail.members")}</dt>
          <dd>{ofLimit(organisation.member_count, organisation.seat_limit)}</dd>
        </div>
        <div>
          <dt className="micro">{t("adminConsole.detail.profiles")}</dt>
          <dd>{ofLimit(organisation.profiles_used, organisation.profile_quota)}</dd>
        </div>
        <div>
          <dt className="micro">{t("adminConsole.detail.ends")}</dt>
          <dd>
            {organisation.access_ends_at ? (
              <>
                {formatDate(organisation.access_ends_at, language)} ·{" "}
                <Link to={`${organisationPath(organisation.id)}/extend`}>
                  {t("adminConsole.detail.extend")}
                </Link>
              </>
            ) : organisation.status === "pending_activation" ? (
              t("adminConsole.fromActivation")
            ) : (
              t("adminConsole.noEndDate")
            )}
          </dd>
        </div>
        <div>
          <dt className="micro">{t("adminConsole.detail.cost")}</dt>
          <dd>
            {t("adminConsole.detail.costValue", {
              month: formatEuro(organisation.llm_cost_month_eur, language),
              monthName: month,
              total: formatEuro(organisation.llm_cost_total_eur, language),
            })}
          </dd>
        </div>
        <div>
          <dt className="micro">{t("adminConsole.detail.errors")}</dt>
          <dd>
            {organisation.errors_7_days > 0 ? (
              <Link to={errorsPath(organisation.id)}>
                {t("adminConsole.errorCount", { count: organisation.errors_7_days })}
              </Link>
            ) : (
              t("adminConsole.errorCount", { count: 0 })
            )}
          </dd>
        </div>
        <div>
          <dt className="micro">{t("adminConsole.detail.data")}</dt>
          <dd>
            {deletion
              ? t(`adminConsole.detail.dataStatus.${deletion.status}`, {
                  date: formatDate(deletion.completed_at ?? deletion.requested_at, language),
                })
              : t("adminConsole.detail.noData")}
          </dd>
        </div>
      </dl>
      <p className="meta">{t("adminConsole.errorsNote")}</p>

      <section className="sect" aria-labelledby="invitations-h">
        <div className="sect-h">
          <h2 id="invitations-h">{t("adminConsole.detail.invitations")}</h2>
          <span className="meta">{t("adminConsole.detail.invitationsNote")}</span>
        </div>
        {organisation.invitations.length === 0 ? (
          <p>{t("adminConsole.detail.noInvitations")}</p>
        ) : (
          <div className="console-tw">
            <table className="tbl console-tbl" aria-labelledby="invitations-h">
              <thead>
                <tr>
                  <th scope="col">{t("adminConsole.detail.email")}</th>
                  <th scope="col">{t("adminConsole.detail.invitationStatus")}</th>
                  <th scope="col">{t("adminConsole.detail.created")}</th>
                  <th scope="col">{t("adminConsole.detail.expires")}</th>
                  <th scope="col">
                    <span className="vh">{t("adminConsole.detail.actions")}</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {organisation.invitations.map((invitation) => (
                  <tr key={invitation.id}>
                    <td className="anywhere" data-label={t("adminConsole.detail.email")}>
                      {invitation.email}
                    </td>
                    <td data-label={t("adminConsole.detail.invitationStatus")}>
                      <span className={STATUS_BADGE[invitation.status]}>
                        {t(`adminConsole.detail.statuses.${invitation.status}`)}
                      </span>
                    </td>
                    <td data-label={t("adminConsole.detail.created")}>
                      {formatDate(invitation.created_at, language)}
                    </td>
                    <td data-label={t("adminConsole.detail.expires")}>
                      {formatDate(invitation.expires_at, language)}
                    </td>
                    <td
                      data-label={
                        invitation.status === "pending"
                          ? t("adminConsole.detail.actions")
                          : undefined
                      }
                    >
                      {invitation.status === "pending" ? (
                        <button
                          type="button"
                          className="btn btn-text"
                          onClick={() => {
                            setNote(null);
                            setRevoking(invitation);
                          }}
                        >
                          {t("adminConsole.detail.revoke")}
                          <span className="vh">
                            {t("adminConsole.detail.revokeFor", { email: invitation.email })}
                          </span>
                        </button>
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section className="sect" aria-labelledby="members-h">
        <h2 id="members-h">{t("adminConsole.detail.members")}</h2>
        {organisation.members.length === 0 ? (
          <p>{t("adminConsole.detail.noMembers")}</p>
        ) : (
          <div className="console-tw">
            <table className="tbl console-tbl" aria-labelledby="members-h">
              <thead>
                <tr>
                  <th scope="col">{t("adminConsole.detail.email")}</th>
                  <th scope="col">{t("adminConsole.detail.role")}</th>
                  <th scope="col">{t("adminConsole.detail.lastSignIn")}</th>
                </tr>
              </thead>
              <tbody>
                {organisation.members.map((one) => (
                  <tr key={one.id}>
                    <td className="anywhere" data-label={t("adminConsole.detail.email")}>
                      {one.email}
                    </td>
                    <td data-label={t("adminConsole.detail.role")}>
                      {latest && one.id === latest.user_id
                        ? t("adminConsole.detail.representative", {
                            date: formatDate(latest.accepted_at, language),
                          })
                        : one.role === "admin"
                          ? t("adminConsole.detail.administrator")
                          : t("adminConsole.detail.member")}
                    </td>
                    <td data-label={t("adminConsole.detail.lastSignIn")}>
                      {one.last_login_at
                        ? formatDate(one.last_login_at, language)
                        : t("adminConsole.detail.never")}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {revoking ? (
        <RevokeDialog invitation={revoking} onCancel={() => setRevoking(null)} onDone={revoked} />
      ) : null}
    </>
  );
}

function RevokeDialog({
  invitation,
  onCancel,
  onDone,
}: {
  invitation: InvitationSummary;
  onCancel: () => void;
  onDone: (note: Note) => void;
}) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  const confirm = async () => {
    if (busy) return;
    setBusy(true);
    setFailed(false);
    const result = await api.revokeInvitation(invitation.id);
    if (result.ok) onDone({ text: t("adminConsole.revoke.done") });
    else if (result.kind === "conflict") {
      onDone({ text: t("adminConsole.revoke.used"), error: true });
    } else {
      setBusy(false);
      if (result.kind !== "unauthorized") setFailed(true);
    }
  };

  return (
    <ConfirmDialog title={t("adminConsole.revoke.title")} onCancel={onCancel} busy={busy}>
      {({ cancel }) => (
        <>
          <p className="prose anywhere">
            {t("adminConsole.revoke.body", { email: invitation.email })}
          </p>
          {failed ? (
            <div className="msg" role="alert">
              <p>{t("adminConsole.revoke.error")}</p>
            </div>
          ) : null}
          <div className="form-actions">
            <Button variant="secondary" onClick={cancel} disabled={busy}>
              {t("adminConsole.revoke.cancel")}
            </Button>
            <Button
              loading={busy}
              loadingLabel={t("adminConsole.revoke.busy")}
              onClick={() => void confirm()}
            >
              {t("adminConsole.revoke.confirm")}
            </Button>
          </div>
        </>
      )}
    </ConfirmDialog>
  );
}
