import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { I18nextProvider } from "react-i18next";
import { createMemoryRouter, RouterProvider } from "react-router";
import { vi } from "vitest";

import i18n, { initI18n } from "@/i18n";
import { routes } from "@/routes";

export const ALICE = {
  id: "0190a000-0000-7000-8000-000000000001",
  username: "alice",
  display_name: "Alice Example",
  role: "user",
} as const;

export const META = {
  version: "0.1.0",
  source_url: "https://example.org/digarta",
  upload_max_bytes: 100 * 1024 * 1024,
} as const;

export const NO_DOCUMENTS = { items: [], next_before: null } as const;

type Handler = (request: Request) => Response | Promise<Response>;

export function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

/** Replaces fetch; unhandled requests fail the test loudly. Returns the recorded requests. */
export function mockApi(routes: Record<string, Handler>): Request[] {
  const requests: Request[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: Request) => {
      requests.push(input.clone());
      const path = new URL(input.url).pathname;
      // The documents page loads the list; tests that do not care get an empty one. The
      // document page also asks for OCR models and the OCR run (0.8.0): none by default.
      const route = `${input.method} ${path}`;
      const handler =
        routes[route] ??
        (route === "GET /api/v1/documents"
          ? () => json(NO_DOCUMENTS)
          : route === "GET /api/v1/ai/ocr-models"
            ? () => json([])
            : /^GET \/api\/v1\/documents\/[^/]+\/ocr$/.test(route)
              ? () => json(null)
              : undefined);
      if (!handler) throw new Error(`unexpected request ${input.method} ${path}`);
      return handler(input);
    }),
  );
  return requests;
}

/** Default backend: not signed in, meta available. */
export function anonymousApi(extra: Record<string, Handler> = {}): Request[] {
  return mockApi({
    "GET /api/v1/auth/me": () => json({ detail: "not authenticated" }, 401),
    "GET /api/v1/meta": () => json(META),
    ...extra,
  });
}

export async function renderApp(path = "/", state?: unknown) {
  await initI18n();
  await i18n.changeLanguage("en");
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter(routes, { initialEntries: [{ pathname: path, state }] });
  const view = render(
    <I18nextProvider i18n={i18n}>
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </I18nextProvider>,
  );
  return { ...view, router, queryClient };
}
