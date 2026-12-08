// Preview of scanned PDFs (0.8.0, topic "Fehler Vorschau API"): pages compressed with CCITT
// fax group 4 and JPEG 2000 need PDF.js's fallback decoders, which DIGARTA serves itself under
// the strict Content-Security-Policy. The scan has a text layer, so no OCR copy replaces it.
import { expect, test } from "@playwright/test";

const USER = { username: "e2e-alice", password: "E2e-User-Password-2026!" };

test("scanned pages (CCITT G4, JPEG 2000) are shown in the preview", async ({ page }) => {
  const problems: string[] = [];
  page.on("console", (message) => {
    if (/nowasm|getJsInstance|Content Security Policy|JpxError|Jbig2Error/i.test(message.text()))
      problems.push(message.text());
  });

  await page.goto("/login");
  await page.getByLabel("Benutzername").fill(USER.username);
  await page.getByLabel("Passwort").fill(USER.password);
  await page.getByRole("button", { name: "Anmelden" }).click();
  await expect(page.getByRole("heading", { name: "Dokumente", exact: true })).toBeVisible();

  await page.locator('input[type="file"]').setInputFiles("fixtures/scan-g4-jpx.pdf");
  await page.getByRole("link", { name: "scan-g4-jpx.pdf" }).first().click();
  await expect(page.getByText("2 Seiten")).toBeVisible({ timeout: 60_000 });

  // Each page canvas must contain the dark frame and text of the scan, not a blank page.
  for (const number of [1, 2]) {
    const figure = page.getByRole("figure", { name: `Seite ${String(number)}` });
    await figure.scrollIntoViewIfNeeded();
    await expect
      .poll(
        async () =>
          figure.locator("canvas").evaluate((canvas: HTMLCanvasElement) => {
            const context = canvas.getContext("2d");
            if (!context || canvas.width === 0) return 0;
            const { data } = context.getImageData(0, 0, canvas.width, canvas.height);
            let dark = 0;
            for (let index = 0; index < data.length; index += 16) {
              if (data[index] < 96 && data[index + 1] < 96 && data[index + 2] < 96) dark += 1;
            }
            return dark;
          }),
        { timeout: 30_000 },
      )
      .toBeGreaterThan(500);
    await expect(figure.getByRole("alert")).toHaveCount(0);
  }
  expect(problems).toEqual([]);
});
