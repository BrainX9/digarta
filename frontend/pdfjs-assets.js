// PDF.js support files (0.8.0): the JavaScript decoders for JBIG2/CCITT fax and JPEG 2000
// images (typical in scans), CMaps and the standard fonts. PDF.js loads them at run time by
// fixed file names, so they are copied unchanged to a versioned path below /assets/ (same
// origin, cached immutably by the backend). No WebAssembly: the CSP stays strict.
// Plain JavaScript because the frontend has no Node.js type definitions.
import { readdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";

const root = dirname(createRequire(import.meta.url).resolve("pdfjs-dist/package.json"));
const version = JSON.parse(readFileSync(join(root, "package.json"), "utf8")).version;

/** URL path of the files, with a trailing slash. */
export const PDFJS_ASSETS = `/assets/pdfjs-${version}/`;

const FILES = [
  "wasm/jbig2_nowasm_fallback.js",
  "wasm/openjpeg_nowasm_fallback.js",
  ...readdirSync(join(root, "cmaps")).map((name) => `cmaps/${name}`),
  ...readdirSync(join(root, "standard_fonts")).map((name) => `standard_fonts/${name}`),
];

/** Vite plugin: emits the files into the build and serves them in the dev server. */
export function pdfjsAssets() {
  return {
    name: "digarta-pdfjs-assets",
    configureServer(server) {
      server.middlewares.use(PDFJS_ASSETS, (request, response, next) => {
        const name = (request.url ?? "").split("?")[0].replace(/^\//, "");
        if (!FILES.includes(name)) {
          next();
          return;
        }
        response.setHeader(
          "Content-Type",
          name.endsWith(".js") ? "text/javascript" : "application/octet-stream",
        );
        response.end(readFileSync(join(root, name)));
      });
    },
    generateBundle() {
      for (const name of FILES) {
        this.emitFile({
          type: "asset",
          fileName: `${PDFJS_ASSETS.slice(1)}${name}`,
          source: readFileSync(join(root, name)),
        });
      }
    },
  };
}
