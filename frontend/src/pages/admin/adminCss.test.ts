// The console's stylesheet is loaded on every page: a class it styles must be its own, or one the
// console only adds to (#48: the cell class "run" took the run page's grid).
import { describe, expect, it } from "vitest";

const read = (glob: Record<string, unknown>) =>
  Object.entries(glob).map(([path, text]) => [path.split("/").at(-1), String(text)] as const);
const styles = read(
  import.meta.glob("../../styles/*.css", { query: "?raw", import: "default", eager: true }),
);
const classes = (css: string): string[] => {
  const selectors = css
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .split("{")
    .slice(0, -1)
    .map((chunk) => chunk.split(/[};]/).at(-1) ?? "");
  return [...new Set(selectors.join(",").match(/\.[a-z][\w-]*/g))];
};
const own = classes(styles.find(([file]) => file === "admin.css")?.[1] ?? "");
// Shared classes the console styles on purpose, always under a selector of its own or a part of a
// shared component.
const SHARED = [".brand", ".fld", ".meta", ".msg", ".btn-text", ".num", ".mono", ".badge"];

describe("admin.css", () => {
  it("defines no class that another stylesheet already styles", () => {
    expect(own.length).toBeGreaterThan(10);
    const others = styles
      .filter(([file]) => file !== "admin.css" && file !== "fonts.css")
      .flatMap(([, css]) => classes(css));
    expect(others.length).toBeGreaterThan(50);
    expect(own.filter((one) => others.includes(one) && !SHARED.includes(one))).toEqual([]);
  });

  it("styles no class of the pages outside the console", () => {
    const outside = read(
      import.meta.glob(
        ["../*.tsx", "../../components/*.tsx", "!../**/*.test.tsx", "!../../components/Layout.tsx"],
        {
          query: "?raw",
          import: "default",
          eager: true,
        },
      ),
    );
    const used = new Set(
      outside.flatMap(([, source]) =>
        [...source.matchAll(/className="([^"]*)"/g)].flatMap((found) =>
          (found[1] ?? "").split(" ").map((one) => `.${one}`),
        ),
      ),
    );
    expect(used.size).toBeGreaterThan(20);
    expect(own.filter((one) => used.has(one) && !SHARED.includes(one))).toEqual([]);
  });
});

// jsdom has no layout: the rules that keep the provider settings inside a narrow window are read
// from the sources (at 390px in French the reset button widened the page).
describe("provider settings at a narrow width", () => {
  const admin = String(styles.find(([file]) => file === "admin.css")?.[1]);
  const rule = (selector: string): string =>
    admin.split(`${selector} {`)[1]?.split("}")[0]?.replace(/\s+/g, " ") ?? "";

  it("lets every button of the screen wrap, within its container", () => {
    const page = read(
      import.meta.glob("./ProviderSettingsPage.tsx", {
        query: "?raw",
        import: "default",
        eager: true,
      }),
    )[0]?.[1];
    expect(page).toContain('className="console-settings"');
    expect(rule(".console-settings button")).toContain("white-space: normal;");
    expect(rule(".console-settings button")).toContain("max-width: 100%;");
  });

  it("lets a long value of a stacked row wrap", () => {
    expect(rule(".console-settings td > div")).toContain("overflow-wrap: anywhere;");
    expect(rule(".console-settings td > div")).toContain("min-width: 0;");
  });
});
