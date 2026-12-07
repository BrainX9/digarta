import { render } from "@testing-library/react";
import { I18nextProvider } from "react-i18next";
import { beforeAll, describe, expect, it } from "vitest";

import i18n, { initI18n } from "@/i18n";
import { Markdown, safeUrl } from "@/components/Markdown";

beforeAll(async () => {
  await initI18n();
  await i18n.changeLanguage("en");
});

function html(text: string): HTMLElement {
  const { container } = render(
    <I18nextProvider i18n={i18n}>
      <Markdown text={text} />
    </I18nextProvider>,
  );
  return container;
}

describe("Markdown (untrusted note text)", () => {
  it("renders the supported formatting", () => {
    const view = html(
      [
        "## Heading",
        "**bold** _italic_ `code`",
        "- one",
        "1. first",
        "- [x] done",
        "- [ ] open",
        "> quoted",
        "| a | b |\n|---|---|\n| 1 | 2 |",
      ].join("\n\n"),
    );
    expect(view.querySelector("h3")?.textContent).toBe("Heading");
    expect(view.querySelector("strong")?.textContent).toBe("bold");
    expect(view.querySelector("em")?.textContent).toBe("italic");
    expect(view.querySelector("code")?.textContent).toBe("code");
    expect(view.querySelector("ol li")?.textContent).toBe("first");
    const boxes = view.querySelectorAll<HTMLInputElement>("input[type=checkbox]");
    expect([...boxes].map((b) => [b.checked, b.disabled])).toEqual([
      [true, true],
      [false, true],
    ]);
    expect(view.querySelector("blockquote")?.textContent).toContain("quoted");
    expect(view.querySelectorAll("td")).toHaveLength(2);
  });

  it("never renders raw HTML", () => {
    const view = html(
      '<script>alert(1)</script>\n\n<img src=x onerror="alert(1)">\n\n<iframe src="https://evil.example"></iframe>\n\n<b onclick="x()">fett</b>',
    );
    expect(view.querySelector("script, img, iframe, b, [onerror], [onclick]")).toBeNull();
    expect(view.innerHTML).not.toMatch(/onerror|onclick|<script/i);
  });

  it("keeps only http, https and mailto links, opened safely", () => {
    const view = html(
      [
        "[web](https://example.org/a?b=1)",
        "[mail](mailto:someone@example.org)",
        "[js](javascript:alert(1))",
        "[js2](JaVaScRiPt:alert(1))",
        "[data](data:text/html;base64,PHNjcmlwdD4=)",
        "[vb](vbscript:msgbox)",
        "[relative](/api/v1/admin)",
        "[proto](//evil.example)",
        "<https://auto.example>",
      ].join("\n\n"),
    );
    const links = [...view.querySelectorAll("a")];
    expect(links.map((a) => a.getAttribute("href"))).toEqual([
      "https://example.org/a?b=1",
      "mailto:someone@example.org",
      "https://auto.example",
    ]);
    for (const link of links) {
      expect(link.getAttribute("target")).toBe("_blank");
      expect(link.getAttribute("rel")).toBe("noopener noreferrer nofollow");
    }
    expect(view.textContent).toContain("js");
    expect(view.textContent).toContain("relative");
  });

  it("never loads images", () => {
    const view = html(
      "![Tracking](https://tracker.example/pixel.gif)\n\n![](javascript:alert(1))\n\n![x](data:image/png;base64,AAAA)",
    );
    expect(view.querySelector("img")).toBeNull();
    const links = [...view.querySelectorAll("a")];
    expect(links.map((a) => [a.textContent, a.getAttribute("href")])).toEqual([
      ["[Image: Tracking]", "https://tracker.example/pixel.gif"],
    ]);
    expect(view.textContent).toContain("[Image: no description]");
    expect(view.textContent).toContain("[Image: x]");
  });

  it("copes with unusual input", () => {
    expect(html("").textContent).toBe("");
    const unicode = html("Grüße 👋 ‮evil‬ العربية");
    expect(unicode.textContent).toContain("Grüße 👋");
    const long = html("x".repeat(10_000));
    expect(long.textContent).toHaveLength(10_000);
    expect(html("[a](https://x.example 'title\" onmouseover=\"alert(1)')").innerHTML).not.toMatch(
      /onmouseover="/,
    );
  });

  it("checks URLs strictly", () => {
    expect(safeUrl(" https://a.example ")).toBe("https://a.example");
    expect(safeUrl("http://a.example")).toBe("http://a.example");
    expect(safeUrl("MAILTO:a@b.example")).toBe("MAILTO:a@b.example");
    for (const bad of ["javascript:x", "data:x", "ftp://a", "#top", "/x", "", null, undefined]) {
      expect(safeUrl(bad)).toBeNull();
    }
  });
});
