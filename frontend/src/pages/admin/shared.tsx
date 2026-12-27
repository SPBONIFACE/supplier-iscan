// Shared by the screens of the administrator console (#48): loading with a plain message and retry,
// the breadcrumb header, and the organisation's status badge.
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { Button, LoadingIndicator } from "../../components/ui";
import type { AdminOrganisation, ApiResult } from "../../lib/api";
import { NotFoundPage } from "../Simple";

export type Load<T> =
  | { kind: "loading" }
  | { kind: "ready"; data: T }
  | { kind: "not_found" }
  | { kind: "error" };

/** Reads once, and again on `reload` (what is shown stays until the new answer is there). */
export function useLoad<T>(read: () => Promise<ApiResult<T>>) {
  const [load, setLoad] = useState<Load<T>>({ kind: "loading" });
  const latest = useRef(0);
  const reload = useCallback(async () => {
    latest.current += 1;
    const mine = latest.current;
    setLoad((now) => (now.kind === "ready" ? now : { kind: "loading" }));
    const result = await read();
    if (mine !== latest.current) return;
    if (result.ok) setLoad({ kind: "ready", data: result.data });
    else if (result.kind === "not_found") setLoad({ kind: "not_found" });
    // A 401 sends the administrator to sign in (lib/api.ts).
    else if (result.kind !== "unauthorized") setLoad({ kind: "error" });
  }, [read]);
  useEffect(() => {
    void reload();
  }, [reload]);
  return { load, reload };
}

/** Everything but the data: nothing is shown in place of what could not be read. */
export function Loaded<T>({
  load,
  reload,
  children,
}: {
  load: Load<T>;
  reload: () => Promise<void>;
  children: (data: T) => ReactNode;
}) {
  const { t } = useTranslation();
  if (load.kind === "loading") return <LoadingIndicator />;
  if (load.kind === "not_found") return <NotFoundPage />;
  if (load.kind === "error") {
    return (
      <div className="msg" role="alert">
        <p>{t("adminConsole.loadError")}</p>
        <p>
          <Button variant="secondary" onClick={() => void reload()}>
            {t("common.retry")}
          </Button>
        </p>
      </div>
    );
  }
  return <>{children(load.data)}</>;
}

export const organisationPath = (id: string): string => `/admin/organisations/${id}`;

export const errorsPath = (organisationId?: string): string =>
  organisationId ? `/admin/errors?organisation=${organisationId}` : "/admin/errors";

export type Listing<T> =
  | { kind: "loading" }
  | { kind: "ready"; data: T }
  | { kind: "invalid"; fields: string[] }
  | { kind: "error" };

/**
 * A filtered, paged list. Unlike `useLoad`, a change of filter shows loading: the rows of other
 * filters are never left on screen.
 */
export function useListing<T>(read: () => Promise<ApiResult<T>>) {
  const [state, setState] = useState<{ of: unknown; listing: Listing<T> }>({
    of: null,
    listing: { kind: "loading" },
  });
  const latest = useRef(0);
  const reload = useCallback(async () => {
    latest.current += 1;
    const mine = latest.current;
    setState({ of: read, listing: { kind: "loading" } });
    const result = await read();
    if (mine !== latest.current) return;
    if (result.ok) setState({ of: read, listing: { kind: "ready", data: result.data } });
    else if (result.kind === "validation") {
      const fields = result.errors.map((error) => error.field);
      setState({ of: read, listing: { kind: "invalid", fields } });
    } else if (result.kind !== "unauthorized") {
      setState({ of: read, listing: { kind: "error" } });
    }
  }, [read]);
  useEffect(() => {
    void reload();
  }, [reload]);
  const listing: Listing<T> = state.of === read ? state.listing : { kind: "loading" };
  // False until the first read starts: the status region is then mounted empty, and filled after.
  return { listing, reload, started: state.of !== null };
}

/** A read that failed: a plain message and retry, never an empty list. */
export function LoadFailure({ message, retry }: { message: string; retry: () => void }) {
  const { t } = useTranslation();
  return (
    <div className="msg" role="alert">
      <p>{message}</p>
      <p>
        <Button variant="secondary" onClick={retry}>
          {t("common.retry")}
        </Button>
      </p>
    </div>
  );
}

/**
 * What the list says about itself: loading, empty, or "50 of 1,412 events". The status region stays
 * mounted and only its text changes, so that each change is announced.
 */
export function ListStatus({ text, children }: { text: string; children?: ReactNode }) {
  return (
    <div className="pages">
      <p className="meta" role="status">
        {text}
      </p>
      {children}
    </div>
  );
}

/** The bars shown while loading; the words are in `ListStatus`. */
export function Skeleton() {
  return (
    <div className="loading" aria-hidden="true">
      <div className="skeleton" />
      <div className="skeleton short" />
    </div>
  );
}

export function Crumb({ to, label }: { to: string; label: string }) {
  return (
    <span className="micro eyebrow anywhere">
      <Link to={to}>{label}</Link> /
    </span>
  );
}

export type Badge =
  | "pending_activation"
  | "access_ended"
  | "acceptance_renewal_required"
  | "active";

/** First match: pending activation, access ended, renewal required, active. */
export function badgeOf(organisation: AdminOrganisation): Badge {
  if (organisation.status === "pending_activation") return "pending_activation";
  if (organisation.access_ended) return "access_ended";
  return organisation.status;
}

const BADGE_CLASS: Record<Badge, string> = {
  pending_activation: "badge badge--pending",
  acceptance_renewal_required: "badge badge--pending",
  access_ended: "badge badge--deleted",
  active: "badge badge--decided",
};

export function StatusBadge({ organisation }: { organisation: AdminOrganisation }) {
  const { t } = useTranslation();
  const badge = badgeOf(organisation);
  return <span className={BADGE_CLASS[badge]}>{t(`adminConsole.status.${badge}`)}</span>;
}

export const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

/** A NUL character is refused by the API: it is refused here too, with the field's message. */
export const hasNul = (value: string): boolean => value.includes(String.fromCharCode(0));
