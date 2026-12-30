import { keepPreviousData, useQuery } from "@tanstack/react-query";

import { api } from "./client";
import type { components } from "./schema";

export type InvoiceSettingsInfo = components["schemas"]["InvoiceSettingsInfo"];
export type InvoiceFields = components["schemas"]["InvoiceFields"];
export type FieldRole = keyof InvoiceFields;
export const FIELD_ROLES: FieldRole[] = [
  "paid",
  "payment_method",
  "amount",
  "paid_on",
  "due_on",
  "task",
  "invoice",
];
/** Roles DIGARTA can create in Paperless-ngx; the invoice field (0.10.0) is the admin's own. */
export const CREATABLE_ROLES: readonly FieldRole[] = FIELD_ROLES.filter((r) => r !== "invoice");
export const FIELD_TYPES: Record<FieldRole, string> = {
  paid: "boolean",
  payment_method: "select",
  amount: "monetary",
  paid_on: "date",
  due_on: "date",
  task: "boolean",
  invoice: "boolean",
};

export const invoiceSettingsQueryKey = (instanceId: string) =>
  ["admin", "invoice-settings", instanceId] as const;

export function useInvoiceSettings(instanceId: string, enabled: boolean) {
  return useQuery({
    queryKey: invoiceSettingsQueryKey(instanceId),
    enabled,
    queryFn: async (): Promise<InvoiceSettingsInfo> => {
      const { data, response } = await api.GET(
        "/api/v1/admin/paperless-instances/{instance_id}/invoice-settings",
        { params: { path: { instance_id: instanceId } } },
      );
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
  });
}

export type SettingsResult =
  { kind: "ok"; settings: InvoiceSettingsInfo } | { kind: "error"; code: string };

function failure(error: unknown): SettingsResult {
  const detail = (error as { detail?: unknown } | undefined)?.detail;
  return { kind: "error", code: typeof detail === "string" ? detail : "error" };
}

export async function saveInvoiceSettings(
  instanceId: string,
  body: { document_type_ids: number[]; only_open: boolean; fields: InvoiceFields },
): Promise<SettingsResult> {
  try {
    const { data, error } = await api.PUT(
      "/api/v1/admin/paperless-instances/{instance_id}/invoice-settings",
      { params: { path: { instance_id: instanceId } }, body },
    );
    return data ? { kind: "ok", settings: data } : failure(error);
  } catch {
    return { kind: "error", code: "error" };
  }
}

export async function createInvoiceField(
  instanceId: string,
  role: FieldRole,
): Promise<SettingsResult> {
  try {
    const { data, error } = await api.POST(
      "/api/v1/admin/paperless-instances/{instance_id}/invoice-settings/fields/{role}",
      { params: { path: { instance_id: instanceId, role } } },
    );
    return data ? { kind: "ok", settings: data } : failure(error);
  } catch {
    return { kind: "error", code: "error" };
  }
}

export type InvoiceList = components["schemas"]["InvoiceList"];
export type InvoiceItem = components["schemas"]["InvoiceItem"];
export type DueFilter = "all" | "overdue" | "today" | "upcoming" | "none";
export const DUE_FILTERS: DueFilter[] = ["all", "overdue", "today", "upcoming", "none"];
export const PAGE_SIZES = [25, 50, 100] as const;
export type PageSize = (typeof PAGE_SIZES)[number];
export type InvoiceFilter = {
  paid: "all" | "open" | "paid";
  due?: DueFilter | undefined;
  correspondent?: number | undefined;
  document_type?: number | undefined;
  instance?: string | undefined;
};
export type InvoiceQuery = InvoiceFilter & {
  sort: "created" | "due";
  page: number;
  page_size: PageSize;
};

/** The user's calendar day (YYYY-MM-DD in local time) for the due states. */
export function localToday(now: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${String(now.getFullYear())}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export const invoicesQueryKey = ["invoices"] as const;

export function useInvoices(filter: InvoiceQuery, enabled = true) {
  const today = localToday();
  return useQuery({
    queryKey: [...invoicesQueryKey, filter, today],
    enabled,
    placeholderData: keepPreviousData,
    queryFn: async (): Promise<InvoiceList> => {
      const query = {
        paid: filter.paid,
        due: filter.due ?? "all",
        sort: filter.sort,
        page: filter.page,
        page_size: filter.page_size,
        today,
        ...(filter.correspondent !== undefined && { correspondent: filter.correspondent }),
        ...(filter.document_type !== undefined && { document_type: filter.document_type }),
        ...(filter.instance !== undefined && { instance: filter.instance }),
      };
      const { data, response } = await api.GET("/api/v1/invoices", { params: { query } });
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
    refetchInterval: (query) => (query.state.data?.syncs.some((s) => s.syncing) ? 3000 : false),
  });
}

export async function syncInvoices(): Promise<boolean> {
  try {
    const { response } = await api.POST("/api/v1/invoices/sync");
    return response.status === 202;
  } catch {
    return false;
  }
}

export type InvoiceDetail = components["schemas"]["InvoiceDetailInfo"];
export type FieldDefinition = components["schemas"]["FieldDefinition"];

export const invoiceQueryKey = (instanceId: string, paperlessId: string) =>
  ["invoices", "detail", instanceId, paperlessId] as const;

export function useInvoice(instanceId: string, paperlessId: string) {
  return useQuery({
    queryKey: invoiceQueryKey(instanceId, paperlessId),
    queryFn: async (): Promise<InvoiceDetail | { error: string }> => {
      const { data, error, response } = await api.GET(
        "/api/v1/invoices/{instance_id}/{paperless_id}",
        { params: { path: { instance_id: instanceId, paperless_id: Number(paperlessId) } } },
      );
      if (data) return data;
      if (response.status === 404) return { error: "not_found" };
      const detail = (error as { detail?: unknown } | undefined)?.detail;
      return { error: typeof detail === "string" ? detail : "error" };
    },
    staleTime: Infinity,
  });
}

export type SaveResult =
  | { kind: "ok"; invoice: InvoiceDetail }
  | { kind: "invalid"; errors: { field: string; code: string }[] }
  | { kind: "error"; code: string };

export async function saveInvoice(
  instanceId: string,
  paperlessId: number,
  body: {
    modified: string;
    correspondent: number | null;
    custom_fields: { field: number; value: unknown }[];
  },
): Promise<SaveResult> {
  try {
    const { data, error } = await api.PUT("/api/v1/invoices/{instance_id}/{paperless_id}", {
      params: { path: { instance_id: instanceId, paperless_id: paperlessId } },
      body,
    });
    if (data) return { kind: "ok", invoice: data };
    const detail = (error as { detail?: unknown } | undefined)?.detail;
    if (detail && typeof detail === "object" && "errors" in detail) {
      return {
        kind: "invalid",
        errors: (detail as { errors: { field: string; code: string }[] }).errors,
      };
    }
    return { kind: "error", code: typeof detail === "string" ? detail : "error" };
  } catch {
    return { kind: "error", code: "error" };
  }
}

/** "12,50" or "12.5" -> "EUR12.50"; values with a currency code stay as they are. */
export function toMonetary(input: string, currency = "EUR"): string | null {
  const text = input.trim().replace(/\s/g, "");
  if (!text) return null;
  if (/^[A-Z]{3}-?\d+(\.\d{1,2})?$/.test(text)) return text;
  const number = Number(text.replace(",", "."));
  return Number.isFinite(number) ? `${currency}${number.toFixed(2)}` : text;
}

export type InvoiceKey = components["schemas"]["InvoiceKey"];
export type BulkOperation = components["schemas"]["BulkOperationInfo"];
export type BulkAction = BulkOperation["action"];
export type BulkFilter = components["schemas"]["BulkFilter"];

export type BulkStart =
  { kind: "ok"; operation: BulkOperation } | { kind: "error"; code: string; count?: number };

function bulkFailure(error: unknown): BulkStart {
  const detail = (error as { detail?: unknown } | undefined)?.detail;
  if (typeof detail === "string") return { kind: "error", code: detail };
  if (detail && typeof detail === "object" && "code" in detail) {
    const { code, count } = detail as { code: unknown; count?: unknown };
    return {
      kind: "error",
      code: String(code),
      ...(typeof count === "number" && { count }),
    };
  }
  return { kind: "error", code: "error" };
}

/** Start a bulk status change of chosen invoices, or of all filtered ones minus exclusions. */
export async function startBulkOperation(body: {
  action: BulkAction;
  items?: InvoiceKey[];
  filter?: BulkFilter;
  exclude?: InvoiceKey[];
  expected_count: number;
}): Promise<BulkStart> {
  try {
    const { data, error } = await api.POST("/api/v1/invoice-operations", { body });
    return data ? { kind: "ok", operation: data } : bulkFailure(error);
  } catch {
    return { kind: "error", code: "error" };
  }
}

export async function retryBulkOperation(id: string): Promise<BulkStart> {
  try {
    const { data, error } = await api.POST("/api/v1/invoice-operations/{operation_id}/retry", {
      params: { path: { operation_id: id } },
    });
    return data ? { kind: "ok", operation: data } : bulkFailure(error);
  } catch {
    return { kind: "error", code: "error" };
  }
}

export function useBulkOperation(id: string | null) {
  return useQuery({
    queryKey: ["invoices", "operation", id],
    enabled: id !== null,
    queryFn: async (): Promise<BulkOperation> => {
      const { data, response } = await api.GET("/api/v1/invoice-operations/{operation_id}", {
        params: { path: { operation_id: id ?? "" } },
      });
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
    refetchInterval: (query) => (query.state.data?.finished === false ? 1500 : false),
  });
}

export type InvoiceView = components["schemas"]["InvoiceViewInfo"];
export type InvoiceColumn = InvoiceView["columns"][number];
export const invoiceViewQueryKey = ["invoices", "view"] as const;

/** The current user's columns of the invoice list (0.4.0). */
export function useInvoiceView() {
  return useQuery({
    queryKey: invoiceViewQueryKey,
    queryFn: async (): Promise<InvoiceView> => {
      const { data, response } = await api.GET("/api/v1/invoices/view");
      if (!data) throw new Error(`unexpected status ${String(response.status)}`);
      return data;
    },
    staleTime: Infinity,
  });
}

/** Remember the status filter (0.9.0, "all" is the reset); the new view or ``null`` on failure. */
export async function saveInvoiceStatus(
  status: InvoiceFilter["paid"],
): Promise<InvoiceView | null> {
  try {
    const { data } = await api.PUT("/api/v1/invoices/view/status", { body: { status } });
    return data ?? null;
  } catch {
    return null;
  }
}

/** Save the columns (``null`` restores the default); the new view or ``null`` on failure. */
export async function saveInvoiceView(
  columns: InvoiceColumn[] | null,
): Promise<InvoiceView | null> {
  try {
    const { data } = await api.PUT("/api/v1/invoices/view", { body: { columns } });
    return data ?? null;
  } catch {
    return null;
  }
}
