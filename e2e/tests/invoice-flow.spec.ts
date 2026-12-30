// Invoices by type OR by a yes/no invoice field, and the invoice document next to the invoice
// (0.10.0, ADR-0025), against the real Paperless-ngx. Runs after document-flow.spec.ts (one
// worker, files in name order) and uses its instance, connections and transferred document.
import { expect, test, type Browser, type Page } from "@playwright/test";

const PAPERLESS = process.env.E2E_PAPERLESS_URL ?? "http://127.0.0.1:8033";
const TOKEN = process.env.E2E_PAPERLESS_TOKEN ?? "";
const ADMIN = { username: "e2e-admin", password: "E2e-Admin-Password-2026!" };
const USER = { username: "e2e-alice", password: "E2e-User-Password-2026!" };
const TITLE = "Rechnung 4711 Musterbank November";

type Fields = { field: number; value: unknown }[];

async function api(
  method: string,
  path: string,
  body?: unknown,
): Promise<Record<string, unknown>> {
  const response = await fetch(`${PAPERLESS}/api/${path}`, {
    method,
    headers: {
      Authorization: `Token ${TOKEN}`,
      Accept: "application/json; version=10",
      "Content-Type": "application/json",
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  expect(response.ok, `${method} ${path}`).toBe(true);
  return (await response.json()) as Record<string, unknown>;
}

async function idOf(kind: string, name: string): Promise<number> {
  const list = await api(
    "GET",
    `${kind}/?name__iexact=${encodeURIComponent(name)}`,
  );
  const [item] = list.results as { id: number }[];
  return item.id;
}

async function signIn(browser: Browser, user: typeof USER): Promise<Page> {
  const page = await (await browser.newContext()).newPage();
  await page.goto("/login");
  await page.getByLabel("Benutzername").fill(user.username);
  await page.getByLabel("Passwort").fill(user.password);
  await page.getByRole("button", { name: "Anmelden" }).click();
  await expect(
    page.getByRole("heading", { name: "Dokumente", exact: true }),
  ).toBeVisible();
  return page;
}

/** Saving the token again refreshes the metadata cache with the new fields. */
async function connect(page: Page, fields: number) {
  await page.getByRole("link", { name: "Paperless", exact: true }).click();
  const home = page.getByRole("region", { name: "Heim" });
  await home.getByLabel(/^(Dein API-Token|API-Token ersetzen)$/).fill(TOKEN);
  await home.getByRole("button", { name: "Speichern und prüfen" }).click();
  await expect(
    home.getByText(`${String(fields)} benutzerdefinierte Felder`),
  ).toBeVisible({
    timeout: 60_000,
  });
}

async function synced(page: Page) {
  await page.getByRole("link", { name: "Rechnungen", exact: true }).click();
  await page.getByRole("button", { name: "Mit Paperless abgleichen" }).click();
  await expect(
    page.getByRole("button", { name: "Mit Paperless abgleichen" }),
  ).toBeEnabled({
    timeout: 60_000,
  });
}

test("invoices by type or invoice field, with the document beside them", async ({
  browser,
}) => {
  expect(TOKEN).not.toBe("");
  // The PO's field name, but nothing in DIGARTA depends on it.
  const marked = (
    await api("POST", "custom_fields/", {
      name: "Zahlungsaufforderung",
      data_type: "boolean",
    })
  ).id as number;
  const paid = (
    await api("POST", "custom_fields/", {
      name: "Bezahlt",
      data_type: "boolean",
    })
  ).id as number;
  const [document] = (
    await api("GET", `documents/?title__iexact=${encodeURIComponent(TITLE)}`)
  ).results as { id: number; custom_fields: Fields }[];
  const kept = document.custom_fields;
  await api("PATCH", `documents/${String(document.id)}/`, {
    document_type: await idOf("document_types", "Vertrag"), // not an invoice type
    custom_fields: [...kept, { field: marked, value: true }],
  });

  // The admin maps the invoice field only (no invoice types): the field alone finds it.
  const admin = await signIn(browser, ADMIN);
  await connect(admin, 4);
  await admin.getByRole("link", { name: "Administration" }).click();
  await admin.getByRole("link", { name: "Rechnungen und Aufgaben" }).click();
  await admin
    .getByLabel("Bezahlt", { exact: true })
    .selectOption({ label: `Bezahlt (#${String(paid)})` });
  await admin
    .getByLabel("Rechnungsfeld (Ja/Nein)")
    .selectOption({ label: `Zahlungsaufforderung (#${String(marked)})` });
  await admin.getByRole("button", { name: "Einstellungen speichern" }).click();
  await expect(admin.getByText("Einstellungen gespeichert.")).toBeVisible();

  const page = await signIn(browser, USER);
  await connect(page, 4);
  await synced(page);
  const row = page.getByRole("link", { name: TITLE });
  await expect(row).toHaveCount(1);

  // Type AND field: still one invoice.
  await api("PATCH", `documents/${String(document.id)}/`, {
    document_type: await idOf("document_types", "Rechnung"),
  });
  await admin.getByLabel("Rechnung", { exact: true }).check();
  await admin.getByRole("button", { name: "Einstellungen speichern" }).click();
  await expect(admin.getByText("Einstellungen gespeichert.")).toBeVisible();
  await synced(page);
  await expect(row).toHaveCount(1);

  // The document next to the invoice: side by side on a wide screen …
  await page.setViewportSize({ width: 1920, height: 1080 });
  await row.click();
  const card = page.getByRole("region", { name: "Dokument" });
  await expect(card.getByText(/^\d+ Seiten?$/)).toBeVisible({
    timeout: 30_000,
  });
  const canvas = card.locator("canvas").first();
  await expect
    .poll(async () => canvas.evaluate((c: HTMLCanvasElement) => c.width), {
      timeout: 30_000,
    })
    .toBeGreaterThan(0);
  const form = page.getByRole("heading", { name: TITLE });
  const formBox = await form.boundingBox();
  const cardBox = await card.boundingBox();
  expect(formBox && cardBox && cardBox.x > formBox.x + 400).toBe(true);
  await expect(card.getByRole("button", { name: "Vergrößern" })).toBeVisible();
  await expect(page.getByLabel("Bezahlt", { exact: true })).toBeVisible(); // still editable

  // … and below the form on a phone, without horizontal scrolling.
  await page.setViewportSize({ width: 375, height: 800 });
  await expect(card).toBeVisible();
  expect((await card.boundingBox())!.y).toBeGreaterThan(
    (await form.boundingBox())!.y,
  );
  expect(
    await page.evaluate(
      () =>
        document.documentElement.scrollWidth -
        document.documentElement.clientWidth,
    ),
  ).toBeLessThanOrEqual(0);

  // No in Paperless-ngx and another type: gone with the next sync, nothing else changed.
  await page.setViewportSize({ width: 1280, height: 900 });
  await api("PATCH", `documents/${String(document.id)}/`, {
    document_type: await idOf("document_types", "Vertrag"),
    custom_fields: [...kept, { field: marked, value: false }],
  });
  await synced(page);
  await expect(page.getByRole("link", { name: TITLE })).toHaveCount(0);
  const after = await api("GET", `documents/${String(document.id)}/`);
  expect(after.custom_fields).toEqual(expect.arrayContaining(kept));
});
