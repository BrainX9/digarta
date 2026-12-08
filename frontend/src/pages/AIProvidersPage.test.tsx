import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ModelInfo, ProviderInfo } from "@/api/client";
import { CSRF_HEADER } from "@/api/csrf";
import { ALICE, json, META, mockApi, renderApp } from "@/test/render";

const ADMIN = { ...ALICE, role: "admin" } as const;
const ID = "0190a000-0000-7000-8000-0000000000d1";
const URL_BASE = "/api/v1/admin/ai-providers";

const MODEL: ModelInfo = {
  id: "0190a000-0000-7000-8000-0000000000e1",
  name: "qwen2.5:0.5b",
  display_name: "Qwen klein",
  enabled: true,
  structured_output: "json_schema",
  context_tokens: 32768,
  max_output_tokens: 1024,
  timeout_seconds: 120,
  privacy_class: null,
  text_enabled: true,
  ocr_enabled: false,
};

function provider(overrides: Partial<ProviderInfo> = {}): ProviderInfo {
  return {
    id: ID,
    name: "Heim",
    kind: "ollama",
    base_url: "http://ollama:11434",
    external: false,
    enabled: true,
    has_api_key: false,
    models: [],
    created_at: "2026-12-03T09:00:00Z",
    updated_at: "2026-12-03T09:00:00Z",
    target_status: null,
    ...overrides,
  };
}

type Handlers = Parameters<typeof mockApi>[0];

function api(list: () => ProviderInfo[], extra: Handlers = {}, me: object = ADMIN) {
  document.cookie = "digarta_csrf=csrf-123; path=/";
  return mockApi({
    "GET /api/v1/auth/me": () => json(me),
    "GET /api/v1/meta": () => json(META),
    [`GET ${URL_BASE}`]: () => json(list()),
    "GET /api/v1/admin/settings/ai": () =>
      json({
        external_enabled: true,
        default_document_class: 1,
        updated_at: null,
        updated_by: null,
      }),
    ...extra,
  });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("AI providers page", () => {
  it("is in the navigation for admins only", async () => {
    api(() => []);
    const { router } = await renderApp("/");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("link", { name: "Administration" }));
    expect(router.state.location.pathname).toBe("/admin/paperless");
    await user.click(screen.getByRole("link", { name: "AI providers" }));
    expect(router.state.location.pathname).toBe("/admin/ai-providers");
    expect(await screen.findByText("No AI provider has been set up yet.")).toBeInTheDocument();
  });

  it("tells users that only admins manage providers", async () => {
    api(() => [], {}, ALICE);
    await renderApp("/ai-providers");
    expect(await screen.findByText("Only administrators can open this area.")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Administration" })).not.toBeInTheDocument();
  });

  it("adds a provider with an API key and shows a reachability hint", async () => {
    let list: ProviderInfo[] = [];
    const requests = api(() => list, {
      [`POST ${URL_BASE}`]: () => {
        list = [provider({ kind: "openai_compatible", external: true, has_api_key: true })];
        return json({ ...list[0], target_status: "unresolvable" }, 201);
      },
    });
    await renderApp("/ai-providers");
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Name"), "Heim");
    await user.selectOptions(screen.getByLabelText("Type"), "OpenAI-compatible");
    expect(screen.getByText(/including \/v1/)).toBeInTheDocument();
    await user.type(screen.getByLabelText("Address"), "https://api.example/v1");
    await user.type(screen.getByLabelText("API key (optional)"), "secret-key");
    await user.click(screen.getByLabelText(/External provider/));
    await user.click(screen.getByRole("button", { name: "Add provider" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("host name could not be found");
    const post = requests.find((r) => r.method === "POST");
    expect(post?.headers.get(CSRF_HEADER)).toBe("csrf-123");
    expect(await post?.json()).toEqual({
      name: "Heim",
      kind: "openai_compatible",
      base_url: "https://api.example/v1",
      external: true,
      api_key: "secret-key",
    });
    const card = await screen.findByRole("region", { name: "Heim" });
    expect(within(card).getByText("External")).toBeInTheDocument();
    expect(within(card).getByText("API key stored (encrypted).")).toBeInTheDocument();
    expect(screen.getByLabelText("API key (optional)")).toHaveValue("");
  });

  it("keeps long keys whole and refuses keys above 4096 characters (0.8.0)", async () => {
    let list: ProviderInfo[] = [];
    const requests = api(() => list, {
      [`POST ${URL_BASE}`]: () => {
        list = [provider({ has_api_key: true })];
        return json({ ...list[0], target_status: "ok" }, 201);
      },
    });
    await renderApp("/ai-providers");
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Name"), "Heim");
    await user.type(screen.getByLabelText("Address"), "http://ollama:11434");
    const key = screen.getByLabelText("API key (optional)");
    // Pasting is what users do with long tokens; nothing may be cut.
    await user.click(key);
    await user.paste("k".repeat(4097));
    expect(key).toHaveValue("k".repeat(4097));
    expect(screen.getByRole("alert")).toHaveTextContent("at most 4096 characters");
    await user.click(screen.getByRole("button", { name: "Add provider" }));
    expect(requests.some((r) => r.method === "POST")).toBe(false);

    await user.clear(key);
    await user.paste("k".repeat(800));
    expect(screen.getByText("800 characters")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add provider" }));
    await waitFor(() => {
      expect(requests.some((r) => r.method === "POST")).toBe(true);
    });
    const post = requests.find((r) => r.method === "POST");
    expect(((await post?.json()) as { api_key: string }).api_key).toHaveLength(800);
  });

  it("sets what a model is used for and tests OCR with a synthetic image (0.8.0)", async () => {
    let model = { ...MODEL, privacy_class: 1 as const };
    const requests = api(() => [provider({ models: [model] })], {
      [`PATCH ${URL_BASE}/${ID}/models/${MODEL.id}`]: async (request: Request) => {
        model = { ...model, ...((await request.json()) as object) };
        return json(model);
      },
      [`POST ${URL_BASE}/${ID}/models/${MODEL.id}/ocr-test`]: () =>
        json({ ok: true, text: "DIGARTA OCR TEST Nr. 4711" }),
    });
    await renderApp("/ai-providers");
    const user = userEvent.setup();
    const ocr = await screen.findByLabelText("Text recognition (OCR, image input)");
    expect(screen.getByLabelText("Suggestions and chat")).toBeChecked();
    expect(ocr).not.toBeChecked();
    await user.click(ocr);
    await waitFor(() => {
      expect(requests.some((r) => r.method === "PATCH")).toBe(true);
    });
    const patch = requests.find((r) => r.method === "PATCH");
    expect(await patch?.json()).toEqual({ ocr_enabled: true });
    await user.click(await screen.findByRole("button", { name: "Test OCR" }));
    expect(await screen.findByText(/Recognised: .DIGARTA OCR TEST Nr. 4711./)).toBeInTheDocument();
  });

  it.each([
    [409, "name_taken", "already exists"],
    [503, "encryption_unavailable", "no encryption key"],
    [500, "x", "Something went wrong"],
  ])("explains a failed create (%i)", async (status, detail, message) => {
    api(() => [], { [`POST ${URL_BASE}`]: () => json({ detail }, status) });
    await renderApp("/ai-providers");
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Name"), "Heim");
    await user.type(screen.getByLabelText("Address"), "http://ollama:11434");
    await user.click(screen.getByRole("button", { name: "Add provider" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("confirms a create without problems", async () => {
    api(() => [], {
      [`POST ${URL_BASE}`]: () => json({ ...provider(), target_status: "ok" }, 201),
    });
    await renderApp("/ai-providers");
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Name"), "Heim");
    await user.type(screen.getByLabelText("Address"), "http://ollama:11434");
    await user.click(screen.getByRole("button", { name: "Add provider" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Provider saved.");
  });

  it("fetches models and adds one with limits from the provider", async () => {
    let current = provider();
    const requests = api(() => [current], {
      [`POST ${URL_BASE}/${ID}/discover`]: () =>
        json([
          { name: "qwen2.5:0.5b", context_tokens: 32768, added: false },
          { name: "other", context_tokens: null, added: true },
          { name: "plain", context_tokens: null, added: false },
        ]),
      [`POST ${URL_BASE}/${ID}/models`]: () => {
        current = provider({ models: [MODEL] });
        return json(MODEL, 201);
      },
    });
    await renderApp("/ai-providers");
    const user = userEvent.setup();
    const card = await screen.findByRole("region", { name: "Heim" });
    expect(within(card).getByText("Local")).toBeInTheDocument();
    expect(within(card).getByText("No API key.")).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Fetch models" }));
    expect(await within(card).findByText(/32768 token context/)).toBeInTheDocument();
    expect(within(card).getByText("added")).toBeInTheDocument();
    const add = within(card).getAllByRole("button", { name: "Add" })[0] as HTMLElement;
    await user.click(add);
    const post = requests.find((r) => r.url.endsWith("/models"));
    expect(await post?.json()).toEqual({
      name: "qwen2.5:0.5b",
      context_tokens: 32768,
      max_output_tokens: 2048,
    });
    expect(await within(card).findByText("Qwen klein")).toBeInTheDocument();
    expect(within(card).getByText("32768 context, 1024 output tokens, 120 s")).toBeInTheDocument();
    expect(within(card).getAllByText("added")).toHaveLength(2);
  });

  it("explains a failed model fetch", async () => {
    api(() => [provider()], {
      [`POST ${URL_BASE}/${ID}/discover`]: () => json({ detail: "x" }, 429),
    });
    await renderApp("/ai-providers");
    await userEvent.setup().click(await screen.findByRole("button", { name: "Fetch models" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many checks");
  });

  it("shows when nothing is offered", async () => {
    api(() => [provider()], { [`POST ${URL_BASE}/${ID}/discover`]: () => json([]) });
    await renderApp("/ai-providers");
    await userEvent.setup().click(await screen.findByRole("button", { name: "Fetch models" }));
    expect(await screen.findByText("The provider offers no models.")).toBeInTheDocument();
  });

  it("enables, disables, replaces and removes keys, models and providers", async () => {
    let current = provider({ models: [MODEL], has_api_key: true, enabled: false });
    const requests = api(() => (current.id ? [current] : []), {
      [`PATCH ${URL_BASE}/${ID}`]: async (request) => {
        const body = (await request.json()) as Record<string, unknown>;
        current = {
          ...current,
          ...(body.enabled !== undefined ? { enabled: body.enabled as boolean } : {}),
          has_api_key: body.clear_api_key ? false : current.has_api_key,
        };
        return json(current);
      },
      [`PATCH ${URL_BASE}/${ID}/models/${MODEL.id}`]: () => {
        current = { ...current, models: [{ ...MODEL, enabled: false }] };
        return json(current.models[0]);
      },
      [`DELETE ${URL_BASE}/${ID}/models/${MODEL.id}`]: () => {
        current = { ...current, models: [] };
        return new Response(null, { status: 204 });
      },
      [`DELETE ${URL_BASE}/${ID}`]: () => {
        current = { ...current, id: "" };
        return new Response(null, { status: 204 });
      },
    });
    await renderApp("/ai-providers");
    const user = userEvent.setup();
    const card = await screen.findByRole("region", { name: "Heim" });
    expect(within(card).getByText("Disabled")).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Enable" }));
    await user.type(within(card).getByLabelText("New API key"), "new-key");
    await user.click(within(card).getByRole("button", { name: "Save key" }));
    expect(within(card).getByLabelText("New API key")).toHaveValue("");
    await user.click(within(card).getByRole("button", { name: "Remove API key" }));
    expect(await within(card).findByText("No API key.")).toBeInTheDocument();
    const row = within(card).getByRole("row", { name: /Qwen klein/ });
    await user.click(within(row).getByRole("button", { name: "Disable" }));
    expect(await within(card).findAllByText("Disabled")).toHaveLength(1);
    await user.click(within(card).getByRole("button", { name: "Remove Qwen klein" }));
    await user.click(within(card).getByRole("button", { name: "Delete" }));
    await user.click(within(card).getByRole("button", { name: "Cancel" }));
    await user.click(within(card).getByRole("button", { name: "Delete" }));
    expect(screen.getByText("Delete Heim and its models?")).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Delete" }));
    expect(await screen.findByText("No AI provider has been set up yet.")).toBeInTheDocument();
    const keyUpdate = requests.find((r) => r.method === "PATCH" && r.url.endsWith(ID));
    expect(await keyUpdate?.json()).toEqual({ enabled: true, clear_api_key: false });
  });

  it("classifies models and sets the class of new documents", async () => {
    let models = [MODEL];
    const bodies: unknown[] = [];
    let settingsFail = false;
    api(() => [provider({ models })], {
      [`PATCH ${URL_BASE}/${ID}/models/${MODEL.id}`]: async (request: Request) => {
        const body = (await request.json()) as { privacy_class?: 1 | 2 | 3; unclassify?: boolean };
        bodies.push(body);
        models = [
          { ...MODEL, privacy_class: body.unclassify ? null : (body.privacy_class ?? null) },
        ];
        return json(models[0]);
      },
      "PUT /api/v1/admin/settings/ai": async (request: Request) => {
        bodies.push(await request.json());
        if (settingsFail) return json({ detail: "x" }, 500);
        return json({
          external_enabled: true,
          default_document_class: 2,
          updated_at: null,
          updated_by: null,
        });
      },
    });
    await renderApp("/admin/ai-providers");
    const user = userEvent.setup();
    expect(await screen.findByText(/Not classified/, { selector: "span" })).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Privacy class of Qwen klein"), "1");
    expect(bodies.at(-1)).toEqual({ privacy_class: 1 });
    expect(await screen.findAllByText("Class 1 · high protection")).not.toHaveLength(0);
    await user.selectOptions(screen.getByLabelText("Privacy class of Qwen klein"), "");
    expect(bodies.at(-1)).toEqual({ unclassify: true });
    await user.selectOptions(screen.getByLabelText("Class of new uploads"), "2");
    expect(bodies.at(-1)).toEqual({ default_document_class: 2 });
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    settingsFail = true;
    await user.selectOptions(screen.getByLabelText("Class of new uploads"), "3");
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });

  it("changes the limits of a model, for example for a reasoning model", async () => {
    let models = [MODEL];
    const bodies: unknown[] = [];
    api(() => [provider({ models })], {
      [`PATCH ${URL_BASE}/${ID}/models/${MODEL.id}`]: async (request: Request) => {
        const body = (await request.json()) as {
          context_tokens: number;
          max_output_tokens: number;
          timeout_seconds: number;
        };
        bodies.push(body);
        if (body.max_output_tokens >= body.context_tokens) {
          return json({ detail: "invalid_limits" }, 422);
        }
        models = [{ ...MODEL, ...body }];
        return json(models[0]);
      },
    });
    await renderApp("/admin/ai-providers");
    const user = userEvent.setup();
    await user.click(
      await screen.findByRole("button", { name: "Change the limits of Qwen klein" }),
    );
    await user.clear(screen.getByLabelText("Output (tokens)"));
    await user.type(screen.getByLabelText("Output (tokens)"), "999999");
    await user.clear(screen.getByLabelText("Context (tokens)"));
    await user.type(screen.getByLabelText("Context (tokens)"), "1000");
    await user.click(screen.getByRole("button", { name: "Save limits" }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    await user.clear(screen.getByLabelText("Context (tokens)"));
    await user.type(screen.getByLabelText("Context (tokens)"), "32768");
    await user.clear(screen.getByLabelText("Output (tokens)"));
    await user.type(screen.getByLabelText("Output (tokens)"), "8192");
    await user.click(screen.getByRole("button", { name: "Save limits" }));
    expect(bodies.at(-1)).toEqual({
      context_tokens: 32768,
      max_output_tokens: 8192,
      timeout_seconds: MODEL.timeout_seconds,
    });
    expect(await screen.findByText(/32768 context, 8192 output tokens/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save limits" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Change the limits of Qwen klein" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByLabelText("Output (tokens)")).not.toBeInTheDocument();
  });

  it("shows load and network errors", async () => {
    api(() => [provider()], {
      [`POST ${URL_BASE}/${ID}/discover`]: () => {
        throw new Error("offline");
      },
    });
    await renderApp("/ai-providers");
    await userEvent.setup().click(await screen.findByRole("button", { name: "Fetch models" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong");
  });

  it("shows a load error", async () => {
    mockApi({
      "GET /api/v1/auth/me": () => json(ADMIN),
      "GET /api/v1/meta": () => json(META),
      [`GET ${URL_BASE}`]: () => json({ detail: "x" }, 500),
    });
    await renderApp("/ai-providers");
    expect(await screen.findByText("The AI providers could not be loaded.")).toBeInTheDocument();
  });
});

describe("kill switch for external providers", () => {
  it("blocks after confirmation and allows again", async () => {
    let enabled = true;
    const requests = api(() => [provider({ external: true, name: "Cloud" })], {
      "GET /api/v1/admin/settings/ai": () =>
        json({
          external_enabled: enabled,
          updated_at: enabled ? null : "2026-12-03T10:00:00Z",
          updated_by: null,
        }),
      "PUT /api/v1/admin/settings/ai": async (request) => {
        enabled = ((await request.json()) as { external_enabled: boolean }).external_enabled;
        return json({ external_enabled: enabled, updated_at: null, updated_by: null });
      },
    });
    await renderApp("/ai-providers");
    const user = userEvent.setup();
    const card = await screen.findByRole("region", { name: "External AI providers" });
    expect(within(card).getByText(/Allowed: users may choose/)).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Block external providers" }));
    await user.click(within(card).getByRole("button", { name: "Cancel" }));
    await user.click(within(card).getByRole("button", { name: "Block external providers" }));
    expect(within(card).getByText("Block all external providers now?")).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Block now" }));
    expect(
      await within(card).findByText(/Blocked by the kill switch: no document text/),
    ).toBeInTheDocument();
    expect(within(card).getByText(/Last changed:/)).toBeInTheDocument();
    const cloud = screen.getByRole("region", { name: "Cloud" });
    expect(within(cloud).getByText("Blocked by the kill switch")).toBeInTheDocument();
    await user.click(within(card).getByRole("button", { name: "Allow external providers again" }));
    expect(await within(card).findByText(/Allowed: users may choose/)).toBeInTheDocument();
    const put = requests.find((r) => r.method === "PUT");
    expect(put?.headers.get(CSRF_HEADER)).toBe("csrf-123");
  });

  it("reports a failed switch", async () => {
    api(() => [], {
      "PUT /api/v1/admin/settings/ai": () => json({ detail: "x" }, 500),
    });
    await renderApp("/ai-providers");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Block external providers" }));
    await user.click(screen.getByRole("button", { name: "Block now" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong");
  });
});
