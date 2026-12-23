// The workspace (spec Flow 1, F5, F7; mock-ups 04-profile-list-*): the organisation's profile runs, the
// remaining quota, the entry to a new profile and the selection for comparison.
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useMatch, useNavigate } from "react-router";
import {
  type DeleteOutcome,
  DeleteProfileDialog,
  DeletionConfirmed,
} from "../components/DeleteProfile";
import { LoadingIndicator, MessageBanner } from "../components/ui";
import { api, type MemberOrganisation, type Run } from "../lib/api";
import { formatDate, formatNumber } from "../lib/format";
import { useTitle } from "../lib/useTitle";

// Only a run that produced a profile has a supplier card and can be compared.
const HAS_PROFILE = ["partial", "completed"];
const MAX_COMPARED = 20; // technical bound on the URL when the organisation does not state the maximum

const lastUpdated = (run: Run): string => run.finished_at ?? run.started_at ?? run.created_at;

type Loaded = { runs: Run[]; organisation: MemberOrganisation | null };
type State = { kind: "loading" } | { kind: "error" } | ({ kind: "ready" } & Loaded);

/** What the supplier card passes on when it sends the member back after a deletion (#43). */
export type WorkspaceArrival = { deletion?: DeleteOutcome } | null;

/** The message after a deletion: confirmed, or the profile was already gone. `key` marks each new one. */
type Notice = { outcome: DeleteOutcome; key: number } | null;

export function WorkspacePage() {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();
  const arrival = location.state as WorkspaceArrival;
  // The card open beside the list (route /profiles/:profileId), to mark its row.
  const openRun = useMatch("/profiles/:profileId")?.params.profileId ?? null;
  const [state, setState] = useState<State>({ kind: "loading" });
  const [selected, setSelected] = useState<string[]>([]);
  const [deleting, setDeleting] = useState<Run | null>(null);
  const [notice, setNotice] = useState<Notice>(() =>
    arrival?.deletion ? { outcome: arrival.deletion, key: 1 } : null,
  );
  const noticeRef = useRef<HTMLDivElement>(null);
  const focusedNotice = useRef(0);
  const refusalId = useId();
  const compareWhyId = useId();
  useTitle(t("workspace.title"));

  // The message from the card is shown once: the history entry forgets it, so going back or reloading
  // does not show it again.
  useEffect(() => {
    if (arrival?.deletion) navigate(location.pathname, { replace: true, state: null });
  }, [arrival, location.pathname, navigate]);

  // After a deletion, focus moves to the message (mock-up 07-delete-profile-done), once the list is there.
  useEffect(() => {
    if (notice && state.kind === "ready" && focusedNotice.current !== notice.key) {
      focusedNotice.current = notice.key;
      noticeRef.current?.focus();
    }
  }, [notice, state.kind]);

  const load = useCallback(async () => {
    setState({ kind: "loading" });
    const [runs, organisation] = await Promise.all([api.listRuns(), api.getOrganisation()]);
    // 401 is handled by the shell (redirect to sign-in); any other failure of the list is shown here.
    if (!runs.ok) return setState({ kind: "error" });
    // Without the organisation the list still works; quota and refusal are shown only when known.
    setState({
      kind: "ready",
      runs: runs.data.items,
      organisation: organisation.ok ? organisation.data : null,
    });
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (state.kind === "loading") {
    return (
      <>
        <h1>{t("workspace.title")}</h1>
        <LoadingIndicator />
      </>
    );
  }
  if (state.kind === "error") {
    return (
      <>
        <h1>{t("workspace.title")}</h1>
        <MessageBanner kind="error">
          <p>{t("workspace.loadError")}</p>
          <p>
            <button type="button" className="btn btn-secondary" onClick={() => void load()}>
              {t("common.retry")}
            </button>
          </p>
        </MessageBanner>
      </>
    );
  }

  const { runs, organisation } = state;
  const refusal = organisation?.run_refusal_reason ?? null;
  const refused = refusal !== null;
  // A hosted administrator sees run metadata only (#203): no link to a card, a run or a comparison.
  const membersOnly = refusal === "members_only";
  const canCompare = selected.length >= 2;
  const maxCompared = organisation?.comparison_max_profiles ?? MAX_COMPARED;
  const atMaximum = selected.length >= maxCompared;
  const accessEnd = organisation?.access_ends_at
    ? formatDate(organisation.access_ends_at, i18n.language)
    : null;

  const toggle = (id: string) =>
    setSelected((current) =>
      current.includes(id)
        ? current.filter((other) => other !== id)
        : current.length >= maxCompared
          ? current
          : [...current, id],
    );
  const compare = () => {
    if (canCompare) navigate(`/compare?runs=${selected.map(encodeURIComponent).join(",")}`);
  };
  const onDeleteDone = (outcome: DeleteOutcome) => {
    const removed = deleting;
    setDeleting(null);
    setNotice((current) => ({ outcome, key: (current?.key ?? 0) + 1 }));
    if (outcome.kind === "deleted" && removed) {
      // The row goes; nothing else in the list changes (the quota does not, #43).
      setSelected((current) => current.filter((id) => id !== removed.id));
      setState((current) =>
        current.kind === "ready"
          ? { ...current, runs: current.runs.filter((other) => other.id !== removed.id) }
          : current,
      );
    } else {
      void load(); // already gone: the list is read again
    }
  };

  const meta: string[] = [];
  if (organisation) {
    meta.push(organisation.name);
    meta.push(
      organisation.profiles_remaining === null
        ? t("workspace.quotaUnlimited")
        : organisation.profile_quota === null
          ? t("workspace.quotaRemaining", {
              remaining: formatNumber(organisation.profiles_remaining, i18n.language),
            })
          : t("workspace.quotaRemainingOf", {
              remaining: formatNumber(organisation.profiles_remaining, i18n.language),
              quota: formatNumber(organisation.profile_quota, i18n.language),
            }),
    );
    if (accessEnd) meta.push(t("workspace.accessUntil", { date: accessEnd }));
  }

  return (
    <>
      <div className="ph">
        <div>
          <h1>{t("workspace.title")}</h1>
          {meta.length > 0 ? <p className="meta">{meta.join(" · ")}</p> : null}
        </div>
        <div className="ph-actions">
          <div>
            {refused ? (
              <>
                <button
                  type="button"
                  className="btn btn-primary"
                  aria-disabled="true"
                  aria-describedby={refusalId}
                >
                  {t("workspace.newProfile")}
                </button>
                <p className="reason" id={refusalId}>
                  {t(`workspace.refusalShort.${refusal}`)}
                </p>
              </>
            ) : (
              <Link className="btn btn-primary" to="/profiles/new">
                {t("workspace.newProfile")}
              </Link>
            )}
          </div>
        </div>
      </div>

      {refused ? (
        <MessageBanner kind="note">
          <p>
            <span className="pfx">{t("workspace.notePrefix")}</span>{" "}
            {t(`workspace.refusalLong.${refusal}`, { date: accessEnd ?? "" })}
          </p>
        </MessageBanner>
      ) : null}

      {notice?.outcome.kind === "deleted" ? (
        <DeletionConfirmed profile={notice.outcome.profile} messageRef={noticeRef} />
      ) : null}
      {notice?.outcome.kind === "gone" ? (
        <div className="msg" role="status" tabIndex={-1} ref={noticeRef}>
          <p>{t("deletion.profile.gone")}</p>
        </div>
      ) : null}

      {runs.length === 0 ? (
        <section className="empty" aria-labelledby="empty-h">
          <h2 id="empty-h">{t("workspace.emptyTitle")}</h2>
          <p>{t("workspace.emptyIntro")}</p>
          <ol>
            <li>{t("workspace.emptyStep1")}</li>
            <li>{t("workspace.emptyStep2")}</li>
            <li>{t("workspace.emptyStep3")}</li>
          </ol>
          {refused ? null : (
            <Link className="btn btn-primary" to="/profiles/new">
              {t("workspace.startFirst")}
            </Link>
          )}
        </section>
      ) : (
        <>
          <h2 className="vh">{t("workspace.listHeading")}</h2>
          <div className="toolbar">
            <span aria-live="polite">{t("workspace.selected", { count: selected.length })}</span>
            <button
              type="button"
              className="btn btn-secondary"
              aria-disabled={canCompare ? undefined : "true"}
              aria-describedby={canCompare ? undefined : compareWhyId}
              onClick={compare}
            >
              {t("workspace.compare")}
            </button>
            {canCompare ? null : (
              <span className="meta" id={compareWhyId}>
                {t("workspace.compareWhy")}
              </span>
            )}
            {atMaximum ? (
              <span className="meta" role="status">
                {t("compare.maximumReached", { maximum: maxCompared })}
              </span>
            ) : null}
          </div>
          <table className="tbl">
            <caption className="vh">{t("workspace.caption")}</caption>
            <thead>
              <tr>
                <th scope="col" className="w-chk">
                  <span className="vh">{t("workspace.selectColumn")}</span>
                  {t("workspace.compareColumn")}
                </th>
                <th scope="col">{t("workspace.supplier")}</th>
                <th scope="col">{t("workspace.status")}</th>
                <th scope="col">{t("workspace.updated")}</th>
                {membersOnly ? null : (
                  <th scope="col">
                    <span className="vh">{t("workspace.actions")}</span>
                  </th>
                )}
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => (
                <RunRow
                  key={run.id}
                  run={run}
                  checked={selected.includes(run.id)}
                  open={run.id === openRun}
                  blocked={atMaximum}
                  membersOnly={membersOnly}
                  onToggle={() => toggle(run.id)}
                  onDelete={() => setDeleting(run)}
                />
              ))}
            </tbody>
          </table>
        </>
      )}
      {deleting ? (
        <DeleteProfileDialog
          run={deleting}
          organisationName={organisation?.name}
          onCancel={() => setDeleting(null)}
          onDone={onDeleteDone}
        />
      ) : null}
    </>
  );
}

function RunRow({
  run,
  checked,
  open,
  blocked,
  membersOnly,
  onToggle,
  onDelete,
}: {
  run: Run;
  checked: boolean;
  open: boolean;
  /** The configured maximum is reached: an unticked row cannot be ticked. */
  blocked: boolean;
  /** The user is a hosted administrator: profile content is for members only, nothing links to it. */
  membersOnly: boolean;
  onToggle: () => void;
  /** Opens the confirmation step to delete this profile (#43); not offered to a hosted administrator. */
  onDelete: () => void;
}) {
  const { t, i18n } = useTranslation();
  const whyId = useId();
  const name = run.supplier_name ?? t("workspace.nameHidden");
  const hasProfile = HAS_PROFILE.includes(run.status);
  const comparable = hasProfile && !membersOnly;
  // A run still going, or one that ended without a profile, opens its progress page; a profile its card.
  const target = hasProfile ? `/profiles/${run.id}` : `/profiles/${run.id}/run`;
  return (
    <tr className={checked || open ? "sel" : undefined}>
      <td data-label={t("workspace.compareColumn")}>
        <label className="chk">
          <input
            type="checkbox"
            checked={checked}
            disabled={!comparable || (blocked && !checked)}
            aria-describedby={comparable ? undefined : whyId}
            onChange={onToggle}
          />
          <span className="vh">{t("workspace.selectFor", { name })}</span>
        </label>
        {comparable ? null : (
          <span className="vh" id={whyId}>
            {t(membersOnly ? "workspace.membersOnly" : "workspace.noProfileYet")}
          </span>
        )}
      </td>
      <td className="name" data-label={t("workspace.supplier")}>
        {membersOnly ? (
          <span data-run-id={run.id}>{name}</span>
        ) : (
          <Link to={target} data-run-id={run.id} aria-current={open ? "true" : undefined}>
            {name}
          </Link>
        )}
      </td>
      <td data-label={t("workspace.status")}>{t(`workspace.statuses.${run.status}`)}</td>
      <td data-label={t("workspace.updated")}>{formatDate(lastUpdated(run), i18n.language)}</td>
      {membersOnly ? null : (
        <td data-label={t("workspace.actions")}>
          <button type="button" className="btn-text" onClick={onDelete}>
            {t("deletion.profile.action")}
            <span className="vh"> {t("deletion.profile.actionOf", { name })}</span>
          </button>
        </td>
      )}
    </tr>
  );
}
