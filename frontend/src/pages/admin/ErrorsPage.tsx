// The runs in error (#48; mock-up 54-errors): failed in the last 7 days, and paused now. Codes and
// identifiers only; the reason is a fixed sentence per code.
import { useCallback, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router";
import { LoadingIndicator } from "../../components/ui";
import { api, type RunError } from "../../lib/api";
import { formatDateTime, formatNumber } from "../../lib/format";
import { useTitle } from "../../lib/useTitle";
import { errorsPath, LoadFailure, Pages, useListing } from "./shared";

const COLUMNS = ["time", "organisation", "run", "provider", "config", "code", "reason"] as const;

export function ErrorsPage() {
  const { t, i18n } = useTranslation();
  const [params, setParams] = useSearchParams();
  const organisation = params.get("organisation") ?? "";
  const cursor = params.get("cursor") ?? "";
  useTitle(t("adminConsole.errorsList.title"));
  const read = useCallback(
    () =>
      api.listRunErrors({
        ...(organisation ? { organisation_id: organisation } : {}),
        ...(cursor ? { cursor } : {}),
      }),
    [organisation, cursor],
  );
  const { listing, reload } = useListing(read);
  const results = useRef<HTMLElement>(null);
  const nextPage = (after: string) => {
    const next = new URLSearchParams(params);
    next.set("cursor", after);
    setParams(next);
    results.current?.focus();
  };
  const name = listing.kind === "ready" ? listing.data.organisation_name : null;

  return (
    <>
      <div className="ph">
        <div>
          <span className="micro eyebrow">{t("adminConsole.eyebrow")}</span>
          <h1>{t("adminConsole.errorsList.title")}</h1>
          <p className="prose">{t("adminConsole.errorsList.intro")}</p>
        </div>
      </div>
      {organisation ? (
        <p className="anywhere">
          {name ? `${t("adminConsole.errorsList.filtered", { name })} ` : null}
          <Link to={errorsPath()}>{t("adminConsole.errorsList.all")}</Link>
        </p>
      ) : null}
      {listing.kind === "ready" && listing.data.unapproved_paused > 0 ? (
        <div className="msg" role="status">
          <p>
            <strong>
              {t("adminConsole.errorsList.unapproved", {
                count: listing.data.unapproved_paused,
              })}
            </strong>
          </p>
          <p>{t("adminConsole.errorsList.unapprovedHelp")}</p>
        </div>
      ) : null}
      <section className="sect" aria-labelledby="errors-h" ref={results} tabIndex={-1}>
        <h2 id="errors-h">{t("adminConsole.errorsList.heading")}</h2>
        {listing.kind === "loading" ? <LoadingIndicator /> : null}
        {listing.kind === "error" ? (
          <LoadFailure message={t("adminConsole.loadError")} retry={() => void reload()} />
        ) : null}
        {listing.kind === "invalid" ? (
          <div className="msg" role="alert">
            <p>
              {t("adminConsole.errorsList.refused")}{" "}
              <Link to={errorsPath()}>{t("adminConsole.errorsList.all")}</Link>
            </p>
          </div>
        ) : null}
        {listing.kind === "ready" ? (
          listing.data.total === 0 ? (
            <p role="status">{t("adminConsole.errorsList.empty")}</p>
          ) : (
            <>
              <ErrorTable errors={listing.data.errors} />
              <Pages
                summary={t("adminConsole.errorsList.shown", {
                  shown: formatNumber(listing.data.errors.length, i18n.language),
                  total: formatNumber(listing.data.total, i18n.language),
                  count: listing.data.total,
                })}
                onNext={
                  listing.data.next_cursor
                    ? () => nextPage(listing.data.next_cursor as string)
                    : null
                }
              />
            </>
          )
        ) : null}
      </section>
    </>
  );
}

function ErrorTable({ errors }: { errors: RunError[] }) {
  const { t, i18n } = useTranslation();
  const language = i18n.language;
  const label = (column: (typeof COLUMNS)[number]) =>
    t(`adminConsole.errorsList.columns.${column}`);
  const notRecorded = t("adminConsole.errorsList.notRecorded");
  return (
    <div className="tw">
      <table className="tbl console-tbl">
        <caption className="vh">{t("adminConsole.errorsList.heading")}</caption>
        <thead>
          <tr>
            {COLUMNS.map((column) => (
              <th key={column} scope="col">
                {label(column)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {errors.map((error) => (
            <tr key={error.run_id}>
              <td data-label={label("time")}>
                {error.time ? formatDateTime(error.time, language) : notRecorded}
              </td>
              <td className="anywhere" data-label={label("organisation")}>
                {error.organisation_name}
              </td>
              <td className="anywhere mono run" data-label={label("run")}>
                {error.run_id}
              </td>
              <td className="anywhere" data-label={label("provider")}>
                {error.provider ?? "—"}
              </td>
              <td className="anywhere mono" data-label={label("config")}>
                {error.config_id ?? "—"}
              </td>
              <td className="code mono" data-label={label("code")}>
                {error.code ?? notRecorded}
              </td>
              <td data-label={label("reason")}>
                {error.code ? t(`adminConsole.errorsList.reason.${error.code}`) : notRecorded}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
