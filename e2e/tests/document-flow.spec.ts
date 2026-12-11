// Upload → OCR → AI suggestion → chat → manual review → approval → transfer, against the real
// stack with a real Paperless-ngx and a simulated AI provider (#36, ADR-0003).
import { readFileSync } from "node:fs";

import { expect, test, type Page } from "@playwright/test";

const PAPERLESS = process.env.E2E_PAPERLESS_URL ?? "http://127.0.0.1:8033";
const TOKEN = process.env.E2E_PAPERLESS_TOKEN ?? "";
const ADMIN = { username: "e2e-admin", password: "E2e-Admin-Password-2026!" };
const USER = { username: "e2e-alice", password: "E2e-User-Password-2026!" };

async function signIn(
  page: Page,
  user: { username: string; password: string },
) {
  await page.goto("/login");
  await page.getByLabel("Benutzername").fill(user.username);
  await page.getByLabel("Passwort").fill(user.password);
  await page.getByRole("button", { name: "Anmelden" }).click();
  await expect(
    page.getByRole("heading", { name: "Dokumente", exact: true }),
  ).toBeVisible();
}

async function paperless(path: string): Promise<Record<string, unknown>> {
  const response = await fetch(`${PAPERLESS}${path}`, {
    headers: {
      Authorization: `Token ${TOKEN}`,
      Accept: "application/json; version=10",
    },
  });
  expect(response.ok).toBe(true);
  return (await response.json()) as Record<string, unknown>;
}

async function paperlessId(kind: string, name: string): Promise<number> {
  const list = await paperless(
    `/api/${kind}/?name__iexact=${encodeURIComponent(name)}`,
  );
  const [item] = list.results as { id: number }[];
  return item.id;
}

test("a document goes from upload to Paperless-ngx only with explicit approval", async ({
  browser,
}) => {
  expect(TOKEN).not.toBe("");

  // The admin sets up the Paperless-ngx instance and the AI provider.
  const admin = await (await browser.newContext()).newPage();
  await signIn(admin, ADMIN);
  await admin.getByRole("link", { name: "Administration" }).click();
  const sections = admin.getByRole("navigation", { name: "Bereiche der Administration" });
  await admin.getByLabel("Name", { exact: true }).fill("Heim");
  await admin
    .getByLabel("Adresse", { exact: true })
    .fill("http://paperless:8000");
  await admin.getByRole("button", { name: "Instanz hinzufügen" }).click();
  await expect(admin.getByRole("status")).toBeVisible();
  await sections.getByRole("link", { name: "KI-Anbieter" }).click();
  await expect(
    admin.getByRole("heading", { name: "KI-Anbieter", exact: true }),
  ).toBeVisible();
  await admin.getByLabel("Name", { exact: true }).fill("Test-KI");
  await admin.getByLabel("Typ").selectOption({ label: "OpenAI-kompatibel" });
  await admin
    .getByLabel("Adresse", { exact: true })
    .fill("http://fake-ai:8000/v1");
  await admin
    .getByRole("button", { name: "Anbieter hinzufügen" })
    .last()
    .click();
  const provider = admin.getByRole("region", { name: "Test-KI" });
  await expect(provider.getByText("Lokal")).toBeVisible();
  await provider.getByRole("button", { name: "Modelle abrufen" }).click();
  await provider.getByRole("button", { name: "Hinzufügen" }).click();
  await expect(provider.getByRole("row", { name: /fake-e2e/ })).toBeVisible();
  // A new model connection receives no document data until the admin classifies it (0.5.0).
  await provider.getByLabel(/^Datenschutzklasse von /).selectOption("1");
  await expect(provider.getByText("Klasse 1 · hoher Schutz")).toBeVisible();

  // The user connects their own Paperless-ngx token and uploads a document.
  const page = await (await browser.newContext()).newPage();
  await signIn(page, USER);
  await page.getByRole("link", { name: "Paperless" }).click();
  const home = page.getByRole("region", { name: "Heim" });
  await home.getByLabel("Dein API-Token").fill(TOKEN);
  await home.getByRole("button", { name: "Speichern und prüfen" }).click();
  await expect(home.getByText(/3 Tags/)).toBeVisible({ timeout: 60_000 });
  await page.getByRole("link", { name: "Dokumente" }).click();
  await page
    .locator('input[type="file"]')
    // Uploaded under a generic scanner name: the AI title replaces it (0.8.0, ADR-0024).
    .setInputFiles({
      name: "scan_0001.pdf",
      mimeType: "application/pdf",
      buffer: readFileSync("fixtures/rechnung-musterbank.pdf"),
    });
  await expect(page.getByText("Bereit zur Analyse").first()).toBeVisible({
    timeout: 120_000,
  });
  await page
    .getByRole("link", { name: "scan_0001.pdf" })
    .first()
    .click();
  await expect(page.getByText("RECHNUNG Nr. 4711")).toBeVisible(); // extracted text

  // AI suggestion → revision 1.
  const form = page.getByRole("region", {
    name: "Metadaten für Paperless-ngx",
  });
  await form.getByRole("button", { name: "Vorschlag erstellen" }).click();
  await expect(
    form.getByText("Revision 1 ist ein KI-Vorschlag", { exact: false }),
  ).toBeVisible({
    timeout: 60_000,
  });
  await expect(form.getByLabel("Titel", { exact: true })).toHaveValue(
    "Rechnung 4711 Musterbank",
  );
  await expect(
    form.getByLabel("Korrespondent", { exact: true }).locator("option:checked"),
  ).toHaveText("Musterbank AG");
  await expect(
    form.getByLabel("Dokumenttyp", { exact: true }).locator("option:checked"),
  ).toHaveText("Rechnung");
  await expect(form.getByRole("checkbox", { name: "Bank" })).toBeChecked();

  // Chat: the answer streams in, the proposal is applied as revision 2.
  const chat = page.getByRole("region", { name: "Im Chat verfeinern" });
  await chat.getByLabel("Deine Nachricht").fill("Setze den Status auf offen.");
  await chat.getByRole("button", { name: "Senden" }).click();
  // Sample the answer while it arrives: it must grow in steps, not appear at once.
  const live = chat.locator('[aria-live="polite"]');
  const reply = "Erledigt: Der Status ist jetzt „Offen“.";
  const states = new Set<string>();
  const proposal = chat.getByText("Vorgeschlagene Änderungen");
  // The live bubble disappears when the answer is complete: read it with a short timeout, so a
  // read that races its removal cannot wait forever, and bound the whole loop.
  const deadline = Date.now() + 30_000;
  while (!(await proposal.isVisible())) {
    expect(
      Date.now(),
      "the chat answer did not complete within 30 s",
    ).toBeLessThan(deadline);
    const text = (
      await live.innerText({ timeout: 200 }).catch(() => "")
    ).trim();
    if (text.startsWith("Erledigt")) states.add(text);
    await page.waitForTimeout(10);
  }
  expect(states.size).toBeGreaterThan(1);
  for (const state of states) expect(reply.startsWith(state)).toBe(true);
  await expect(chat.getByText(reply)).toBeVisible();
  // The proposal card (0.8.0): one row per field with the previous and the new value.
  const card = chat.getByRole("region", { name: "Vorgeschlagene Änderungen" });
  await expect(card.getByRole("row", { name: /^Status/ })).toContainText("Offen");
  await expect(card.getByText("offen", { exact: true })).toBeVisible();
  await card.getByRole("button", { name: "Übernehmen" }).click();
  await expect(card.getByText("übernommen (Revision 2)")).toBeVisible();

  // A manual change → revision 3; the history shows what changed.
  await form
    .getByLabel("Titel", { exact: true })
    .fill("Rechnung 4711 Musterbank November");
  await form
    .getByRole("button", { name: "Als neue Revision speichern" })
    .click();
  await expect(form.getByText("Als Revision 3 gespeichert.")).toBeVisible();
  await form.getByText("3 Revisionen").click();
  await form.getByText(/Revision 3 – .* – von Hand/).click();
  await expect(
    form.getByText("Änderungen gegenüber Revision 2:").locator(".."),
  ).toContainText(
    "Titel: Rechnung 4711 Musterbank → Rechnung 4711 Musterbank November",
  );

  // Explicit approval: the dialog shows what differs from the AI result.
  await form.getByRole("button", { name: "Freigeben…" }).click();
  const dialog = page.getByRole("dialog");
  await expect(
    dialog.getByRole("region", {
      name: "Geändert gegenüber dem KI-Vorschlag (Revision 2)",
    }),
  ).toContainText(
    "Titel: Rechnung 4711 Musterbank → Rechnung 4711 Musterbank November",
  );
  await dialog.getByRole("button", { name: "Revision 3 freigeben" }).click();
  await expect(form.getByText(/Freigegeben: Revision 3/)).toBeVisible();

  // Transfer, and check the result in Paperless-ngx itself.
  await form.getByRole("button", { name: "An Paperless übertragen" }).click();
  const done = form.getByText(/In Paperless-ngx als Dokument #\d+/);
  await expect(done).toBeVisible({ timeout: 180_000 });
  const number = Number(/#(\d+)/.exec(await done.innerText())?.[1]);
  const document = await paperless(`/api/documents/${String(number)}/`);
  expect(document.title).toBe("Rechnung 4711 Musterbank November");
  expect(document.created).toBe("2026-11-30");
  expect(document.correspondent).toBe(
    await paperlessId("correspondents", "Musterbank AG"),
  );
  expect(document.document_type).toBe(
    await paperlessId("document_types", "Rechnung"),
  );
  expect(document.tags).toEqual([await paperlessId("tags", "Bank")]);
  const fields = document.custom_fields as { field: number; value: unknown }[];
  expect(fields).toContainEqual({
    field: await paperlessId("custom_fields", "Betrag"),
    value: "EUR12.50",
  });
  expect(fields.map((f) => f.field)).toContain(
    await paperlessId("custom_fields", "Status"),
  );
});
