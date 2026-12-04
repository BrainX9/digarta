/** A Paperless-ngx monetary value ("EUR12.50", "12.50") as localised currency text. */
export function formatMoney(value: string | null | undefined, locale: string): string {
  if (!value) return "–";
  const match = /^([A-Z]{3})?(-?\d+(?:\.\d+)?)$/.exec(value);
  if (!match) return value;
  const amount = Number(match[2]);
  return match[1]
    ? new Intl.NumberFormat(locale, { style: "currency", currency: match[1] }).format(amount)
    : new Intl.NumberFormat(locale, { minimumFractionDigits: 2 }).format(amount);
}

const UNITS = ["B", "KB", "MB", "GB"] as const;

/** Human-readable size with binary steps (1 KB = 1024 B), localised number format. */
export function formatBytes(bytes: number, locale: string): string {
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const number = new Intl.NumberFormat(locale, { maximumFractionDigits: unit === 0 ? 0 : 1 });
  return `${number.format(value)} ${UNITS[unit] ?? "B"}`;
}
