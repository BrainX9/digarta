import { describe, expect, it } from "vitest";

import de from "@/locales/de.json";
import en from "@/locales/en.json";

function keys(value: unknown, prefix = ""): string[] {
  if (typeof value !== "object" || value === null) return [prefix];
  return Object.entries(value).flatMap(([key, child]) =>
    keys(child, prefix ? `${prefix}.${key}` : key),
  );
}

describe("locales", () => {
  it("German and English have exactly the same keys", () => {
    expect(keys(de).sort()).toEqual(keys(en).sort());
  });

  it("has no empty translations", () => {
    for (const locale of [de, en]) {
      const flat = keys(locale);
      expect(flat.length).toBeGreaterThan(10);
      for (const path of flat) {
        const value = path
          .split(".")
          .reduce<unknown>((node, key) => (node as Record<string, unknown>)[key], locale);
        expect(typeof value === "string" && value.trim().length > 0, path).toBe(true);
      }
    }
  });

  it("uses one word for tasks per language (0.6.5)", () => {
    // German says "Aufgabe" / "Aufgaben", English "Task" / "Tasks"; never the other word.
    const values = (locale: unknown) =>
      keys(locale).map((path) =>
        path
          .split(".")
          .reduce<unknown>((node, key) => (node as Record<string, unknown>)[key], locale),
      ) as string[];
    expect(values(de).filter((v) => /\btasks?\b/i.test(v))).toEqual([]);
    expect(values(en).filter((v) => /aufgabe/i.test(v))).toEqual([]);
  });
});
