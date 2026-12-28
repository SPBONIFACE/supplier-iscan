// The provider settings (#48; mock-ups 54-provider-settings, 54-provider-settings-default): one
// approved configuration per role, or the configuration default. Keys are shown by setting name
// only. What cannot be used is shown with the reason and cannot be selected.
import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "../../components/ui";
import {
  type ApiResult,
  api,
  type FieldError,
  type ProviderConfig,
  type ProviderConfigList,
  type ProviderRole,
  type ProviderRoleSetting,
  type ProviderSettings,
  type ProviderSettingsUpdate,
  type ProviderUnusableReason,
} from "../../lib/api";
import { formatDate } from "../../lib/format";
import { useTitle } from "../../lib/useTitle";
import { Loaded, useLoad } from "./shared";

const ROLES = ["retrieval", "structuring"] as const;
const COLUMNS = [
  "configuration",
  "provider",
  "model",
  "endpoint",
  "training",
  "retention",
  "region",
  "verified",
  "state",
] as const;
const PROVIDERS = {
  anthropic: "Anthropic Claude",
  google: "Google Gemini",
  mistral: "Mistral",
  openai: "OpenAI",
  perplexity: "Perplexity",
} as const;

type Data = { list: ProviderConfigList; settings: ProviderSettings };
type Outcome =
  | { kind: "saved" }
  | { kind: "reset"; role: ProviderRole }
  | { kind: "failed" }
  | { kind: "refused"; errors: { role: ProviderRole; configId: string | null }[] };

/** Both reads, or the first failure: the screen never shows half of them. */
async function read(): Promise<ApiResult<Data>> {
  const [list, settings] = await Promise.all([
    api.listProviderConfigs(),
    api.getProviderSettings(),
  ]);
  if (!list.ok) return list;
  if (!settings.ok) return settings;
  return { ok: true, data: { list: list.data, settings: settings.data } };
}

const rolesOf = (errors: FieldError[]): ProviderRole[] =>
  ROLES.filter((role) => errors.some((error) => error.field === role));

export function ProviderSettingsPage() {
  const { t } = useTranslation();
  useTitle(t("adminConsole.providers.title"));
  const { load, reload } = useLoad(read);
  return (
    <>
      <div className="ph">
        <div>
          <span className="micro eyebrow">{t("adminConsole.eyebrow")}</span>
          <h1>{t("adminConsole.providers.title")}</h1>
          <p className="prose">{t("adminConsole.providers.intro")}</p>
        </div>
      </div>
      <Loaded load={load} reload={reload}>
        {(data) => <Choices data={data} reload={reload} />}
      </Loaded>
    </>
  );
}

function Choices({ data, reload }: { data: Data; reload: () => Promise<void> }) {
  const { t } = useTranslation();
  const { list } = data;
  // What the last save answered replaces what was read, until the next read.
  const [answered, setAnswered] = useState<{ of: Data; settings: ProviderSettings } | null>(null);
  const settings = answered?.of === data ? answered.settings : data.settings;
  const [picked, setPicked] = useState<ProviderSettingsUpdate>(() => ({
    retrieval: data.settings.retrieval.config_id,
    structuring: data.settings.structuring.config_id,
  }));
  const [busy, setBusy] = useState(false);
  const sending = useRef(false);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const failure = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (outcome?.kind === "refused" || outcome?.kind === "failed") failure.current?.focus();
  }, [outcome]);

  const send = async (body: () => Promise<ProviderSettingsUpdate | null>, reset?: ProviderRole) => {
    if (sending.current) return; // a double submit sends one request
    sending.current = true;
    setBusy(true);
    setOutcome(null);
    const sent = await body();
    const result = sent ? await api.putProviderSettings(sent) : null;
    if (result?.ok) {
      setAnswered({ of: data, settings: result.data });
      setPicked((now) => {
        const saved = {
          retrieval: result.data.retrieval.config_id,
          structuring: result.data.structuring.config_id,
        };
        // A reset leaves what was picked, and not yet saved, on the other role.
        return reset ? { ...now, [reset]: null } : saved;
      });
      setOutcome(reset ? { kind: "reset", role: reset } : { kind: "saved" });
    } else if (result?.kind === "validation" && sent) {
      const errors = rolesOf(result.errors).map((role) => ({ role, configId: sent[role] }));
      await reload(); // what made it unusable is read again
      setOutcome(errors.length ? { kind: "refused", errors } : { kind: "failed" });
    } else if (result?.kind !== "unauthorized") {
      // A 401 sends the administrator to sign in (lib/api.ts).
      setOutcome({ kind: "failed" });
    }
    sending.current = false;
    setBusy(false);
  };
  const save = () => void send(async () => picked);
  // The other role keeps what is saved now, so that a reset changes this role only.
  const reset = (role: ProviderRole) =>
    void send(async () => {
      const now = await api.getProviderSettings();
      if (!now.ok) return null;
      return {
        retrieval: now.data.retrieval.config_id,
        structuring: now.data.structuring.config_id,
        [role]: null,
      };
    }, role);

  const why = (role: ProviderRole, configId: string | null): string => {
    const config = list.configs.find((one) => one.id === configId);
    const roleName = t(`adminConsole.providers.roles.${role}`);
    if (!config || configId === null)
      return t("adminConsole.providers.notInList", { role: roleName });
    const reasons = config.roles.find((one) => one.role === role)?.unusable ?? ["wrong_role"];
    return t("adminConsole.providers.refused", {
      role: roleName,
      id: configId,
      reasons: reasons.map((reason) => reasonText(t, reason, config)).join(" · "),
    });
  };
  const announced =
    outcome?.kind === "saved"
      ? t("adminConsole.providers.saved")
      : outcome?.kind === "reset"
        ? t("adminConsole.providers.resetDone", {
            role: t(`adminConsole.providers.roles.${outcome.role}`),
          })
        : "";

  return (
    <form
      className="console-settings"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        save();
      }}
    >
      {outcome?.kind === "refused" || outcome?.kind === "failed" ? (
        <div className="msg" role="alert" ref={failure} tabIndex={-1}>
          {outcome.kind === "failed" ? (
            <p>{t("adminConsole.providers.saveFailed")}</p>
          ) : (
            <>
              <p>
                <strong>{t("adminConsole.providers.nothingSaved")}</strong>
              </p>
              {outcome.errors.map(({ role, configId }) => (
                <p key={role} className="anywhere">
                  {why(role, configId)}
                </p>
              ))}
            </>
          )}
        </div>
      ) : null}
      {ROLES.map((role) => (
        <RoleSection
          key={role}
          role={role}
          setting={settings[role]}
          configs={list.configs.filter((one) => one.roles.some((item) => item.role === role))}
          picked={picked[role]}
          invalid={outcome?.kind === "refused" && outcome.errors.some((one) => one.role === role)}
          onPick={(id) => {
            setOutcome(null);
            setPicked((now) => ({ ...now, [role]: id }));
          }}
          onReset={() => reset(role)}
        />
      ))}
      <KeySettings keys={list.key_settings} />
      <div className="form-actions">
        <Button type="submit" loading={busy} loadingLabel={t("adminConsole.providers.saving")}>
          {t("adminConsole.providers.save")}
        </Button>
        <span className="reason">{t("adminConsole.providers.applies")}</span>
      </div>
      <p className="meta" role="status">
        {announced}
      </p>
    </form>
  );
}

type Translate = ReturnType<typeof useTranslation>["t"];

function reasonText(t: Translate, reason: ProviderUnusableReason, config?: ProviderConfig) {
  return t(`adminConsole.providers.reason.${reason}`, { setting: config?.key_setting });
}

function RoleSection({
  role,
  setting,
  configs,
  picked,
  invalid,
  onPick,
  onReset,
}: {
  role: ProviderRole;
  setting: ProviderRoleSetting;
  configs: ProviderConfig[];
  picked: string | null;
  invalid: boolean;
  onPick: (id: string) => void;
  onReset: () => void;
}) {
  const { t, i18n } = useTranslation();
  const id = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const language = i18n.language;
  const name = t(`adminConsole.providers.roles.${role}`);
  const chosen = setting.config_id;
  // A saved choice that is no longer in the file, or no longer serves the role, has no row.
  const listed = configs.some((one) => one.id === chosen);
  const unusable = setting.unusable;
  const config = configs.find((one) => one.id === setting.effective_config_id);
  const label = (column: (typeof COLUMNS)[number]) => t(`adminConsole.providers.columns.${column}`);

  return (
    <section className="sect" aria-labelledby={`${id}-h`}>
      <div className="sect-h">
        <h2 id={`${id}-h`} ref={heading} tabIndex={-1}>
          {name}
        </h2>
        <span className="meta anywhere">
          {chosen === null
            ? t("adminConsole.providers.currentDefault")
            : t("adminConsole.providers.current", {
                id: chosen,
                email: setting.updated_by_email ?? "—",
                date: setting.updated_at ? formatDate(setting.updated_at, language) : "—",
              })}
        </span>
      </div>
      {chosen === null ? (
        <div className="msg">
          <p className="anywhere">
            <strong>{t("adminConsole.providers.noChoice", { role: name })}</strong>{" "}
            {t("adminConsole.providers.defaultApplies", { id: setting.default_config_id })}
          </p>
        </div>
      ) : null}
      {unusable.length ? (
        <div className="msg">
          <p className="anywhere">
            <strong>{t("adminConsole.providers.cannotBeUsed")}</strong>
            {": "}
            <span className="mono">{setting.effective_config_id}</span>
            {" · "}
            {unusable.map((reason) => reasonText(t, reason, config)).join(" · ")}
          </p>
        </div>
      ) : null}
      {chosen !== null && !listed ? (
        <p className="anywhere">{t("adminConsole.providers.noRow", { id: chosen })}</p>
      ) : null}
      <fieldset className="console-choice" aria-invalid={invalid || undefined}>
        <legend className="vh">{t("adminConsole.providers.legend", { role: name })}</legend>
        <div className="console-tw">
          <table className="tbl console-tbl console-wide">
            <caption className="vh">{t("adminConsole.providers.legend", { role: name })}</caption>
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
              {configs.map((one) => {
                const reasons = one.roles.find((item) => item.role === role)?.unusable ?? [];
                const why = `${id}-${one.id}-why`;
                const saved = one.id === chosen;
                return (
                  <tr key={one.id} className={one.id === picked ? "sel" : undefined}>
                    <td data-label={label("configuration")}>
                      <label className="console-pick">
                        <input
                          type="radio"
                          name={role}
                          value={one.id}
                          checked={one.id === picked}
                          disabled={reasons.length > 0}
                          aria-describedby={reasons.length ? why : undefined}
                          onChange={() => onPick(one.id)}
                        />
                        <span className="anywhere mono">{one.id}</span>
                      </label>
                    </td>
                    <td data-label={label("provider")}>
                      <div>
                        {PROVIDERS[one.provider]}
                        <span className="console-sub anywhere">{one.api}</span>
                      </div>
                    </td>
                    <td className="anywhere mono" data-label={label("model")}>
                      {one.model_id}
                    </td>
                    <td className="anywhere mono" data-label={label("endpoint")}>
                      {one.endpoint}
                    </td>
                    <td className="anywhere" data-label={label("training")}>
                      {one.training_setting}
                    </td>
                    <td className="anywhere" data-label={label("retention")}>
                      {one.retention}
                    </td>
                    <td data-label={label("region")}>
                      <div>
                        {one.region}
                        <span className="console-sub anywhere">{one.transfer_mechanism}</span>
                      </div>
                    </td>
                    <td data-label={label("verified")}>
                      {one.verified_at ? formatDate(one.verified_at, language) : "—"}
                    </td>
                    <td data-label={label("state")}>
                      <div>
                        {reasons.length ? (
                          <>
                            <span className="badge badge--pending">
                              {saved
                                ? t("adminConsole.providers.cannotBeUsed")
                                : t(`adminConsole.providers.badge.${reasons[0]}`)}
                            </span>
                            <span className="console-sub anywhere" id={why}>
                              {reasons.map((reason) => reasonText(t, reason, one)).join(" · ")}
                            </span>
                          </>
                        ) : (
                          <span className="badge badge--decided">
                            {t("adminConsole.providers.badge.enabled")}
                          </span>
                        )}
                        {one.id === setting.default_config_id ? (
                          <span className="console-sub">
                            {t("adminConsole.providers.isDefault")}
                          </span>
                        ) : null}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </fieldset>
      {chosen !== null ? (
        <p>
          <Button
            variant="text"
            onClick={() => {
              heading.current?.focus(); // the button goes away with the choice
              onReset();
            }}
          >
            {t("adminConsole.providers.reset", { role: name })}
          </Button>
        </p>
      ) : null}
    </section>
  );
}

function KeySettings({ keys }: { keys: ProviderConfigList["key_settings"] }) {
  const { t } = useTranslation();
  const id = useId();
  return (
    <section className="sect" aria-labelledby={id}>
      <h2 id={id}>{t("adminConsole.providers.keys")}</h2>
      <p className="prose">{t("adminConsole.providers.keysHelp")}</p>
      <ul className="console-keys">
        {keys.map((key) => (
          <li key={key.name}>
            <span className="mono anywhere">{key.name}</span>
            <span className={key.present ? "badge badge--decided" : "badge badge--pending"}>
              {t(key.present ? "adminConsole.providers.present" : "adminConsole.providers.notSet")}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}
