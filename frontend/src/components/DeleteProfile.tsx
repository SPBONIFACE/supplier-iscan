// Delete a profile (#43; mock-ups 07-delete-profile-confirm, 07-delete-profile-done): the confirmation
// step names the supplier and the run date; the workspace then says "Deletion confirmed" with the time.
import { type Ref, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, type Run } from "../lib/api";
import { formatDate, formatDateTime } from "../lib/format";
import { ConfirmDialog } from "./ConfirmDialog";
import { Button } from "./ui";

/** What the workspace shows after a deletion: the supplier's name and when it was confirmed. */
export type DeletedProfile = { name: string; at: string };

/** The outcome the caller acts on: deleted, or already gone (404: deleted elsewhere, or not ours). */
export type DeleteOutcome = { kind: "deleted"; profile: DeletedProfile } | { kind: "gone" };

export function DeleteProfileDialog({
  run,
  organisationName,
  onCancel,
  onDone,
}: {
  run: Run;
  organisationName?: string | null;
  onCancel: () => void;
  onDone: (outcome: DeleteOutcome) => void;
}) {
  const { t, i18n } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const name = run.supplier_name ?? t("workspace.nameHidden");
  const runDate = formatDate(run.started_at ?? run.created_at, i18n.language);

  const confirm = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    const result = await api.deleteRun(run.id);
    setBusy(false);
    if (result.ok) {
      // The 204 carries no time: the time shown is when the deletion was confirmed to this screen.
      onDone({ kind: "deleted", profile: { name, at: new Date().toISOString() } });
      return;
    }
    if (result.kind === "unauthorized") return; // the app sends the member to sign in
    if (result.kind === "not_found") {
      onDone({ kind: "gone" });
      return;
    }
    setError(
      result.kind === "refused" ? t("deletion.profile.refused") : t("deletion.profile.error"),
    );
  };

  return (
    <ConfirmDialog title={t("deletion.profile.title")} onCancel={onCancel} busy={busy}>
      {({ cancel }) => (
        <>
          <p className="prose">
            <strong>{name}</strong> {t("deletion.profile.runOf", { date: runDate })}
          </p>
          <p className="prose">
            {organisationName
              ? t("deletion.profile.body", { organisation: organisationName })
              : t("deletion.profile.bodyNoOrganisation")}
          </p>
          {error ? (
            <div className="msg" role="alert">
              <p>{error}</p>
            </div>
          ) : null}
          <div className="form-actions">
            <Button variant="secondary" onClick={cancel} disabled={busy}>
              {t("deletion.profile.cancel")}
            </Button>
            <Button
              loading={busy}
              loadingLabel={t("deletion.profile.deleting")}
              onClick={() => void confirm()}
            >
              {t("deletion.profile.confirm")}
            </Button>
          </div>
        </>
      )}
    </ConfirmDialog>
  );
}

/** "Deletion confirmed." with what was deleted and when (a status message the screen focuses). */
export function DeletionConfirmed({
  profile,
  messageRef,
}: {
  profile: DeletedProfile;
  messageRef?: Ref<HTMLDivElement>;
}) {
  const { t, i18n } = useTranslation();
  return (
    <div className="msg" role="status" tabIndex={-1} ref={messageRef}>
      <p>
        <strong>{t("deletion.profile.doneLead")}</strong>{" "}
        {t("deletion.profile.done", {
          name: profile.name,
          date: formatDateTime(profile.at, i18n.language),
        })}
      </p>
    </div>
  );
}
