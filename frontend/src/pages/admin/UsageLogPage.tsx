// The usage log (#48; mock-ups 54-usage-log, 54-usage-log-empty): runs, logins, failed logins and
// changes of the provider settings, with no supplier content. Organisation, kind, dates and page are in the URL; the email typed in
// the filter is kept in memory only, and sent in the body of the search.
import {
  type FormEvent,
  startTransition,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "react-router";
import { Button } from "../../components/ui";
import { api, type UsageEvent, type UsageEventSearch } from "../../lib/api";
import { formatDateTime, formatEuro, formatNumber } from "../../lib/format";
import { useTitle } from "../../lib/useTitle";
import { ListStatus, LoadFailure, Skeleton, useListing, useLoad } from "./shared";

const KINDS = ["run", "login", "login_failed", "provider_settings_changed"] as const;
const COLUMNS = ["time", "organisation", "user", "kind", "detail"] as const;
const FIELDS = ["organisation_id", "email", "kind", "from", "to"] as const;
type Field = (typeof FIELDS)[number];
type Filters = { organisation: string; kind: string; from: string; to: string };

const readOrganisations = () => api.listAdminOrganisations();

export function UsageLogPage() {
  const { t, i18n } = useTranslation();
  const [params, setParams] = useSearchParams();
  const [email, setEmail] = useState("");
  // Bumped by "Clear filters", which must also empty what was typed and not applied.
  const [cleared, setCleared] = useState(0);
  const organisation = params.get("organisation") ?? "";
  const kind = params.get("kind") ?? "";
  const from = params.get("from") ?? "";
  const to = params.get("to") ?? "";
  // With an email filter the page is kept in memory only, with the filters it belongs to: a reload
  // loses the email, and must then not keep a page of the filtered list.
  const filters = JSON.stringify([organisation, kind, from, to, email]);
  const [page, setPage] = useState<{ filters: string; cursor: string } | null>(null);
  const urlCursor = params.get("cursor");
  const cursor = email ? (page?.filters === filters ? page.cursor : "") : (urlCursor ?? "");
  // Back or forward to an entry with a page in its URL, while an email is applied.
  useEffect(() => {
    if (!email || urlCursor === null) return;
    const next = new URLSearchParams(params);
    next.delete("cursor");
    setParams(next, { replace: true });
  }, [email, urlCursor, params, setParams]);
  useTitle(t("adminConsole.usageLog.title"));

  const read = useCallback(() => {
    // Values from the URL go as they are: the server says which one it refuses.
    const body: UsageEventSearch = {};
    if (organisation) body.organisation_id = organisation;
    if (email) body.email = email;
    if (kind) body.kind = kind as UsageEventSearch["kind"];
    if (from) body.from = from;
    if (to) body.to = to;
    if (cursor) body.cursor = cursor;
    return api.searchUsageEvents(body);
  }, [organisation, email, kind, from, to, cursor]);
  const { listing, reload, started } = useListing(read);
  const results = useRef<HTMLDivElement>(null);

  // The email, the page and the URL change in one render (the router navigates in a transition):
  // one request, never the new filters with the old page.
  const apply = (filters: Filters, typed: string) => {
    const next = new URLSearchParams();
    for (const [name, value] of Object.entries(filters)) if (value) next.set(name, value);
    const current = new URLSearchParams(params);
    current.delete("cursor");
    const sameFilters = next.toString() === current.toString();
    const sameEmail = typed === email;
    if (sameFilters && sameEmail && !cursor) {
      void reload();
      return;
    }
    startTransition(() => {
      setEmail(typed);
      setPage(null);
      // A new history entry for a change the URL shows; an email alone adds none.
      if (!sameFilters) setParams(next);
      else if (urlCursor !== null) setParams(next, { replace: !sameEmail });
    });
  };
  const clear = () => {
    startTransition(() => {
      setEmail("");
      setPage(null);
      setCleared((count) => count + 1);
      if (params.toString()) setParams(new URLSearchParams());
    });
  };
  const nextPage = (after: string) => {
    if (email) setPage({ filters, cursor: after });
    else {
      const next = new URLSearchParams(params);
      next.set("cursor", after);
      setParams(next);
    }
    results.current?.focus();
  };
  const refused = listing.kind === "invalid" ? listing.fields : [];
  const status = (): string => {
    if (listing.kind === "loading") return t("common.loading");
    if (listing.kind !== "ready") return "";
    if (listing.data.total === 0) return t("adminConsole.usageLog.empty");
    return t("adminConsole.usageLog.shown", {
      shown: formatNumber(listing.data.events.length, i18n.language),
      total: formatNumber(listing.data.total, i18n.language),
      count: listing.data.total,
    });
  };

  return (
    <>
      <div className="ph">
        <div>
          <span className="micro eyebrow">{t("adminConsole.eyebrow")}</span>
          <h1>{t("adminConsole.usageLog.title")}</h1>
          <p className="prose">{t("adminConsole.usageLog.intro")}</p>
        </div>
      </div>
      <FilterForm
        key={cleared}
        applied={{ organisation, kind, from, to }}
        email={email}
        refused={refused}
        onApply={apply}
        onClear={clear}
      />
      <div ref={results} tabIndex={-1}>
        {listing.kind === "loading" ? <Skeleton /> : null}
        {listing.kind === "error" ? (
          <LoadFailure message={t("adminConsole.loadError")} retry={() => void reload()} />
        ) : null}
        {listing.kind === "invalid" ? (
          <div className="msg" role="alert">
            <p>
              {t(
                refused.includes("cursor")
                  ? "adminConsole.usageLog.badPage"
                  : "adminConsole.usageLog.refused",
              )}
            </p>
          </div>
        ) : null}
        {listing.kind === "ready" && listing.data.total > 0 ? (
          <EventTable events={listing.data.events} />
        ) : null}
        <ListStatus text={started ? status() : ""}>
          {listing.kind === "ready" && listing.data.total === 0 ? (
            <Button variant="text" onClick={clear}>
              {t("adminConsole.usageLog.clear")}
            </Button>
          ) : null}
          {listing.kind === "ready" && listing.data.next_cursor ? (
            <Button
              variant="secondary"
              onClick={() => nextPage(listing.data.next_cursor as string)}
            >
              {t("adminConsole.nextPage")}
            </Button>
          ) : null}
        </ListStatus>
      </div>
    </>
  );
}

function FilterForm({
  applied,
  email,
  refused,
  onApply,
  onClear,
}: {
  applied: Filters;
  email: string;
  refused: string[];
  onApply: (filters: Filters, email: string) => void;
  onClear: () => void;
}) {
  const { t } = useTranslation();
  const id = useId();
  const { load, reload } = useLoad(readOrganisations);
  const [draft, setDraft] = useState(applied);
  const [typed, setTyped] = useState(email);
  const { organisation, kind, from, to } = applied;
  // Back, forward and reload restore the fields from the URL.
  useEffect(() => {
    setDraft({ organisation, kind, from, to });
  }, [organisation, kind, from, to]);

  const change = (name: keyof Filters) => (event: { target: { value: string } }) =>
    setDraft((now) => ({ ...now, [name]: event.target.value }));
  const submit = (event: FormEvent) => {
    event.preventDefault();
    onApply(draft, typed);
  };

  const field = (name: Field) => {
    const invalid = refused.includes(name);
    return {
      wrap: invalid ? "fld err" : "fld",
      control: {
        id: `${id}-${name}`,
        "aria-invalid": invalid ? (true as const) : undefined,
        "aria-describedby": invalid ? `${id}-${name}-error` : undefined,
      },
      message: invalid ? (
        <span className="errmsg" id={`${id}-${name}-error`}>
          {t(`adminConsole.usageLog.invalid.${name}`)}
        </span>
      ) : null,
    };
  };
  const label = (name: Field) => (
    <label htmlFor={`${id}-${name}`}>{t(`adminConsole.usageLog.filters.${name}`)}</label>
  );
  const byOrganisation = field("organisation_id");
  const byEmail = field("email");
  const byKind = field("kind");
  const byFrom = field("from");
  const byTo = field("to");

  return (
    <>
      {load.kind === "error" ? (
        <LoadFailure
          message={t("adminConsole.usageLog.organisationsError")}
          retry={() => void reload()}
        />
      ) : null}
      {/* biome-ignore lint/a11y/useSemanticElements: <search> is not yet known to every tool */}
      <form
        className="filters"
        role="search"
        aria-label={t("adminConsole.usageLog.filterLabel")}
        noValidate
        onSubmit={submit}
      >
        <div className={byOrganisation.wrap}>
          {label("organisation_id")}
          <select
            {...byOrganisation.control}
            value={draft.organisation}
            onChange={change("organisation")}
          >
            <option value="">{t("adminConsole.usageLog.allOrganisations")}</option>
            {load.kind === "ready" ? (
              load.data.organisations.map((one) => (
                <option key={one.id} value={one.id}>
                  {one.name}
                </option>
              ))
            ) : draft.organisation ? (
              <option value={draft.organisation}>{draft.organisation}</option>
            ) : null}
          </select>
          {byOrganisation.message}
        </div>
        <div className={byEmail.wrap}>
          {label("email")}
          <input
            {...byEmail.control}
            type="text"
            inputMode="email"
            autoComplete="off"
            maxLength={320}
            placeholder={t("adminConsole.usageLog.emailContains")}
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
          />
          {byEmail.message}
        </div>
        <div className={byKind.wrap}>
          {label("kind")}
          <select {...byKind.control} value={draft.kind} onChange={change("kind")}>
            <option value="">{t("adminConsole.usageLog.allKinds")}</option>
            {KINDS.map((one) => (
              <option key={one} value={one}>
                {t(`adminConsole.usageLog.kinds.${one}`)}
              </option>
            ))}
          </select>
          {byKind.message}
        </div>
        <div className={byFrom.wrap}>
          {label("from")}
          <input {...byFrom.control} type="date" value={draft.from} onChange={change("from")} />
          {byFrom.message}
        </div>
        <div className={byTo.wrap}>
          {label("to")}
          <input {...byTo.control} type="date" value={draft.to} onChange={change("to")} />
          {byTo.message}
        </div>
        <div className="filters-actions">
          <Button type="submit" variant="secondary">
            {t("adminConsole.usageLog.apply")}
          </Button>
          <Button variant="text" onClick={onClear}>
            {t("adminConsole.usageLog.clear")}
          </Button>
        </div>
      </form>
    </>
  );
}

function EventTable({ events }: { events: UsageEvent[] }) {
  const { t, i18n } = useTranslation();
  const language = i18n.language;
  const label = (column: (typeof COLUMNS)[number]) => t(`adminConsole.usageLog.columns.${column}`);
  const detail = (event: UsageEvent) => {
    if (event.failure) return t(`adminConsole.usageLog.failure.${event.failure}`);
    if (event.role) {
      const byDefault = t("adminConsole.usageLog.configurationDefault");
      return t("adminConsole.usageLog.change", {
        role: t(`adminConsole.providers.roles.${event.role}`),
        previous: event.previous_config_id ?? byDefault,
        next: event.new_config_id ?? byDefault,
      });
    }
    if (!event.run_id) return "";
    return [
      event.run_id,
      t(`workspace.statuses.${event.run_status}`),
      event.run_counted === false ? t("adminConsole.usageLog.notCounted") : null,
      formatEuro(event.run_cost_eur ?? "0", language),
    ]
      .filter(Boolean)
      .join(" · ");
  };
  return (
    <div className="console-tw">
      <table className="tbl console-tbl">
        <caption className="vh">{t("adminConsole.usageLog.title")}</caption>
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
          {events.map((event) => (
            <tr key={event.id}>
              <td data-label={label("time")}>{formatDateTime(event.time, language)}</td>
              <td className="anywhere" data-label={label("organisation")}>
                {event.organisation_name ?? "—"}
              </td>
              <td className="anywhere" data-label={label("user")}>
                {event.user_email ?? "—"}
              </td>
              <td data-label={label("kind")}>{t(`adminConsole.usageLog.kinds.${event.kind}`)}</td>
              <td className="anywhere" data-label={label("detail")}>
                {detail(event)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
