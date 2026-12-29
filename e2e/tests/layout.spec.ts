// Wide list pages (0.9.0): invoices and tasks use more of large screens, every page keeps
// working on small ones. Checked across phone, tablet, notebook, desktop and ultrawide widths.
import { expect, test, type Page } from "@playwright/test";

const USER = { username: "e2e-alice", password: "E2e-User-Password-2026!" };
const WIDTHS = [375, 768, 1280, 1920, 2560];

async function signIn(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Benutzername").fill(USER.username);
  await page.getByLabel("Passwort").fill(USER.password);
  await page.getByRole("button", { name: "Anmelden" }).click();
  await expect(
    page.getByRole("heading", { name: "Dokumente", exact: true }),
  ).toBeVisible();
}

async function horizontalOverflow(page: Page): Promise<number> {
  return page.evaluate(
    () =>
      document.documentElement.scrollWidth -
      document.documentElement.clientWidth,
  );
}

for (const width of WIDTHS) {
  test(`no horizontal page scrolling at ${String(width)} px`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 900 });
    await signIn(page);
    for (const [path, heading] of [
      ["/", "Dokumente"],
      ["/tasks", "Aufgaben"],
      ["/invoices", "Rechnungen"],
    ] as const) {
      await page.goto(path);
      await expect(
        page.getByRole("heading", { name: heading, exact: true }),
      ).toBeVisible();
      expect(await horizontalOverflow(page), path).toBeLessThanOrEqual(0);
      await expect(
        page.getByRole("navigation", { name: "Hauptnavigation" }),
      ).toBeInViewport();
    }
  });
}

test("invoices and tasks use the width of large screens, other pages do not", async ({
  page,
}) => {
  await page.setViewportSize({ width: 2560, height: 1200 });
  await signIn(page);
  const mainWidth = () =>
    page
      .getByRole("main")
      .evaluate((main) => main.getBoundingClientRect().width);
  expect(await mainWidth()).toBeLessThanOrEqual(1024);
  for (const path of ["/tasks", "/invoices"]) {
    await page.goto(path);
    await expect(
      page.getByRole("main").getByRole("heading").first(),
    ).toBeVisible();
    const width = await mainWidth();
    expect(width, path).toBeGreaterThan(1800);
    expect(width, path).toBeLessThanOrEqual(1920);
  }
});
