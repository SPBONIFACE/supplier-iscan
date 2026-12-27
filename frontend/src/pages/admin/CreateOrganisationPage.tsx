// Create an organisation and its first invitation (#48; mock-up 54-org-create-errors). After any
// refusal nothing was created and what was typed stays.
import { type FormEvent, type RefObject, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router";
import { Button, FormField } from "../../components/ui";
import { api, type CreatedInvitation } from "../../lib/api";
import { useTitle } from "../../lib/useTitle";
import { InvitationLink } from "./InvitationLink";
import { Crumb, EMAIL_PATTERN, hasNul, organisationPath } from "./shared";

const FIELDS = ["name", "email", "seats", "quota", "period"] as const;
type Field = (typeof FIELDS)[number];
type Errors = Partial<Record<Field, string>>;

// Technical bounds of the API, not product terms.
const MAXIMUM: Record<"seats" | "quota" | "period", number> = {
  seats: 2147483647,
  quota: 2147483647,
  period: 36500,
};

const EMPTY: Record<Field, string> = { name: "", email: "", seats: "", quota: "", period: "" };

export function CreateOrganisationPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [values, setValues] = useState(EMPTY);
  const [errors, setErrors] = useState<Errors>({});
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [created, setCreated] = useState<{ name: string; invitation: CreatedInvitation } | null>(
    null,
  );
  const sending = useRef(false);
  const summary = useRef<HTMLDivElement>(null);
  const focusSummary = useRef(false);
  const refs: Record<Field, RefObject<HTMLInputElement | null>> = {
    name: useRef<HTMLInputElement>(null),
    email: useRef<HTMLInputElement>(null),
    seats: useRef<HTMLInputElement>(null),
    quota: useRef<HTMLInputElement>(null),
    period: useRef<HTMLInputElement>(null),
  };
  useTitle(t("adminConsole.create.title"));

  useEffect(() => {
    if (focusSummary.current && Object.keys(errors).length > 0) {
      focusSummary.current = false;
      summary.current?.focus();
    }
  }, [errors]);

  if (created) {
    return <InvitationLink invitation={created.invitation} organisationName={created.name} />;
  }

  const refuse = (found: Errors) => {
    focusSummary.current = true;
    setErrors(found);
  };

  const check = (): Errors => {
    const found: Errors = {};
    if (!values.name.trim()) found.name = t("adminConsole.create.nameRequired");
    else if (hasNul(values.name)) found.name = t("adminConsole.create.nameInvalid");
    const email = values.email.trim();
    if (!email) found.email = t("adminConsole.invite.emailRequired");
    else if (!EMAIL_PATTERN.test(email) || hasNul(email))
      found.email = t("adminConsole.invite.emailInvalid");
    for (const field of ["seats", "quota", "period"] as const) {
      const text = values[field].trim();
      if (!text) continue;
      const number = Number(text);
      if (!/^\d+$/.test(text) || number < 1 || number > MAXIMUM[field]) {
        found[field] = t(
          field === "period" ? "adminConsole.create.periodLimit" : "adminConsole.create.limit",
        );
      }
    }
    return found;
  };

  const limit = (text: string) => (text.trim() ? Number(text.trim()) : null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (sending.current) return;
    setFailed(false);
    const found = check();
    if (Object.keys(found).length > 0) {
      refuse(found);
      return;
    }
    setErrors({});
    sending.current = true;
    setBusy(true);
    const result = await api.createOrganisation({
      name: values.name.trim(),
      invitation_email: values.email.trim(),
      seat_limit: limit(values.seats),
      profile_quota: limit(values.quota),
      access_period_days: limit(values.period),
    });
    sending.current = false;
    setBusy(false);
    if (result.ok) {
      const { invitation, id, name } = result.data;
      if (invitation) setCreated({ name, invitation });
      else navigate(organisationPath(id));
    } else if (result.kind === "conflict" && result.invitationReason === "email_has_account") {
      refuse({ email: t("adminConsole.invite.email_has_account") });
    } else if (result.kind === "validation") {
      const refused: Errors = {};
      for (const { field } of result.errors) {
        // The form refuses an empty, over-long or NUL name itself: what is left is a name in use.
        if (field === "name") refused.name = t("adminConsole.create.nameTaken");
        if (field === "invitation_email") refused.email = t("adminConsole.invite.emailInvalid");
      }
      if (Object.keys(refused).length > 0) refuse(refused);
      else setFailed(true);
    } else if (result.kind !== "unauthorized") {
      setFailed(true);
    }
  };

  const invalid = FIELDS.filter((field) => errors[field]);
  const input = (field: Field) => ({
    value: values[field],
    onChange: (event: { target: { value: string } }) =>
      setValues({ ...values, [field]: event.target.value }),
    error: errors[field],
    inputRef: refs[field],
    autoComplete: "off",
  });
  const labels: Record<Field, string> = {
    name: t("adminConsole.create.name"),
    email: t("adminConsole.create.email"),
    seats: t("adminConsole.create.seats"),
    quota: t("adminConsole.create.quota"),
    period: t("adminConsole.create.period"),
  };

  return (
    <>
      <div className="ph">
        <div>
          <Crumb to="/admin" label={t("adminConsole.crumb")} />
          <h1>{t("adminConsole.create.title")}</h1>
          <p className="prose">{t("adminConsole.create.intro")}</p>
        </div>
      </div>
      {invalid.length > 0 ? (
        <div className="msg" role="alert" tabIndex={-1} ref={summary}>
          <strong>{t("adminConsole.create.summary", { count: invalid.length })}</strong>
          <ul>
            {invalid.map((field) => (
              <li key={field}>
                <button
                  type="button"
                  className="btn btn-text"
                  onClick={() => refs[field].current?.focus()}
                >
                  {labels[field]}
                </button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {failed ? (
        <div className="msg" role="alert">
          <p>{t("adminConsole.create.failed")}</p>
        </div>
      ) : null}
      <form className="form console" noValidate onSubmit={(event) => void submit(event)}>
        <FormField label={labels.name} maxLength={200} {...input("name")} />
        <FormField label={labels.email} type="email" maxLength={320} {...input("email")} />
        <div className="grid2">
          <FormField
            label={labels.seats}
            inputMode="numeric"
            help={t("adminConsole.create.emptyUnlimited")}
            {...input("seats")}
          />
          <FormField
            label={labels.quota}
            inputMode="numeric"
            help={t("adminConsole.create.emptyUnlimited")}
            {...input("quota")}
          />
          <FormField
            label={labels.period}
            inputMode="numeric"
            help={t("adminConsole.create.periodHelp")}
            {...input("period")}
          />
        </div>
        <div className="form-actions">
          <Link className="btn btn-secondary" to="/admin">
            {t("adminConsole.create.cancel")}
          </Link>
          <Button type="submit" loading={busy} loadingLabel={t("adminConsole.create.submitting")}>
            {t("adminConsole.create.submit")}
          </Button>
        </div>
      </form>
    </>
  );
}
