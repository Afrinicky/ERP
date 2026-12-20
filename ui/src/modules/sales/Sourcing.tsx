/**
 * Supplier offers against one request, compared on what they will actually cost.
 *
 * The comparison leads on landed cost, not on unit price. A supplier quoting 9,300
 * with heavy freight is dearer than one quoting 9,800 without it, and a table sorted
 * on the headline figure would recommend the wrong one.
 */

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { api } from "@/api/client";
import {
  Button,
  Card,
  EmptyState,
  RowMenu,
  Select,
  Skeleton,
  StatusChip,
} from "@/components/primitives";
import { usePurge } from "@/components/purge";
import { useResume } from "@/lib/detour";
import { date as formatDate, money, quantity } from "@/lib/format";
import { useCurrency } from "@/lib/session";

import {
  AskSupplierDialog,
  RecordOfferDialog,
  type AskForm,
  type OfferForm,
} from "./SourcingDialogs";

export function Sourcing({
  requestId,
  canManage,
  canAsk,
  onSelect,
  onQuote,
}: {
  requestId: string | null;
  /** May record what a supplier answered. */
  canManage: boolean;
  /** May put the request to a supplier. */
  canAsk: boolean;
  onSelect: (requestId: string) => void;
  /** Open the quotation builder on this request, priced from the best offers. */
  onQuote?: (requestId: string) => void;
}) {
  const currency = useCurrency();
  const requests = useQuery({
    queryKey: ["sales", "requests", "sourceable"],
    queryFn: () => api.sourcing.requests({ limit: 100 }),
  });

  /* The request in view is held by the page, in the address. */
  const selected = requestId ?? requests.data?.items[0]?.id ?? "";
  const setSelected = onSelect;
  const purge = usePurge();
  const [asking, setAsking] = useState<{ restored: AskForm | null } | null>(
    null,
  );
  const [recording, setRecording] = useState<{
    restored: OfferForm | null;
  } | null>(null);

  /* Back from adding a supplier: the form opens again as it was, with them chosen. */
  useResume<AskForm | OfferForm>((saved, slot, created) => {
    const supplier = created ?? saved.supplier;
    if (slot === "ask-supplier")
      setAsking({ restored: { ...(saved as AskForm), supplier } });
    if (slot === "offer-supplier")
      setRecording({ restored: { ...(saved as OfferForm), supplier } });
  });

  const comparison = useQuery({
    queryKey: ["sales", "comparison", selected],
    queryFn: () => api.sourcing.comparison(selected),
    enabled: Boolean(selected),
  });
  const quotations = useQuery({
    queryKey: ["sales", "supplier-quotations", selected],
    queryFn: () => api.sourcing.supplierQuotations(selected),
    enabled: Boolean(selected),
  });

  const asked = useQuery({
    queryKey: ["sourcing", "supplier-requests", selected],
    queryFn: () => api.sourcing.supplierRequests(selected),
    enabled: Boolean(selected),
  });

  const request =
    (requests.data?.items ?? []).find((item) => item.id === selected) ?? null;
  const answered = (comparison.data ?? []).some(
    (line) => line.offers.length > 0,
  );

  const options = (requests.data?.items ?? []).map((item) => ({
    value: item.id,
    label: `${item.number} — ${item.customer_name ?? "Customer"}`,
  }));

  return (
    <div className="stack gap-5">
      <Card
        title="Supplier prices"
        actions={
          options.length > 0 ? (
            <>
              <Select
                aria-label="Request to source against"
                value={selected}
                onChange={(event) => setSelected(event.target.value)}
              >
                {options.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </Select>
              {canAsk && request ? (
                <Button
                  tone="plain"
                  size="compact"
                  onClick={() => setAsking({ restored: null })}
                >
                  Ask a supplier
                </Button>
              ) : null}
              {canManage && request ? (
                <Button
                  tone={answered ? "secondary" : "primary"}
                  size="compact"
                  onClick={() => setRecording({ restored: null })}
                >
                  Add supplier prices
                </Button>
              ) : null}
              {onQuote && request ? (
                <Button
                  tone="primary"
                  size="compact"
                  disabled={!answered}
                  onClick={() => onQuote(request.id)}
                >
                  Quote
                </Button>
              ) : null}
            </>
          ) : null
        }
      >
        {options.length === 0 ? (
          <EmptyState title="No requests yet" />
        ) : comparison.isPending ? (
          <Skeleton rows={5} />
        ) : (comparison.data ?? []).every(
            (line) => line.offers.length === 0,
          ) ? (
          <EmptyState
            title="No supplier prices yet"
            action={
              canManage && request ? (
                <Button
                  tone="primary"
                  onClick={() => setRecording({ restored: null })}
                >
                  Add supplier prices
                </Button>
              ) : undefined
            }
          />
        ) : (
          <div className="stack gap-5">
            {(comparison.data ?? []).map((line) => (
              <div key={line.request_line_id} className="stack gap-2">
                <div className="row gap-3">
                  <strong className="grow">{line.description}</strong>
                  <span className="muted">
                    {quantity(line.quantity)} required
                  </span>
                </div>
                {line.offers.length === 0 ? (
                  <p className="muted">No prices yet</p>
                ) : (
                  <div className="table-frame">
                    <table className="table table--compact">
                      <thead>
                        <tr>
                          <th>Supplier</th>
                          <th className="numeric" style={{ width: "13%" }}>
                            Unit
                          </th>
                          <th className="numeric" style={{ width: "14%" }}>
                            Freight a unit
                          </th>
                          <th className="numeric" style={{ width: "15%" }}>
                            Landed unit cost
                          </th>
                          <th style={{ width: "10%" }}>Lead time</th>
                          <th style={{ width: "12%" }}>Valid until</th>
                          <th style={{ width: "13%" }}>Standing</th>
                        </tr>
                      </thead>
                      <tbody>
                        {line.offers.map((offer) => (
                          <tr
                            key={offer.supplier_quotation_line_id}
                            data-selected={
                              offer.supplier_quotation_line_id ===
                              line.best_offer_id
                                ? "true"
                                : undefined
                            }
                          >
                            <td className="table__cell--wrap">
                              {offer.supplier_name}
                              <span className="cell-note">
                                {offer.reference}
                                {offer.currency_code !== currency.code
                                  ? ` · quoted in ${offer.currency_code}`
                                  : ""}
                              </span>
                            </td>
                            <td className="numeric">
                              {money(offer.net_unit_cost, currency)}
                            </td>
                            <td className="numeric">
                              {money(offer.charges_per_unit, currency)}
                            </td>
                            <td className="numeric">
                              <strong>
                                {money(offer.comparable_unit_cost, currency)}
                              </strong>
                            </td>
                            <td>
                              {offer.lead_time_days === null
                                ? "—"
                                : `${offer.lead_time_days} days`}
                            </td>
                            <td>
                              {offer.valid_until
                                ? formatDate(offer.valid_until)
                                : "—"}
                            </td>
                            <td>
                              {!offer.is_available ? (
                                <StatusChip tone="error">
                                  Cannot supply
                                </StatusChip>
                              ) : !offer.meets_quantity ? (
                                <StatusChip tone="warning">
                                  Below minimum order
                                </StatusChip>
                              ) : offer.supplier_quotation_line_id ===
                                line.best_offer_id ? (
                                <StatusChip tone="ok">Lowest landed</StatusChip>
                              ) : (
                                <StatusChip tone="neutral">
                                  Available
                                </StatusChip>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </Card>

      {(asked.data ?? []).length > 0 ? (
        <Card title="Suppliers asked" flush>
          <div className="table-frame">
            <table className="table table--compact">
              <thead>
                <tr>
                  <th>Supplier</th>
                  <th style={{ width: "18%" }}>Our reference</th>
                  <th style={{ width: "14%" }}>Issued</th>
                  <th style={{ width: "14%" }}>Answer by</th>
                  <th style={{ width: "14%" }}>Standing</th>
                  <th style={{ width: "4%" }} />
                </tr>
              </thead>
              <tbody>
                {(asked.data ?? []).map((item) => (
                  <tr key={item.id}>
                    <td className="table__cell--wrap">
                      {item.supplier_name ?? "—"}
                    </td>
                    <td>{item.number}</td>
                    <td>{item.issued_on ? formatDate(item.issued_on) : "—"}</td>
                    <td>
                      {item.respond_by ? formatDate(item.respond_by) : "—"}
                    </td>
                    <td>
                      <StatusChip
                        tone={
                          item.state === "answered"
                            ? "ok"
                            : item.state === "cancelled"
                              ? "error"
                              : item.state === "sent"
                                ? "info"
                                : "neutral"
                        }
                      >
                        {item.state === "sent"
                          ? "Awaiting an answer"
                          : item.state === "answered"
                            ? "Answered"
                            : item.state === "closed"
                              ? "Closed"
                              : item.state === "cancelled"
                                ? "Cancelled"
                                : "Draft"}
                      </StatusChip>
                    </td>
                    <td className="table__actions">
                      <RowMenu
                        label={`More for ${item.number}`}
                        items={[purge.item("supplier-request", item.id)]}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      ) : null}

      {(quotations.data ?? []).length > 0 ? (
        <Card title="Offers on file" flush>
          <div className="table-frame">
            <table className="table table--compact">
              <thead>
                <tr>
                  <th>Supplier</th>
                  <th style={{ width: "16%" }}>Their reference</th>
                  <th style={{ width: "12%" }}>Received</th>
                  <th className="numeric" style={{ width: "14%" }}>
                    Freight
                  </th>
                  <th className="numeric" style={{ width: "14%" }}>
                    Other charges
                  </th>
                  <th className="numeric" style={{ width: "8%" }}>
                    Lines
                  </th>
                  <th style={{ width: "4%" }} />
                </tr>
              </thead>
              <tbody>
                {(quotations.data ?? []).map((item) => (
                  <tr key={item.id}>
                    <td className="table__cell--wrap">
                      {item.supplier_name ?? "—"}
                      {item.payment_terms ? (
                        <span className="cell-note">{item.payment_terms}</span>
                      ) : null}
                    </td>
                    <td>{item.reference}</td>
                    <td>{formatDate(item.received_on)}</td>
                    <td className="numeric">
                      {money(item.freight_amount, currency)}
                    </td>
                    <td className="numeric">
                      {money(item.other_charges, currency)}
                    </td>
                    <td className="numeric">{item.lines.length}</td>
                    <td className="table__actions">
                      <RowMenu
                        label={`More for ${item.reference}`}
                        items={[purge.item("supplier-quotation", item.id)]}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      ) : null}

      {purge.dialog}
      {asking && request ? (
        <AskSupplierDialog
          request={request}
          restored={asking.restored}
          onClose={() => setAsking(null)}
        />
      ) : null}
      {recording && request ? (
        <RecordOfferDialog
          request={request}
          restored={recording.restored}
          onClose={() => setRecording(null)}
        />
      ) : null}
    </div>
  );
}
