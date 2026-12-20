/**
 * Putting a request to suppliers, and recording what they answer.
 *
 * Both forms work line by line against the customer's own request, because that is
 * what makes the comparison possible: an offer recorded against a request line can be
 * set beside every other offer on that line and ranked on landed cost. An offer with
 * no line to sit against would be a document on file and nothing more.
 */

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import type { QuotationRequest } from "@/api/types";
import { PartyFinder } from "@/components/finders";
import {
  Alert,
  Button,
  Checkbox,
  Dialog,
  Disclosure,
  Field,
  SectionHeader,
  Select,
  TextArea,
  TextInput,
  useToast,
} from "@/components/primitives";
import { useDetour } from "@/lib/detour";
import { describe, fieldError } from "@/lib/errors";
import { editable, quantity as showQuantity } from "@/lib/format";
import { useCurrency } from "@/lib/session";

const today = () => new Date().toISOString().slice(0, 10);

/* ============================================================ ask a supplier */

/**
 * Put the request, or a selection of its lines, to one supplier.
 *
 * The request is issued as it is created: a request held in draft tells the supplier
 * nothing, and the operator's intent in opening this form was to ask.
 */
export interface AskForm {
  supplier: { id: string; name: string } | null;
  respondBy: string;
  notes: string;
  chosen: string[];
}

export function AskSupplierDialog({
  request,
  restored,
  onClose,
}: {
  request: QuotationRequest;
  restored?: AskForm | null;
  onClose: () => void;
}) {
  const currency = useCurrency();
  const client = useQueryClient();
  const toast = useToast();
  const detour = useDetour();

  const [supplier, setSupplier] = useState<{ id: string; name: string } | null>(
    restored?.supplier ?? null,
  );
  const [respondBy, setRespondBy] = useState(restored?.respondBy ?? "");
  const [notes, setNotes] = useState(restored?.notes ?? "");
  const [chosen, setChosen] = useState<string[]>(
    restored?.chosen ?? request.lines.map((line) => line.id),
  );

  const toggle = (id: string, on: boolean) =>
    setChosen((rows) => (on ? [...rows, id] : rows.filter((row) => row !== id)));

  const ask = useMutation({
    mutationFn: async () => {
      const created = await api.sourcing.createSupplierRequest({
        supplier_id: supplier!.id,
        request_id: request.id,
        request_line_ids: chosen.length === request.lines.length ? null : chosen,
        respond_by: respondBy || null,
        currency_code: currency.code,
        notes: notes || null,
      });
      return api.sourcing.issueSupplierRequest(created.id);
    },
    onSuccess: (issued) => {
      void client.invalidateQueries({ queryKey: ["sales"] });
      void client.invalidateQueries({ queryKey: ["sourcing"] });
      toast.show("success", `${issued.number} issued to ${supplier?.name ?? "the supplier"}.`);
      onClose();
    },
    onError: (error) => toast.show("error", describe(error).message),
  });

  return (
    <Dialog
      size="lg"
      title={`Ask a supplier about ${request.number}`}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            busy={ask.isPending}
            disabled={!supplier || chosen.length === 0}
            onClick={() => ask.mutate()}
          >
            Issue the request
          </Button>
        </>
      }
    >
      <div className="stack gap-5">
        {ask.isError ? <Alert tone="error">{describe(ask.error).message}</Alert> : null}

        <div className="form-grid">
          <PartyFinder
            label="Supplier"
            kind="supplier"
            selected={supplier}
            onSelect={(party) => setSupplier(party ? { id: party.id, name: party.name } : null)}
            onCreate={(typed) =>
              detour<AskForm>({
                kind: "supplier",
                slot: "ask-supplier",
                from: `Ask a supplier about ${request.number}`,
                name: typed,
                state: { supplier, respondBy, notes, chosen },
                origin: `/sales?tab=sourcing&focus=${request.id}`,
              })
            }
            autoFocus={!supplier}
            error={fieldError(ask.error, "supplier_id")}
          />
          <Field
            label="Answer wanted by"
            optional
            hint="Stated to the supplier; it does not expire the request."
          >
            {(id) => (
              <TextInput
                id={id}
                type="date"
                value={respondBy}
                onChange={(event) => setRespondBy(event.target.value)}
              />
            )}
          </Field>
          <Field label="Note to the supplier" optional full>
            {(id) => (
              <TextArea
                id={id}
                rows={2}
                value={notes}
                onChange={(event) => setNotes(event.target.value)}
                placeholder="Anything the supplier should know about the specification or delivery."
              />
            )}
          </Field>
        </div>

        <div className="stack gap-3">
          <SectionHeader
            title="Lines to put to them"
          />
          {request.lines.map((line) => (
            <Checkbox
              key={line.id}
              label={line.description}
              hint={`${showQuantity(line.quantity)} required`}
              checked={chosen.includes(line.id)}
              onChange={(on) => toggle(line.id, on)}
            />
          ))}
        </div>
      </div>
    </Dialog>
  );
}

/* ============================================================ record an offer */

interface OfferRow {
  requestLineId: string;
  productId: string | null;
  description: string;
  wanted: string;
  quantityOffered: string;
  unitCost: string;
  leadTimeDays: string;
  available: boolean;
}

export interface OfferForm {
  supplier: { id: string; name: string } | null;
  reference: string;
  receivedOn: string;
  validUntil: string;
  currencyCode: string;
  exchangeRate: string;
  freight: string;
  otherCharges: string;
  paymentTerms: string;
  notes: string;
  rows: OfferRow[];
}

/** Record what one supplier answered: one row per item asked for. */
export function RecordOfferDialog({
  request,
  restored,
  onClose,
}: {
  request: QuotationRequest;
  restored?: OfferForm | null;
  onClose: () => void;
}) {
  const currency = useCurrency();
  const client = useQueryClient();
  const toast = useToast();
  const detour = useDetour();

  const [form, setForm] = useState<OfferForm>(
    () =>
      restored ?? {
        supplier: null,
        reference: "",
        receivedOn: today(),
        validUntil: "",
        currencyCode: currency.code,
        exchangeRate: "1",
        freight: "",
        otherCharges: "",
        paymentTerms: "",
        notes: "",
        rows: request.lines.map((line) => ({
          requestLineId: line.id,
          productId: line.product_fk,
          description: line.description,
          wanted: line.quantity,
          quantityOffered: editable(line.quantity),
          unitCost: "",
          leadTimeDays: "",
          available: true,
        })),
      },
  );
  const patch = (changes: Partial<OfferForm>) => setForm((state) => ({ ...state, ...changes }));
  const amend = (id: string, changes: Partial<OfferRow>) =>
    setForm((state) => ({
      ...state,
      rows: state.rows.map((row) => (row.requestLineId === id ? { ...row, ...changes } : row)),
    }));

  /* Where this supplier was formally asked, the offer closes that request. */
  const asked = useQuery({
    queryKey: ["sourcing", "supplier-requests", request.id],
    queryFn: () => api.sourcing.supplierRequests(request.id),
  });
  const against =
    (asked.data ?? []).find(
      (item) => item.supplier_fk === form.supplier?.id && item.state !== "cancelled",
    )?.id ?? null;

  /* A row with a price is an offer; a row marked "cannot supply" is an answer too. */
  const offered = form.rows.filter((row) => row.unitCost.trim() !== "" || !row.available);
  const foreign = form.currencyCode.trim().toUpperCase() !== currency.code;

  const record = useMutation({
    mutationFn: () =>
      api.sourcing.recordSupplierQuotation({
        supplier_id: form.supplier!.id,
        reference: form.reference.trim(),
        received_on: form.receivedOn || null,
        request_id: request.id,
        supplier_request_id: against,
        valid_until: form.validUntil || null,
        currency_code: form.currencyCode.trim().toUpperCase(),
        exchange_rate: foreign ? form.exchangeRate || "1" : "1",
        freight_amount: form.freight || "0",
        other_charges: form.otherCharges || "0",
        payment_terms: form.paymentTerms || null,
        notes: form.notes || null,
        lines: offered.map((row) => ({
          description: row.description,
          quantity_offered: row.quantityOffered || "0",
          unit_cost: row.unitCost || "0",
          request_line_id: row.requestLineId,
          product_id: row.productId,
          lead_time_days: row.leadTimeDays ? Number(row.leadTimeDays) : null,
          is_available: row.available,
          availability_note: null,
        })),
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["sales"] });
      void client.invalidateQueries({ queryKey: ["sourcing"] });
      toast.show("success", `${form.supplier?.name ?? "Supplier"}'s prices recorded.`);
      onClose();
    },
    onError: (error) => toast.show("error", describe(error).message),
  });

  return (
    <Dialog
      size="lg"
      title={`Supplier prices for ${request.number}`}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            busy={record.isPending}
            disabled={!form.supplier || form.reference.trim() === "" || offered.length === 0}
            onClick={() => record.mutate()}
          >
            Save prices
          </Button>
        </>
      }
    >
      <div className="stack gap-5">
        {record.isError ? (
          <Alert tone="error">{describe(record.error).message}</Alert>
        ) : null}

        <div className="form-grid">
          <div className="form-grid__full">
            <PartyFinder
              label="Supplier"
              kind="supplier"
              selected={form.supplier}
              onSelect={(party) =>
                patch({ supplier: party ? { id: party.id, name: party.name } : null })
              }
              onCreate={(typed) =>
                detour<OfferForm>({
                  kind: "supplier",
                  slot: "offer-supplier",
                  from: `Supplier prices for ${request.number}`,
                  name: typed,
                  state: form,
                  origin: `/sales?tab=sourcing&focus=${request.id}`,
                })
              }
              autoFocus={!form.supplier}
              error={fieldError(record.error, "supplier_id")}
            />
          </div>
          <Field
            label="Their quotation number"
            required
            error={fieldError(record.error, "reference")}
          >
            {(id) => (
              <TextInput
                id={id}
                value={form.reference}
                onChange={(event) => patch({ reference: event.target.value })}
              />
            )}
          </Field>
          <Field label="Valid until" optional>
            {(id) => (
              <TextInput
                id={id}
                type="date"
                value={form.validUntil}
                onChange={(event) => patch({ validUntil: event.target.value })}
              />
            )}
          </Field>
        </div>

        <div className="quote__lines">
          <table className="quote-table">
            <thead>
              <tr>
                <th className="quote-table__index" aria-label="Line" />
                <th>Item</th>
                <th className="numeric quote-table__qty">Qty</th>
                <th className="numeric quote-table__money">{`Their price (${form.currencyCode})`}</th>
                <th className="numeric quote-table__rate">Lead days</th>
                <th style={{ width: "120px" }}>Can supply</th>
              </tr>
            </thead>
            <tbody>
              {form.rows.map((row, index) => (
                <tr key={row.requestLineId}>
                  <td className="quote-table__index">{index + 1}</td>
                  <td className="table__cell--wrap" style={{ lineHeight: "var(--control-height-compact)" }}>
                    {row.description}
                  </td>
                  <td>
                    <TextInput
                      aria-label={`Quantity offered, line ${index + 1}`}
                      className="quote-input"
                      numeric
                      value={row.quantityOffered}
                      onChange={(event) =>
                        amend(row.requestLineId, { quantityOffered: event.target.value })
                      }
                    />
                  </td>
                  <td>
                    <TextInput
                      aria-label={`Their price, line ${index + 1}`}
                      className="quote-input"
                      numeric
                      value={row.unitCost}
                      placeholder="0.00"
                      disabled={!row.available}
                      onChange={(event) =>
                        amend(row.requestLineId, { unitCost: event.target.value })
                      }
                    />
                  </td>
                  <td>
                    <TextInput
                      aria-label={`Lead time in days, line ${index + 1}`}
                      className="quote-input"
                      numeric
                      value={row.leadTimeDays}
                      onChange={(event) =>
                        amend(row.requestLineId, {
                          leadTimeDays: event.target.value.replace(/\D/g, ""),
                        })
                      }
                    />
                  </td>
                  <td>
                    <Checkbox
                      label={row.available ? "Yes" : "No"}
                      checked={row.available}
                      onChange={(on) =>
                        amend(row.requestLineId, on ? { available: true } : { available: false, unitCost: "" })
                      }
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <Disclosure summary="Delivery charges, currency and terms">
          <div className="form-grid">
            <Field label={`Freight (${form.currencyCode})`} optional>
              {(id) => (
                <TextInput
                  id={id}
                  numeric
                  value={form.freight}
                  placeholder="0.00"
                  onChange={(event) => patch({ freight: event.target.value })}
                />
              )}
            </Field>
            <Field label={`Other charges (${form.currencyCode})`} optional>
              {(id) => (
                <TextInput
                  id={id}
                  numeric
                  value={form.otherCharges}
                  placeholder="0.00"
                  onChange={(event) => patch({ otherCharges: event.target.value })}
                />
              )}
            </Field>
            <Field label="Quoted in">
              {(id) => (
                <Select
                  id={id}
                  value={form.currencyCode}
                  onChange={(event) => patch({ currencyCode: event.target.value })}
                >
                  {[currency.code, "USD", "EUR", "GBP", "CNY"]
                    .filter((code, index, all) => all.indexOf(code) === index)
                    .map((code) => (
                      <option key={code} value={code}>
                        {code}
                      </option>
                    ))}
                </Select>
              )}
            </Field>
            {foreign ? (
              <Field
                label={`${currency.code} per ${form.currencyCode}`}
                required
                error={fieldError(record.error, "exchange_rate")}
              >
                {(id) => (
                  <TextInput
                    id={id}
                    numeric
                    value={form.exchangeRate}
                    onChange={(event) => patch({ exchangeRate: event.target.value })}
                  />
                )}
              </Field>
            ) : null}
            <Field label="Received on">
              {(id) => (
                <TextInput
                  id={id}
                  type="date"
                  value={form.receivedOn}
                  onChange={(event) => patch({ receivedOn: event.target.value })}
                />
              )}
            </Field>
            <Field label="Payment terms" optional>
              {(id) => (
                <TextInput
                  id={id}
                  value={form.paymentTerms}
                  onChange={(event) => patch({ paymentTerms: event.target.value })}
                />
              )}
            </Field>
            <Field label="Note" optional full>
              {(id) => (
                <TextArea
                  id={id}
                  rows={2}
                  value={form.notes}
                  onChange={(event) => patch({ notes: event.target.value })}
                />
              )}
            </Field>
          </div>
        </Disclosure>
      </div>
    </Dialog>
  );
}
