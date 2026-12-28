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
