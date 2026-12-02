# DIGARTA frontend

React, TypeScript, Vite, Tailwind CSS and shadcn/ui. The production build is served by the
backend (`DIGARTA_STATIC_DIR`); there is no separate frontend container (ADR-0006).

## Development

Requirements: Node.js 26 (`.nvmrc`) and pnpm (version from `package.json`, `packageManager`).

```sh
cd frontend
pnpm install
pnpm dev            # http://127.0.0.1:5173, proxies /api to the backend on 127.0.0.1:8030
```

Run the backend with `DIGARTA_ENVIRONMENT=development` and `DIGARTA_COOKIE_SECURE=false`
(see `backend/README.md` or `compose.dev.yaml`).

## Checks

```sh
pnpm lint           # ESLint (typescript-eslint strict, react-hooks, jsx-a11y)
pnpm format:check   # Prettier
pnpm typecheck      # tsc --noEmit
pnpm coverage       # Vitest + Testing Library, coverage ≥ 70 %
```

`scripts/checks.sh frontend` from the repository root runs all of them like CI.

## API client

`src/api/openapi.json` and `src/api/schema.d.ts` are generated from the backend and checked
in. After changing an endpoint or schema in the backend, regenerate both and commit them:

```sh
pnpm api:generate   # needs uv; runs `digarta openapi` and openapi-typescript
```

CI (`API client up to date`) fails when the checked-in files differ from the backend.

The only exception to the typed client is the file upload (`src/api/upload.ts`). It uses
`XMLHttpRequest`, because `fetch` cannot report upload progress. It adds the same CSRF header
and maps every status of `POST /api/v1/documents/upload` to a typed result.

## Translations

UI strings live in `src/locales/de.json` and `src/locales/en.json`; both must have the same
keys (enforced by a test). Use `t("section.key")` from `react-i18next`; keys are type-checked.

## Security notes

- The backend sends a strict Content-Security-Policy: no inline scripts or styles, no external
  origins. Do not add CDNs, inline `<script>` tags or `style` attributes in HTML.
- State-changing requests carry the CSRF token automatically (`src/api/client.ts`).
- Redirect targets after login are limited to paths inside the app.
- **PDF preview (#23):** PDF.js is loaded on demand in its own chunk (`src/lib/pdf.ts`), and its worker is a same-origin asset. Only the core renderer draws pages onto `<canvas>`: no viewer, no text or annotation layer (links in PDFs are not clickable), `enableScripting: false`, `enableXfa: false` and `useWasm: false`. The strict CSP therefore needs no `unsafe-eval`, `wasm-unsafe-eval` or `blob:`. The `vendor` chunk excludes `pdfjs-dist` (`vite.config.ts`).
