import { describe, expect, it } from "vitest";

import { csrfMiddleware } from "./client";
import { CSRF_HEADER, readCsrfToken } from "./csrf";

type OnRequest = NonNullable<typeof csrfMiddleware.onRequest>;

async function run(method: string): Promise<Request> {
  const request = new Request("https://digarta.test/api/v1/auth/logout", { method });
  const onRequest = csrfMiddleware.onRequest as OnRequest;
  const result = await onRequest({ request } as Parameters<OnRequest>[0]);
  return result as Request;
}

describe("readCsrfToken", () => {
  it("reads the __Host- cookie used over HTTPS", () => {
    expect(readCsrfToken("a=1; __Host-digarta_csrf=tok%3Den; b=2")).toBe("tok=en");
  });

  it("reads the plain cookie used in development", () => {
    expect(readCsrfToken("digarta_csrf=abc")).toBe("abc");
  });

  it("returns undefined without a token", () => {
    expect(readCsrfToken("other=1")).toBeUndefined();
    expect(readCsrfToken("digarta_csrf=")).toBeUndefined();
    expect(readCsrfToken("")).toBeUndefined();
  });
});

describe("csrfMiddleware", () => {
  it("adds the token to state-changing requests", async () => {
    document.cookie = "digarta_csrf=secret-token; path=/";
    expect((await run("POST")).headers.get(CSRF_HEADER)).toBe("secret-token");
    expect((await run("DELETE")).headers.get(CSRF_HEADER)).toBe("secret-token");
  });

  it("does not add the token to safe requests", async () => {
    document.cookie = "digarta_csrf=secret-token; path=/";
    expect((await run("GET")).headers.get(CSRF_HEADER)).toBeNull();
  });

  it("sends no header when signed out", async () => {
    expect((await run("POST")).headers.get(CSRF_HEADER)).toBeNull();
  });
});
