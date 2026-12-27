// The invitation link, shown once (#48; mock-up 54-invitation-link-once). It lives in the state of
// the page that created it only: never in the URL, the history state, browser storage or a log, so
// it is gone after a reload or a step back.
import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";
import { Button } from "../../components/ui";
import type { CreatedInvitation } from "../../lib/api";
import { formatDateTime } from "../../lib/format";
import { useTitle } from "../../lib/useTitle";
import { Crumb, organisationPath } from "./shared";

export function InvitationLink({
  invitation,
  organisationName,
}: {
  invitation: CreatedInvitation;
  organisationName: string;
}) {
  const { t, i18n } = useTranslation();
  const [copied, setCopied] = useState<"yes" | "no" | null>(null);
  const field = useRef<HTMLInputElement>(null);
  const message = useRef<HTMLDivElement>(null);
  const id = useId();
  useTitle(t("adminConsole.link.title"));

  useEffect(() => {
    message.current?.focus();
  }, []);

  const copy = async () => {
    setCopied(null);
    try {
      await navigator.clipboard.writeText(invitation.link);
      setCopied("yes");
    } catch {
      // No clipboard, or refused: the text is selected to be copied by hand.
      field.current?.focus();
      field.current?.select();
      setCopied("no");
    }
  };

  const organisation = organisationPath(invitation.organisation_id);
  return (
    <>
      <div className="ph">
        <div>
          <Crumb to={organisation} label={organisationName} />
          <h1>{t("adminConsole.link.title")}</h1>
        </div>
      </div>
      <div className="msg" role="status" tabIndex={-1} ref={message}>
        <p className="anywhere">
          <strong>{t("adminConsole.link.created", { email: invitation.email })}</strong>
        </p>
        <p>
          {t("adminConsole.link.once", {
            date: formatDateTime(invitation.expires_at, i18n.language),
          })}
        </p>
      </div>
      <div className="console-linkbox">
        <div className="fld">
          <label htmlFor={id}>{t("adminConsole.link.label")}</label>
          <input
            id={id}
            ref={field}
            type="text"
            readOnly
            autoComplete="off"
            value={invitation.link}
            onFocus={(event) => event.target.select()}
          />
        </div>
        <Button onClick={() => void copy()}>{t("adminConsole.link.copy")}</Button>
      </div>
      {/* Always present, so that the outcome is announced when it appears. */}
      <p role="status">
        {copied === "yes" ? t("adminConsole.link.copied") : null}
        {copied === "no" ? t("adminConsole.link.byHand") : null}
      </p>
      <p>
        <Link to={organisation}>{t("adminConsole.link.done")}</Link>
      </p>
    </>
  );
}
