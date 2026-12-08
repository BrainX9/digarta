/// <reference types="vitest/config" />
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

import { PDFJS_ASSETS, pdfjsAssets } from "./pdfjs-assets.js";

export default defineConfig({
  plugins: [react(), tailwindcss(), pdfjsAssets()],
  // Path of the PDF.js support files for src/lib/pdf.ts (0.8.0).
  define: { __PDFJS_ASSETS__: JSON.stringify(PDFJS_ASSETS) },
  resolve: {
    alias: { "@": "/src" }, // relative to the project root
  },
  build: {
    // No inline scripts: the strict Content-Security-Policy forbids them.
    modulePreload: { polyfill: false },
    assetsInlineLimit: 0,
    sourcemap: false,
    // React, React Router, TanStack Query, i18next and zod together; split further when it grows.
    chunkSizeWarningLimit: 700,
    rolldownOptions: {
      // Libraries change less often than app code: a separate chunk stays cached across releases.
      output: {
        codeSplitting: {
          groups: [
            // PDF.js stays out: it is loaded only on the document page (#23).
            { name: "vendor", test: /^(?!.*[\\/]pdfjs-dist[\\/]).*[\\/]node_modules[\\/]/ },
          ],
        },
      },
    },
  },
  server: {
    // `pnpm dev`: the backend runs on 127.0.0.1:8030 (see frontend/README.md).
    proxy: { "/api": "http://127.0.0.1:8030" },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["src/test/setup.ts"],
    coverage: {
      provider: "v8",
      include: ["src/**/*.{ts,tsx}"],
      exclude: ["src/api/schema.d.ts", "src/main.tsx", "src/test/**"],
      thresholds: { lines: 70, statements: 70, functions: 70, branches: 70 },
    },
  },
});
