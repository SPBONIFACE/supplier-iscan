// Invite a person into an organisation (#48; mock-ups 54-invitation-create-errors, -link-once).
import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useParams } from "react-router";
import { Button, FormField } from "../../components/ui";
import { type AdminOrganisationDetail, api, type CreatedInvitation } from "../../lib/api";
import { formatNumber } from "../../lib/format";
import { useTitle } from "../../lib/useTitle";
import { InvitationLink } from "./InvitationLink";
import { Crumb, EMAIL_PATTERN, hasNul, Loaded, organisationPath, useLoad } from "./shared";

export function InvitePage() {
  const { organisationId = "" } = useParams();
  const { t } = useTranslation();
  const read = useCallback(() => api.getAdminOrganisation(organisationId), [organisationId]);
  const { load, reload } = useLoad(read);
  useTitle(t("adminConsole.invite.title"));
  return (
    <Loaded load={load} reload={reload}>
      {(organisation) => <InviteForm organisation={organisation} reload={reload} />}
    </Loaded>
  );
}

function InviteForm({
  organisation,
  reload,
}: {
  organisation: AdminOrganisationDetail;
  reload: () => Promise<void>;
}) {
  const { t, i18n } = useTranslation();
  const [email, setEmail] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [created, setCreated] = useState<CreatedInvitation | null>(null);
  const sending = useRef(false);
  const field = useRef<HTMLInputElement>(null);
  const focusField = useRef(false);

  // The field takes the focus once it is marked invalid.
  useEffect(() => {
    if (error && focusField.current) {
      focusField.current = false;
      field.current?.focus();
    }
  }, [error]);

  if (created) {
    return <InvitationLink invitation={created} organisationName={organisation.name} />;
  }

  const refuse = (message: string) => {
    focusField.current = true;
    setError(message);
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (sending.current) return;
    setFailed(false);
    setError(null);
    const address = email.trim();
    if (!address) return refuse(t("adminConsole.invite.emailRequired"));
    if (!EMAIL_PATTERN.test(address) || hasNul(address))
      return refuse(t("adminConsole.invite.emailInvalid"));
    sending.current = true;
    setBusy(true);
    const result = await api.createInvitation(organisation.id, address);
    sending.current = false;
    setBusy(false);
    if (result.ok) setCreated(result.data);
    else if (result.kind === "conflict" && result.invitationReason) {
      refuse(t(`adminConsole.invite.${result.invitationReason}`));
      void reload(); // the seats and pending invitations of the note below may have changed
    } else if (result.kind === "validation") refuse(t("adminConsole.invite.emailInvalid"));
    else if (result.kind !== "unauthorized") setFailed(true);
  };

  const pending = organisation.invitations.filter((one) => one.status === "pending").length;
  const seats = t("adminConsole.of", {
    used: formatNumber(organisation.member_count, i18n.language),
    limit:
      organisation.seat_limit === null
        ? t("adminConsole.unlimited")
        : formatNumber(organisation.seat_limit, i18n.language),
  });
  const back = organisationPath(organisation.id);

  return (
    <>
      <div className="ph">
        <div>
          <Crumb to={back} label={organisation.name} />
          <h1>{t("adminConsole.invite.title")}</h1>
        </div>
      </div>
      {failed ? (
        <div className="msg" role="alert">
          <p>{t("adminConsole.invite.failed")}</p>
        </div>
      ) : null}
      <form className="form console" noValidate onSubmit={(event) => void submit(event)}>
        <FormField
          label={t("adminConsole.invite.email")}
          type="email"
          maxLength={320}
          autoComplete="off"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          error={error}
          inputRef={field}
        />
        {/* Always present, so that the error is announced when it appears. */}
        <p className="vh" role="alert">
          {error}
        </p>
        <p>
          {t("adminConsole.invite.note", {
            seats,
            pending: t("adminConsole.invite.pendingCount", { count: pending }),
          })}
        </p>
        <div className="form-actions">
          <Link className="btn btn-secondary" to={back}>
            {t("adminConsole.invite.cancel")}
          </Link>
          <Button type="submit" loading={busy} loadingLabel={t("adminConsole.invite.submitting")}>
            {t("adminConsole.invite.submit")}
          </Button>
        </div>
      </form>
    </>
  );
}
