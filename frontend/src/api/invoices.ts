import { useQuery } from "@tanstack/react-query";

import { api } from "./client";
import type { components } from "./schema";

export type InvoiceSettingsInfo = components["schemas"]["InvoiceSettingsInfo"];
export type InvoiceFields = components["schemas"]["InvoiceFields"];
export type FieldRole = keyof InvoiceFields;
export const FIELD_ROLES: FieldRole[] = ["paid", "payment_method", "amount", "paid_on"];
export const FIELD_TYPES: Record<FieldRole, string> = {
  paid: "boolean",
  payment_method: "select",
  amount: "monetary",
  paid_on: "date",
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
export type InvoiceFilter = {
  paid: "all" | "open" | "paid";
  correspondent?: number | undefined;
  document_type?: number | undefined;
  instance?: string | undefined;
};

export const invoicesQueryKey = ["invoices"] as const;

export function useInvoices(filter: InvoiceFilter) {
  return useQuery({
    queryKey: [...invoicesQueryKey, filter],
    queryFn: async (): Promise<InvoiceList> => {
      const query: Record<string, string | number> = { paid: filter.paid };
      if (filter.correspondent !== undefined) query.correspondent = filter.correspondent;
      if (filter.document_type !== undefined) query.document_type = filter.document_type;
      if (filter.instance !== undefined) query.instance = filter.instance;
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
