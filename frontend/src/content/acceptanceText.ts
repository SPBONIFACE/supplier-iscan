// Owner-supplied regulatory wording (#41), read from the content file, never written in code.
import text from "./acceptance-text.json";

export type AcceptanceTextKey = keyof (typeof text)["en"];

/** The owner's wording for `key` in `language`, with `{{version}}` filled in when given. */
export function acceptanceText(
  key: AcceptanceTextKey,
  language: string,
  values: { version?: string } = {},
): string {
  const entry = (language === "fr" ? text.fr : text.en)[key];
  return values.version === undefined ? entry : entry.replaceAll("{{version}}", values.version);
}
