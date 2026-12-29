/** The width of header, content and footer: wide pages up to 1920 px, all others as before. */
export function containerClass(wide: boolean): string {
  return wide ? "max-w-[120rem]" : "max-w-5xl";
}

/** Filter fields side by side as far as they fit, without fixed breakpoints (0.9.0). */
export const FILTER_GRID_CLASS = "grid gap-3 grid-cols-[repeat(auto-fill,minmax(12rem,1fr))]";

/** Long titles (for example file names without spaces) wrap instead of widening the table. */
export const TITLE_CELL_CLASS = "min-w-48 [overflow-wrap:anywhere]";
