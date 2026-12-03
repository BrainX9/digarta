import createClient, { type Middleware } from "openapi-fetch";

import { CSRF_HEADER, readCsrfToken } from "./csrf";
import type { components, paths } from "./schema";

export type CurrentUser = components["schemas"]["CurrentUser"];
export type InstanceMeta = components["schemas"]["InstanceMeta"];
export type ApiKeyInfo = components["schemas"]["ApiKeyInfo"];
export type CreatedApiKey = components["schemas"]["CreatedApiKey"];
export type DocumentInfo = components["schemas"]["DocumentInfo"];
export type DocumentState = components["schemas"]["DocumentState"];
export type UploadedDocument = components["schemas"]["UploadedDocument"];
export type PaperlessOverview = components["schemas"]["PaperlessOverview"];
export type UserInstanceInfo = components["schemas"]["UserInstanceInfo"];
export type ConnectionInfo = components["schemas"]["ConnectionInfo"];
export type AdminInstanceInfo = components["schemas"]["AdminInstanceInfo"];
export type PaperlessMetadataView = components["schemas"]["PaperlessMetadataView"];
export type RevisionInfo = components["schemas"]["RevisionInfo"];
export type RevisionContent = components["schemas"]["RevisionContent"];
export type FieldErrorInfo = components["schemas"]["FieldErrorInfo"];
export type ProviderInfo = components["schemas"]["ProviderInfo"];
export type ModelInfo = components["schemas"]["ModelInfo"];
export type DiscoveredModelInfo = components["schemas"]["DiscoveredModelInfo"];
export type AvailableModel = components["schemas"]["AvailableModel"];

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

/** Adds the CSRF token to every state-changing request. */
export const csrfMiddleware: Middleware = {
  onRequest({ request }) {
    if (!SAFE_METHODS.has(request.method)) {
      const token = readCsrfToken();
      if (token) request.headers.set(CSRF_HEADER, token);
    }
    return request;
  },
};

/** Typed client for the DIGARTA API; types are generated from the backend's OpenAPI schema. */
export const api = createClient<paths>({
  baseUrl: window.location.origin,
  credentials: "same-origin",
  // Resolved per request (not captured at import), so tests can replace fetch.
  fetch: (request) => globalThis.fetch(request),
});
api.use(csrfMiddleware);
