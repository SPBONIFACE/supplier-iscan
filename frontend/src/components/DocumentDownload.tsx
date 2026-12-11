// Download of the exact stored file of a document version (#41), through the API client. The
// result (downloaded, or a plain error) is announced; the parent learns of each successful download.
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { api, type DocumentVersion } from "../lib/api";
import { saveFile } from "../lib/saveFile";

type Props = {
  document: DocumentVersion;
  /** Visible label of the link-style button. */
  label: string;
  /** Accessible name, naming the document (several download buttons can share one screen). */
  accessibleLabel: string;
  onDownloaded?: (id: string) => void;
  /** Show "Downloaded" once done (the activation screen counts downloads). */
  showDone?: boolean;
  done?: boolean;
};

export function DocumentDownload({
  document,
  label,
  accessibleLabel,
  onDownloaded,
  showDone = false,
  done = false,
}: Props) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  const run = async () => {
    if (busy) return;
    setBusy(true);
    setFailed(false);
    const result = await api.downloadDocumentFile(document.id);
    setBusy(false);
    if (result.ok) {
      saveFile(result.data.blob, result.data.filename);
      onDownloaded?.(document.id);
      return;
    }
    setFailed(true);
  };

  return (
    <>
      <button
        type="button"
        className="btn btn-text"
        aria-label={accessibleLabel}
        aria-busy={busy || undefined}
        aria-disabled={busy || undefined}
        onClick={() => void run()}
      >
        {busy ? t("documents.downloading") : label}
      </button>
      {showDone ? (
        <span className="help" role="status">
          {done ? t("documents.downloaded") : ""}
        </span>
      ) : null}
      {failed ? (
        <span className="errmsg" role="alert">
          {t("documents.downloadFailed")}
        </span>
      ) : null}
    </>
  );
}
