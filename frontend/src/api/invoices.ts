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
