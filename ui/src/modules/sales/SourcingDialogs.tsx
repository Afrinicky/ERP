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
import type { Party, QuotationRequest } from "@/api/types";
import { PartyFinder } from "@/components/finders";
import {
  Alert,
  Button,
  Checkbox,
  Dialog,
  Field,
  SectionHeader,
  Select,
  TextArea,
  TextInput,
  useToast,
} from "@/components/primitives";
import { describe, fieldError } from "@/lib/errors";
import { quantity as showQuantity } from "@/lib/format";
import { useCurrency } from "@/lib/session";

const today = () => new Date().toISOString().slice(0, 10);

/* ============================================================ ask a supplier */

/**
 * Put the request, or a selection of its lines, to one supplier.
 *
 * The request is issued as it is created: a request held in draft tells the supplier
 * nothing, and the operator's intent in opening this form was to ask.
 */
export function AskSupplierDialog({
  request,
  onClose,
}: {
  request: QuotationRequest;
  onClose: () => void;
}) {
  const currency = useCurrency();
  const client = useQueryClient();
  const toast = useToast();

  const [supplier, setSupplier] = useState<Party | null>(null);
  const [respondBy, setRespondBy] = useState("");
  const [notes, setNotes] = useState("");
  const [chosen, setChosen] = useState<string[]>(request.lines.map((line) => line.id));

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
            onSelect={setSupplier}
            autoFocus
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
            detail="Clear a line to ask this supplier about the rest only."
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
  include: boolean;
  quantityOffered: string;
  unitCost: string;
  leadTimeDays: string;
  available: boolean;
  note: string;
}

/** Record what one supplier answered, line by line against the request. */
export function RecordOfferDialog({
  request,
  onClose,
}: {
  request: QuotationRequest;
  onClose: () => void;
}) {
  const currency = useCurrency();
  const client = useQueryClient();
  const toast = useToast();

  const [supplier, setSupplier] = useState<Party | null>(null);
  const [reference, setReference] = useState("");
  const [receivedOn, setReceivedOn] = useState(today);
  const [validUntil, setValidUntil] = useState("");
  const [currencyCode, setCurrencyCode] = useState(currency.code);
  const [exchangeRate, setExchangeRate] = useState("1");
  const [freight, setFreight] = useState("0");
  const [otherCharges, setOtherCharges] = useState("0");
  const [paymentTerms, setPaymentTerms] = useState("");
  const [notes, setNotes] = useState("");
  const [rows, setRows] = useState<OfferRow[]>(() =>
    request.lines.map((line) => ({
      requestLineId: line.id,
      productId: line.product_fk,
      description: line.description,
      wanted: line.quantity,
      include: true,
      quantityOffered: line.quantity,
      unitCost: "",
      leadTimeDays: "",
      available: true,
      note: "",
    })),
  );

  /* Where this supplier was formally asked, the offer closes that request. */
  const asked = useQuery({
    queryKey: ["sourcing", "supplier-requests", request.id],
    queryFn: () => api.sourcing.supplierRequests(request.id),
  });
  const against =
    (asked.data ?? []).find(
      (item) => item.supplier_fk === supplier?.id && item.state !== "cancelled",
    )?.id ?? null;

  const amend = (id: string, patch: Partial<OfferRow>) =>
    setRows((current) =>
      current.map((row) => (row.requestLineId === id ? { ...row, ...patch } : row)),
    );

  const offered = rows.filter((row) => row.include && row.unitCost.trim() !== "");
  const foreign = currencyCode.trim().toUpperCase() !== currency.code;

  const record = useMutation({
    mutationFn: () =>
      api.sourcing.recordSupplierQuotation({
        supplier_id: supplier!.id,
        reference: reference.trim(),
        received_on: receivedOn || null,
        request_id: request.id,
        supplier_request_id: against,
        valid_until: validUntil || null,
        currency_code: currencyCode.trim().toUpperCase(),
        exchange_rate: foreign ? exchangeRate || "1" : "1",
        freight_amount: freight || "0",
        other_charges: otherCharges || "0",
        payment_terms: paymentTerms || null,
        notes: notes || null,
        lines: offered.map((row) => ({
          description: row.description,
          quantity_offered: row.quantityOffered || "0",
          unit_cost: row.unitCost,
          request_line_id: row.requestLineId,
          product_id: row.productId,
          lead_time_days: row.leadTimeDays ? Number(row.leadTimeDays) : null,
          is_available: row.available,
          availability_note: row.available ? null : row.note || null,
        })),
      }),
    onSuccess: (quotation) => {
      void client.invalidateQueries({ queryKey: ["sales"] });
      void client.invalidateQueries({ queryKey: ["sourcing"] });
      toast.show("success", `${quotation.reference} recorded and compared.`);
      onClose();
    },
    onError: (error) => toast.show("error", describe(error).message),
  });

  return (
    <Dialog
      size="lg"
      title={`Record a supplier offer against ${request.number}`}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            busy={record.isPending}
            disabled={!supplier || reference.trim() === "" || offered.length === 0}
            onClick={() => record.mutate()}
          >
            Record the offer
          </Button>
        </>
      }
    >
      <div className="stack gap-5">
        {record.isError ? (
          <Alert tone="error">{describe(record.error).message}</Alert>
        ) : null}

        <div className="form-grid">
          <PartyFinder
            label="Supplier"
            kind="supplier"
            selected={supplier}
            onSelect={setSupplier}
            autoFocus
            hint={against ? "This supplier was asked; the offer answers that request." : undefined}
            error={fieldError(record.error, "supplier_id")}
          />
          <Field
            label="Their reference"
            required
            hint="The quotation number the supplier gave it."
            error={fieldError(record.error, "reference")}
          >
            {(id, describedBy) => (
              <TextInput
                id={id}
                aria-describedby={describedBy}
                value={reference}
                onChange={(event) => setReference(event.target.value)}
              />
            )}
          </Field>
          <Field label="Received on">
            {(id) => (
              <TextInput
                id={id}
                type="date"
                value={receivedOn}
                onChange={(event) => setReceivedOn(event.target.value)}
              />
            )}
          </Field>
          <Field label="Valid until" optional hint="After this date the offer is stale.">
            {(id) => (
              <TextInput
                id={id}
                type="date"
                value={validUntil}
                onChange={(event) => setValidUntil(event.target.value)}
              />
            )}
          </Field>
          <Field label="Quoted in" hint="The currency on the supplier’s own document.">
            {(id) => (
              <Select
                id={id}
                value={currencyCode}
                onChange={(event) => setCurrencyCode(event.target.value)}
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
              label="Exchange rate"
              required
              hint={`${currency.code} per 1 ${currencyCode.trim().toUpperCase()}.`}
              error={fieldError(record.error, "exchange_rate")}
            >
              {(id, describedBy) => (
                <TextInput
                  id={id}
                  aria-describedby={describedBy}
                  numeric
                  value={exchangeRate}
                  onChange={(event) => setExchangeRate(event.target.value)}
                />
              )}
            </Field>
          ) : null}
          <Field
            label={`Freight (${currencyCode})`}
            optional
            hint="Apportioned over this supplier’s lines in the comparison."
          >
            {(id, describedBy) => (
              <TextInput
                id={id}
                aria-describedby={describedBy}
                numeric
                value={freight}
                placeholder="0.00"
                onChange={(event) => setFreight(event.target.value)}
              />
            )}
          </Field>
          <Field label={`Other charges (${currencyCode})`} optional hint="Clearing, handling, duty.">
            {(id, describedBy) => (
              <TextInput
                id={id}
                aria-describedby={describedBy}
                numeric
                value={otherCharges}
                placeholder="0.00"
                onChange={(event) => setOtherCharges(event.target.value)}
              />
            )}
          </Field>
          <Field label="Payment terms" optional>
            {(id) => (
              <TextInput
                id={id}
                value={paymentTerms}
                placeholder="30 days from invoice"
                onChange={(event) => setPaymentTerms(event.target.value)}
              />
            )}
          </Field>
          <Field label="Note" optional full>
            {(id) => (
              <TextArea
                id={id}
                rows={2}
                value={notes}
                onChange={(event) => setNotes(event.target.value)}
              />
            )}
          </Field>
        </div>

        <div className="stack gap-4">
          <SectionHeader
            title="What they offered"
            detail="Enter a unit cost on every line they answered; clear the rest."
          />
          {rows.map((row) => (
            <div key={row.requestLineId} className="stack gap-2">
              <Checkbox
                label={row.description}
                hint={`${showQuantity(row.wanted)} required`}
                checked={row.include}
                onChange={(on) => amend(row.requestLineId, { include: on })}
              />
              {row.include ? (
                <div className="form-grid">
                  <Field label="Quantity offered" required>
                    {(id) => (
                      <TextInput
                        id={id}
                        numeric
                        value={row.quantityOffered}
                        onChange={(event) =>
                          amend(row.requestLineId, { quantityOffered: event.target.value })
                        }
                      />
                    )}
                  </Field>
                  <Field label={`Unit cost (${currencyCode})`} required>
                    {(id) => (
                      <TextInput
                        id={id}
                        numeric
                        value={row.unitCost}
                        placeholder="0.00"
                        onChange={(event) =>
                          amend(row.requestLineId, { unitCost: event.target.value })
                        }
                      />
                    )}
                  </Field>
                  <Field label="Lead time (days)" optional>
                    {(id) => (
                      <TextInput
                        id={id}
                        numeric
                        value={row.leadTimeDays}
                        placeholder="—"
                        onChange={(event) =>
                          amend(row.requestLineId, { leadTimeDays: event.target.value })
                        }
                      />
                    )}
                  </Field>
                  <Field label="Availability">
                    {(id) => (
                      <Select
                        id={id}
                        value={row.available ? "yes" : "no"}
                        onChange={(event) =>
                          amend(row.requestLineId, { available: event.target.value === "yes" })
                        }
                      >
                        <option value="yes">Can supply</option>
                        <option value="no">Cannot supply</option>
                      </Select>
                    )}
                  </Field>
                  {!row.available ? (
                    <Field label="Why not" optional full>
                      {(id) => (
                        <TextInput
                          id={id}
                          value={row.note}
                          placeholder="Discontinued, out of stock, minimum order not met."
                          onChange={(event) =>
                            amend(row.requestLineId, { note: event.target.value })
                          }
                        />
                      )}
                    </Field>
                  ) : null}
                </div>
              ) : null}
            </div>
          ))}
        </div>
      </div>
    </Dialog>
  );
}
