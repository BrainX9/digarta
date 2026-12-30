import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate, useParams } from "react-router";

import {
  FIELD_ROLES,
  invoiceQueryKey,
  invoicesQueryKey,
  saveInvoice,
  toMonetary,
  useInvoice,
  type FieldDefinition,
  type InvoiceDetail,
} from "@/api/invoices";
import { PdfPreview } from "@/components/PdfPreview";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const SELECT_CLASS =
  "flex h-10 w-full rounded-md border border-slate-300 bg-white px-3 text-sm text-slate-900";

type Values = Record<number, unknown>;

/** Edit an invoice and write it back to Paperless-ngx (FR-59, ADR-0013). */
export function InvoiceEditPage() {
  const { instanceId = "", paperlessId = "" } = useParams();
  const { t } = useTranslation();
  const invoice = useInvoice(instanceId, paperlessId);
  const queryClient = useQueryClient();

  if (invoice.isPending) return <p className="text-sm text-slate-600">{t("status.loading")}</p>;
  const data = invoice.data;
  if (!data || "error" in data) {
    const code = data && "error" in data ? data.error : "error";
    return (
      <Card>
        <p role="alert" className="text-sm text-red-800">
          {t(`invoices.edit.errors.${code}`, { defaultValue: t("invoices.edit.errors.error") })}
        </p>
        <Link to="/invoices" className="mt-3 inline-block text-sm text-blue-900 underline">
          {t("invoices.edit.back")}
        </Link>
      </Card>
    );
  }
  // 0.10.0: invoice details and the document side by side on wide screens, stacked below.
  return (
    // min-w-0: a wide PDF page scrolls inside its card instead of widening the page.
    <div className="grid gap-6 xl:grid-cols-2 xl:items-start [&>*]:min-w-0">
      <InvoiceForm
        key={data.modified}
        invoice={data}
        onReload={() =>
          void queryClient.invalidateQueries({
            queryKey: invoiceQueryKey(instanceId, paperlessId),
          })
        }
      />
      {/* Outside the form: saving or reloading the invoice does not load the document again. */}
      <InvoiceDocument invoice={data} />
    </div>
  );
}

/** The invoice document from Paperless-ngx next to the form (0.10.0). */
function InvoiceDocument({ invoice }: { invoice: InvoiceDetail }) {
  const { t } = useTranslation();
  const link = (
    <a
      className="text-sm text-blue-900 underline"
      href={invoice.paperless_url}
      target="_blank"
      rel="noreferrer noopener"
    >
      {t("invoices.document.open")}
    </a>
  );
  return (
    <Card aria-labelledby="invoice-document" className="xl:sticky xl:top-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 id="invoice-document" className="text-lg font-semibold text-slate-900">
          {t("invoices.document.title")}
        </h2>
        {link}
      </div>
      <div className="mt-3">
        {invoice.preview === "link" ? (
          <p className="text-sm text-slate-700">{t("invoices.document.linkOnly")}</p>
        ) : (
          <PdfPreview
            url={`/api/v1/invoices/${invoice.instance_id}/${String(invoice.paperless_id)}/document`}
            fullscreen
            errorText={(status) =>
              t(
                status === 415
                  ? "invoices.document.errors.unsupported"
                  : status === 404
                    ? "invoices.document.errors.notFound"
                    : "invoices.document.errors.error",
              )
            }
          />
        )}
      </div>
    </Card>
  );
}

function InvoiceForm({ invoice, onReload }: { invoice: InvoiceDetail; onReload: () => void }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const initial: Values = Object.fromEntries(invoice.custom_fields.map((f) => [f.field, f.value]));
  const [values, setValues] = useState<Values>(initial);
  const [correspondent, setCorrespondent] = useState<number | null>(invoice.correspondent);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<{ code: string; errors: string[] } | null>(null);

  const definitions = new Map(invoice.field_definitions.map((d) => [d.id, d]));
  const invoiceIds = FIELD_ROLES.map((role) => invoice.invoice_fields[role]).filter(
    (id): id is number => typeof id === "number",
  );
  const others = invoice.custom_fields.map((f) => f.field).filter((id) => !invoiceIds.includes(id));

  async function onSave() {
    setBusy(true);
    setProblem(null);
    const fields = Object.entries(values)
      .map(([field, value]) => ({ field: Number(field), value }))
      .filter((f) => f.field in initial || f.value !== null);
    const result = await saveInvoice(invoice.instance_id, invoice.paperless_id, {
      modified: invoice.modified,
      correspondent,
      custom_fields: fields,
    });
    setBusy(false);
    if (result.kind === "ok") {
      await queryClient.invalidateQueries({ queryKey: invoicesQueryKey });
      void navigate("/invoices");
      return;
    }
    setProblem(
      result.kind === "invalid"
        ? { code: "invalid_metadata", errors: result.errors.map((e) => e.code) }
        : { code: result.code, errors: [] },
    );
  }

  function field(id: number, label?: string) {
    const definition = definitions.get(id);
    return (
      <FieldInput
        key={id}
        id={id}
        label={label ?? definition?.name ?? `#${String(id)}`}
        definition={definition}
        value={values[id] ?? null}
        onChange={(value) => {
          setValues({ ...values, [id]: value });
        }}
      />
    );
  }

  return (
    <Card>
      <Link to="/invoices" className="text-sm text-blue-900 underline">
        {t("invoices.edit.back")}
      </Link>
      <CardTitle className="mt-2">{invoice.title}</CardTitle>
      <p className="mt-1 text-sm text-slate-600">
        {!invoice.single_instance && `${invoice.instance_name} · `}
        <a className="underline" href={invoice.paperless_url} target="_blank" rel="noreferrer">
          {t("invoices.edit.openInPaperless")}
        </a>
      </p>
      <div className="mt-4 grid gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <Label htmlFor="invoice-correspondent">{t("invoices.columns.correspondent")}</Label>
          <select
            id="invoice-correspondent"
            className={SELECT_CLASS}
            value={correspondent ?? ""}
            onChange={(event) => {
              setCorrespondent(event.target.value ? Number(event.target.value) : null);
            }}
          >
            <option value="">{t("invoices.settings.none")}</option>
            {invoice.correspondents.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        </div>
        {FIELD_ROLES.map((role) => {
          const id = invoice.invoice_fields[role];
          if (typeof id !== "number") return null;
          // The invoice field (0.10.0) keeps the name the admin gave it in Paperless-ngx.
          return role === "invoice" ? field(id) : field(id, t(`invoices.fields.${role}`));
        })}
      </div>
      {others.length > 0 && (
        <>
          <h3 className="mt-6 text-sm font-medium text-slate-900">
            {t("invoices.edit.otherFields")}
          </h3>
          <div className="mt-2 grid gap-3 sm:grid-cols-2">{others.map((id) => field(id))}</div>
        </>
      )}
      <div className="mt-6 flex gap-2">
        <Button type="button" disabled={busy} onClick={() => void onSave()}>
          {t("invoices.edit.save")}
        </Button>
        <Button
          type="button"
          variant="ghost"
          onClick={() => {
            void navigate("/invoices");
          }}
        >
          {t("invoices.edit.cancel")}
        </Button>
      </div>
      {problem && (
        <div role="alert" className="mt-3 rounded-md bg-red-50 p-3 text-sm text-red-800">
          <p>
            {t(`invoices.edit.errors.${problem.code}`, {
              defaultValue: t("invoices.edit.errors.error"),
            })}
          </p>
          {problem.errors.length > 0 && (
            <ul className="list-disc pl-5">
              {problem.errors.map((code, index) => (
                <li key={`${code}-${String(index)}`}>
                  {t(`metadata.fieldErrors.${code}`, { defaultValue: code })}
                </li>
              ))}
            </ul>
          )}
          {problem.code === "conflict" && (
            <Button type="button" size="sm" variant="outline" className="mt-2" onClick={onReload}>
              {t("invoices.edit.reload")}
            </Button>
          )}
        </div>
      )}
    </Card>
  );
}

function FieldInput({
  id,
  label,
  definition,
  value,
  onChange,
}: {
  id: number;
  label: string;
  definition: FieldDefinition | undefined;
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  const { t } = useTranslation();
  const htmlId = `invoice-field-${String(id)}`;
  const type = definition?.data_type;
  let control;
  if (type === "boolean") {
    control = (
      <select
        id={htmlId}
        className={SELECT_CLASS}
        value={value === true ? "yes" : value === false ? "no" : ""}
        onChange={(event) => {
          onChange(event.target.value === "" ? null : event.target.value === "yes");
        }}
      >
        <option value="">–</option>
        <option value="yes">{t("metadata.yes")}</option>
        <option value="no">{t("metadata.no")}</option>
      </select>
    );
  } else if (type === "select") {
    control = (
      <select
        id={htmlId}
        className={SELECT_CLASS}
        value={typeof value === "string" ? value : ""}
        onChange={(event) => {
          onChange(event.target.value || null);
        }}
      >
        <option value="">–</option>
        {(definition?.options ?? []).map((option) => (
          <option key={option.id} value={option.id}>
            {option.label}
          </option>
        ))}
      </select>
    );
  } else {
    const text =
      typeof value === "string" || typeof value === "number"
        ? String(value)
        : Array.isArray(value)
          ? value.join(", ")
          : "";
    control = (
      <Input
        id={htmlId}
        type={type === "date" ? "date" : "text"}
        defaultValue={text}
        onBlur={(event) => {
          const raw = event.target.value;
          if (type === "monetary") onChange(toMonetary(raw));
          else if (type === "integer") onChange(raw ? Number.parseInt(raw, 10) : null);
          else if (type === "float") onChange(raw ? Number(raw.replace(",", ".")) : null);
          else if (type === "documentlink")
            onChange(
              raw
                .split(",")
                .map((part) => Number(part.trim()))
                .filter((n) => Number.isInteger(n) && n > 0),
            );
          else onChange(raw || null);
        }}
      />
    );
  }
  return (
    <div className="space-y-1">
      <Label htmlFor={htmlId}>{label}</Label>
      {control}
    </div>
  );
}
