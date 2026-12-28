// The runs in error (#48; mock-up 54-errors): failed in the last 7 days, and paused now. Codes and
// identifiers only; the reason is a fixed sentence per code.
import { Fragment, useCallback, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router";
import { Button } from "../../components/ui";
import { api, type RunError } from "../../lib/api";
import { formatDateTime, formatNumber } from "../../lib/format";
import { useTitle } from "../../lib/useTitle";
import { errorsPath, ListStatus, LoadFailure, Skeleton, useListing } from "./shared";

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
  const { listing, reload, started } = useListing(read);
  const results = useRef<HTMLElement>(null);
  const nextPage = (after: string) => {
    const next = new URLSearchParams(params);
    next.set("cursor", after);
    setParams(next);
    results.current?.focus();
  };
  const name = listing.kind === "ready" ? listing.data.organisation_name : null;
  const unapproved = listing.kind === "ready" ? listing.data.unapproved_paused : 0;
  const status = (): string => {
    if (listing.kind === "loading") return t("common.loading");
    if (listing.kind !== "ready") return "";
    if (listing.data.total === 0) return t("adminConsole.errorsList.empty");
    return t("adminConsole.errorsList.shown", {
      shown: formatNumber(listing.data.errors.length, i18n.language),
      total: formatNumber(listing.data.total, i18n.language),
      count: listing.data.total,
    });
  };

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
      <div role="status">
        {unapproved > 0 ? (
          <div className="msg">
            <p>
              <strong>{t("adminConsole.errorsList.unapproved", { count: unapproved })}</strong>
            </p>
            <p>{t("adminConsole.errorsList.unapprovedHelp")}</p>
            <p>
              <Link to="/admin/provider-settings">{t("nav.providerSettings")}</Link>
            </p>
          </div>
        ) : null}
      </div>
      <section className="sect" aria-labelledby="errors-h" ref={results} tabIndex={-1}>
        <h2 id="errors-h">{t("adminConsole.errorsList.heading")}</h2>
        {listing.kind === "loading" ? <Skeleton /> : null}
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
        {listing.kind === "ready" && listing.data.total > 0 ? (
          <ErrorTable errors={listing.data.errors} />
        ) : null}
        <ListStatus text={started ? status() : ""}>
          {listing.kind === "ready" && listing.data.next_cursor ? (
            <Button
              variant="secondary"
              onClick={() => nextPage(listing.data.next_cursor as string)}
            >
              {t("adminConsole.nextPage")}
            </Button>
          ) : null}
        </ListStatus>
      </section>
    </>
  );
}

/** A code that does not fit its line wraps after an underscore, never inside a word. */
function Code({ value }: { value: string }) {
  return (
    <span>
      {value.split("_").map((part, index) => (
        <Fragment key={index}>
          {index ? "_" : null}
          {index ? <wbr /> : null}
          {part}
        </Fragment>
      ))}
    </span>
  );
}

function ErrorTable({ errors }: { errors: RunError[] }) {
  const { t, i18n } = useTranslation();
  const language = i18n.language;
  const label = (column: (typeof COLUMNS)[number]) =>
    t(`adminConsole.errorsList.columns.${column}`);
  const notRecorded = t("adminConsole.errorsList.notRecorded");
  return (
    <div className="console-tw">
      <table className="tbl console-tbl console-errors console-wide">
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
              <td className="anywhere mono console-run" data-label={label("run")}>
                {error.run_id}
              </td>
              <td className="anywhere" data-label={label("provider")}>
                {error.provider ?? "—"}
              </td>
              <td className="anywhere mono" data-label={label("config")}>
                {error.config_id ?? "—"}
              </td>
              <td className="code mono" data-label={label("code")}>
                {error.code ? <Code value={error.code} /> : notRecorded}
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
