// Extend an organisation's access (#48; mock-up 54-extend-access-error). The chosen date is the last
// day of access: the stored end is 23:59:59 UTC of that date. Shortening is not offered.
import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate, useParams } from "react-router";
import { Button, FormField } from "../../components/ui";
import { type AdminOrganisationDetail, api } from "../../lib/api";
import { formatDate } from "../../lib/format";
import { useTitle } from "../../lib/useTitle";
import { Crumb, Loaded, organisationPath, useLoad } from "./shared";

const utcDate = (value: Date): string => value.toISOString().slice(0, 10);
const nextDay = (day: string): string => {
  const date = new Date(`${day}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + 1);
  return utcDate(date);
};

export function ExtendAccessPage() {
  const { organisationId = "" } = useParams();
  const { t } = useTranslation();
  const read = useCallback(() => api.getAdminOrganisation(organisationId), [organisationId]);
  const { load, reload } = useLoad(read);
  useTitle(t("adminConsole.extend.title"));
  return (
    <Loaded load={load} reload={reload}>
      {(organisation) => <ExtendForm organisation={organisation} reload={reload} />}
    </Loaded>
  );
}

type Problem = "required" | "afterEnd" | "past";

function ExtendForm({
  organisation,
  reload,
}: {
  organisation: AdminOrganisationDetail;
  reload: () => Promise<void>;
}) {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const [date, setDate] = useState("");
  const [problem, setProblem] = useState<Problem | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const sending = useRef(false);
  const field = useRef<HTMLInputElement>(null);
  const focusField = useRef(false);
  const back = organisationPath(organisation.id);

  useEffect(() => {
    if (problem && focusField.current) {
      focusField.current = false;
      field.current?.focus();
    }
  }, [problem]);

  const header = (current: string | null) => (
    <div className="ph">
      <div>
        <Crumb to={back} label={organisation.name} />
        <h1>{t("adminConsole.extend.title")}</h1>
        <p className="prose">{current}</p>
      </div>
    </div>
  );

  // Without an end date (unlimited, or not yet activated) a date would restrict the access.
  if (!organisation.access_ends_at) {
    return (
      <>
        {header(null)}
        <p>{t("adminConsole.extend.noEnd")}</p>
      </>
    );
  }
  const end = utcDate(new Date(organisation.access_ends_at));
  const endShown = formatDate(organisation.access_ends_at, i18n.language);
  const today = utcDate(new Date());
  const earliest = nextDay(end) > today ? nextDay(end) : today;

  const refuse = (found: Problem) => {
    focusField.current = true;
    setProblem(found);
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (sending.current) return;
    setFailed(false);
    setProblem(null);
    if (!date) return refuse("required");
    if (date <= end) return refuse("afterEnd");
    if (date < today) return refuse("past");
    sending.current = true;
    setBusy(true);
    const stored = `${date}T23:59:59Z`;
    const result = await api.extendOrganisationAccess(organisation.id, stored);
    sending.current = false;
    setBusy(false);
    if (result.ok) navigate(back, { state: { extendedTo: stored } });
    else if (result.kind === "validation") {
      // Extended meanwhile, to this date or later: show the end as it is now.
      await reload();
      refuse("afterEnd");
    } else if (result.kind !== "unauthorized") setFailed(true);
  };

  const error = problem ? t(`adminConsole.extend.${problem}`, { date: endShown }) : null;

  return (
    <>
      {header(t("adminConsole.extend.current", { date: endShown }))}
      {failed ? (
        <div className="msg" role="alert">
          <p>{t("adminConsole.extend.failed")}</p>
        </div>
      ) : null}
      <form className="form console" noValidate onSubmit={(event) => void submit(event)}>
        <FormField
          label={t("adminConsole.extend.label")}
          type="date"
          min={earliest}
          value={date}
          onChange={(event) => setDate(event.target.value)}
          error={error}
          help={t("adminConsole.extend.help")}
          inputRef={field}
        />
        <p className="vh" role="alert">
          {error}
        </p>
        <div className="form-actions">
          <Link className="btn btn-secondary" to={back}>
            {t("adminConsole.extend.cancel")}
          </Link>
          <Button type="submit" loading={busy} loadingLabel={t("adminConsole.extend.submitting")}>
            {t("adminConsole.extend.submit")}
          </Button>
        </div>
      </form>
    </>
  );
}
