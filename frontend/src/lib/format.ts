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
