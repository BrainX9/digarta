/** Name of the header the backend expects on state-changing requests (ADR-0004). */
export const CSRF_HEADER = "X-CSRF-Token";

// `__Host-` prefix over HTTPS; the plain name in development without TLS.
const CSRF_COOKIES = ["__Host-digarta_csrf", "digarta_csrf"];

/** The per-session CSRF token from its (non-HttpOnly) cookie, if signed in. */
export function readCsrfToken(cookies: string = document.cookie): string | undefined {
  for (const part of cookies.split(";")) {
    const [rawName, ...rest] = part.trim().split("=");
    if (rawName && CSRF_COOKIES.includes(rawName)) {
      const value = rest.join("=");
      if (value) return decodeURIComponent(value);
    }
  }
  return undefined;
}
