// The console overview (#48; mock-ups 54-console-overview, 54-console-empty): the instance's figures
// for the month and one row per organisation. Never a supplier name or profile content.
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { type AdminOrganisation, type AdminOrganisationList, api } from "../../lib/api";
import { formatDate, formatEuro, formatMonth, formatNumber } from "../../lib/format";
import { useTitle } from "../../lib/useTitle";
import { badgeOf, errorsPath, Loaded, organisationPath, StatusBadge, useLoad } from "./shared";

const COLUMNS = ["name", "status", "members", "profiles", "ends", "cost", "errors"] as const;
type Column = (typeof COLUMNS)[number];
const NUMERIC: readonly Column[] = ["members", "profiles", "cost", "errors"];
type Sort = { column: Column; direction: "ascending" | "descending" };

const readList = () => api.listAdminOrganisations();

export function OrganisationsPage() {
  const { t } = useTranslation();
  const { load, reload } = useLoad(readList);
  useTitle(t("adminConsole.overview.title"));
  const create = (
    <Link className="btn btn-primary" to="/admin/organisations/new">
      {t("adminConsole.overview.create")}
    </Link>
  );
  return (
    <>
      <div className="ph">
        <div>
          <span className="micro eyebrow">{t("adminConsole.eyebrow")}</span>
          <h1>{t("adminConsole.overview.title")}</h1>
          <p className="prose">{t("adminConsole.overview.intro")}</p>
        </div>
        <div className="ph-actions">{create}</div>
      </div>
      <Loaded load={load} reload={reload}>
        {(data) =>
          data.organisations.length === 0 ? (
            <section className="sect">
              <h2>{t("adminConsole.overview.emptyTitle")}</h2>
              <p className="prose">{t("adminConsole.overview.emptyBody")}</p>
              <div className="form-actions">{create}</div>
            </section>
          ) : (
            <Overview data={data} />
          )
        }
      </Loaded>
    </>
  );
}

function Overview({ data }: { data: AdminOrganisationList }) {
  const { t, i18n } = useTranslation();
  const language = i18n.language;
  const { summary, organisations } = data;
  const month = formatMonth(new Date(), language);
  const spend = formatEuro(summary.llm_cost_month_eur, language);
  const pending = organisations.filter((one) => one.status === "pending_activation").length;
  return (
    <>
      <dl className="figures" aria-label={t("adminConsole.overview.summary")}>
        <div>
          <dt className="micro">{t("adminConsole.overview.spend", { month })}</dt>
          <dd>
            {summary.monthly_cap_eur === null
              ? t("adminConsole.overview.noCap", { spend })
              : t("adminConsole.overview.spendOf", {
                  spend,
                  cap: formatEuro(summary.monthly_cap_eur, language),
                })}
          </dd>
        </div>
        <div>
          <dt className="micro">{t("adminConsole.overview.runs", { month })}</dt>
          <dd>
            {t("adminConsole.overview.insufficient", {
              runs: formatNumber(summary.runs_month, language),
              count: summary.insufficient_sources_month,
            })}
          </dd>
        </div>
        <div>
          <dt className="micro">{t("adminConsole.overview.errors")}</dt>
          <dd>
            {summary.errors_7_days > 0 ? (
              <Link to={errorsPath()}>
                {t("adminConsole.errorCount", { count: summary.errors_7_days })}
              </Link>
            ) : (
              t("adminConsole.errorCount", { count: summary.errors_7_days })
            )}
          </dd>
        </div>
        <div>
          <dt className="micro">{t("adminConsole.overview.organisations")}</dt>
          <dd>
            {t("adminConsole.overview.pending", {
              total: formatNumber(organisations.length, language),
              count: pending,
            })}
          </dd>
        </div>
      </dl>
      <p className="meta">{t("adminConsole.errorsNote")}</p>
      <OrganisationTable organisations={organisations} month={month} />
    </>
  );
}

function OrganisationTable({
  organisations,
  month,
}: {
  organisations: AdminOrganisation[];
  month: string;
}) {
  const { t, i18n } = useTranslation();
  const language = i18n.language;
  const [sort, setSort] = useState<Sort>({ column: "name", direction: "ascending" });

  // No end date (not yet activated, or unlimited) sorts after every date.
  const keys: Record<Column, (one: AdminOrganisation) => string | number> = {
    name: (one) => one.name,
    status: (one) => t(`adminConsole.status.${badgeOf(one)}`),
    members: (one) => one.member_count,
    profiles: (one) => one.profiles_used,
    ends: (one) => (one.access_ends_at ? Date.parse(one.access_ends_at) : Number.MAX_SAFE_INTEGER),
    cost: (one) => Number(one.llm_cost_month_eur),
    errors: (one) => one.errors_7_days,
  };
  const compare = (a: AdminOrganisation, b: AdminOrganisation) => {
    const key = keys[sort.column];
    const x = key(a);
    const y = key(b);
    const order = typeof x === "string" ? x.localeCompare(String(y), language) : x - (y as number);
    const signed = sort.direction === "ascending" ? order : -order;
    return signed || a.name.localeCompare(b.name, language);
  };

  const ofLimit = (used: number, limit: number | null) =>
    t("adminConsole.of", {
      used: formatNumber(used, language),
      limit: limit === null ? t("adminConsole.unlimited") : formatNumber(limit, language),
    });
  const ends = (one: AdminOrganisation) => {
    if (one.access_ends_at) return formatDate(one.access_ends_at, language);
    return one.status === "pending_activation"
      ? t("adminConsole.fromActivation")
      : t("adminConsole.noEndDate");
  };

  const label = (column: Column) => t(`adminConsole.overview.columns.${column}`, { month });

  return (
    <section className="sect" aria-labelledby="all-h">
      <h2 id="all-h">{t("adminConsole.overview.all")}</h2>
      <div className="console-tw">
        <table className="tbl console-tbl">
          <caption className="vh">{t("adminConsole.overview.title")}</caption>
          <thead>
            <tr>
              {COLUMNS.map((column) => {
                const sorted = sort.column === column ? sort.direction : undefined;
                return (
                  <th
                    key={column}
                    scope="col"
                    aria-sort={sorted}
                    className={NUMERIC.includes(column) ? "num" : undefined}
                  >
                    <button
                      type="button"
                      className="sort"
                      onClick={() =>
                        setSort({
                          column,
                          direction: sorted === "ascending" ? "descending" : "ascending",
                        })
                      }
                    >
                      {label(column)}
                      {sorted ? (
                        <span aria-hidden="true">{sorted === "ascending" ? " ↑" : " ↓"}</span>
                      ) : null}
                    </button>
                    {/* Below 760px the header row is hidden: no control there, the name only. */}
                    <span className="sort-label">{label(column)}</span>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {[...organisations].sort(compare).map((one) => (
              <tr key={one.id}>
                <td className="name anywhere" data-label={label("name")}>
                  <Link to={organisationPath(one.id)}>{one.name}</Link>
                </td>
                <td data-label={label("status")}>
                  <StatusBadge organisation={one} />
                </td>
                <td className="num" data-label={label("members")}>
                  {ofLimit(one.member_count, one.seat_limit)}
                </td>
                <td className="num" data-label={label("profiles")}>
                  {ofLimit(one.profiles_used, one.profile_quota)}
                </td>
                <td data-label={label("ends")}>{ends(one)}</td>
                <td className="num" data-label={label("cost")}>
                  {formatEuro(one.llm_cost_month_eur, language)}
                </td>
                <td className="num" data-label={label("errors")}>
                  {one.errors_7_days > 0 ? (
                    <Link to={errorsPath(one.id)}>
                      {formatNumber(one.errors_7_days, language)}{" "}
                      <span className="vh">
                        {t("adminConsole.errorsOf", {
                          count: one.errors_7_days,
                          name: one.name,
                        })}
                      </span>
                    </Link>
                  ) : (
                    formatNumber(one.errors_7_days, language)
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
