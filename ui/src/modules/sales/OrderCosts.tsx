/**
 * What was spent on carrying an order out: transport, duty, documentation, tolls, taxes
 * and the small payments nobody gives a receipt for.
 *
 * Several are entered at once, since they are usually remembered together. A cost with no
 * receipt is certified instead, one certificate standing for as many as are chosen.
 */

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import type { ExpenseRecord, OrderCostKind } from "@/api/types";
import { openIssued } from "@/components/payment";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Dialog,
  EmptyState,
  Field,
  RowMenu,
  Select,
  TextInput,
  useToast,
} from "@/components/primitives";
import { usePurge } from "@/components/purge";
import { describe } from "@/lib/errors";
import { date as formatDate, money } from "@/lib/format";
import { useCurrency, useSession } from "@/lib/session";

export const COST_KINDS: { value: OrderCostKind; label: string }[] = [
  { value: "transport", label: "Transport" },
  { value: "duty", label: "Duty" },
  { value: "documentation", label: "Documentation" },
  { value: "toll", label: "Toll" },
  { value: "tax", label: "Tax" },
  { value: "handling", label: "Handling" },
  { value: "accommodation", label: "Accommodation and meals" },
  { value: "petty", label: "Petty payment" },
  { value: "other", label: "Other" },
];

/** Issues one Certificate of Honour for the costs given, and opens it. */
export function useCertify() {
  const client = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: async (costs: ExpenseRecord[]) => {
      const [first, ...rest] = costs;
      const issued = await api.documents.issue({
        type_code: "honour_certificate",
        source_type: "expense",
        source_id: first!.id,
        with_ids: rest.map((item) => item.id),
      });
      await openIssued(issued);
      return issued;
    },
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["expenses"] });
      void client.invalidateQueries({ queryKey: ["documents"] });
      void client.invalidateQueries({ queryKey: ["order-files"] });
    },
    onError: (error) => toast.show("error", describe(error).message),
  });
}

/** Whether a cost still waits for a certificate to stand for its receipt. */
export const uncertified = (cost: ExpenseRecord) =>
  cost.without_receipt && !cost.certificate_id && cost.state !== "rejected";

export function OrderCosts({
  orderId,
  orderNumber,
  closed,
}: {
  orderId: string;
  orderNumber: string;
  /** A cancelled order takes no further costs. */
  closed?: boolean;
}) {
  const { can } = useSession();
  const currency = useCurrency();
  const [adding, setAdding] = useState(false);
  const [certifying, setCertifying] = useState(false);
  const purge = usePurge();
  const certify = useCertify();
  const costs = useQuery({
    queryKey: ["expenses", "order", orderId],
    queryFn: () => api.expenses.ofOrder(orderId),
    enabled: can("expense.manage"),
  });
  if (!can("expense.manage")) return null;

  const rows = costs.data ?? [];
  const waiting = rows.filter(uncertified);
  const total = rows
    .filter((item) => item.state !== "rejected")
    .reduce((sum, item) => sum + Number(item.total), 0);

  return (
    <>
      <Card
        title="Costs"
        subtitle={rows.length > 0 ? money(total.toFixed(2), currency) : undefined}
        flush
        actions={
          <>
            {waiting.length > 0 && can("document.issue") ? (
              <Button
                tone="secondary"
                size="compact"
                busy={certify.isPending}
                onClick={() =>
                  waiting.length > 1 ? setCertifying(true) : certify.mutate(waiting)
                }
              >
                Certificate of honour
              </Button>
            ) : null}
            {closed ? null : (
              <Button tone="primary" size="compact" onClick={() => setAdding(true)}>
                Add costs
              </Button>
            )}
          </>
        }
      >
        {rows.length === 0 ? (
          <EmptyState title="No costs recorded." />
        ) : (
          <div className="table-frame">
            <table className="table table--compact">
              <thead>
                <tr>
                  <th style={{ width: "14%" }}>Date</th>
                  <th>Cost</th>
                  <th style={{ width: "24%" }}>Paid to</th>
                  <th style={{ width: "16%" }}>Receipt</th>
                  <th style={{ width: "16%" }} className="numeric">
                    Amount
                  </th>
                  <th style={{ width: "5%" }} />
                </tr>
              </thead>
              <tbody>
                {rows.map((item) => (
                  <tr key={item.id}>
                    <td>{formatDate(item.incurred_on)}</td>
                    <td>
                      {item.cost_label ?? item.category}
                      <div className="cell-note">
                        {[
                          item.description === item.cost_label ? null : item.description,
                          item.state === "settled" ? null : item.state_label,
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                      </div>
                    </td>
                    <td>{item.payee_name}</td>
                    <td>
                      <ReceiptCell cost={item} />
                    </td>
                    <td className="numeric">{money(item.total, currency)}</td>
                    <td className="table__actions">
                      <RowMenu
                        label={`More for ${item.number}`}
                        items={[
                          uncertified(item) &&
                            can("document.issue") && {
                              label: "Certificate of honour",
                              onSelect: () => certify.mutate([item]),
                            },
                          purge.item("expense", item.id),
                        ]}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
      {purge.dialog}
      {adding ? (
        <AddCostsDialog
          orderId={orderId}
          orderNumber={orderNumber}
          onClose={() => setAdding(false)}
        />
      ) : null}
      {certifying ? (
        <CertifyDialog
          costs={waiting}
          busy={certify.isPending}
          onClose={() => setCertifying(false)}
          onCertify={(chosen) =>
            certify.mutate(chosen, { onSuccess: () => setCertifying(false) })
          }
        />
      ) : null}
    </>
  );
}

/** The receipt held for a cost, or the certificate standing for it. */
export function ReceiptCell({ cost }: { cost: ExpenseRecord }) {
  const toast = useToast();
  if (cost.certificate_id) {
    const id = cost.certificate_id;
    return (
      <button
        type="button"
        className="text-button record-link"
        onClick={() =>
          void openIssued({ id, number: `Certificate ${cost.number}` }).catch((error: unknown) =>
            toast.show("error", describe(error).message),
          )
        }
      >
        Certificate
      </button>
    );
  }
  return <>{cost.without_receipt ? "None" : (cost.payee_reference ?? "Yes")}</>;
}

interface CostRow {
  key: number;
  kind: OrderCostKind;
  description: string;
  payee: string;
  amount: string;
  reference: string;
  receipt: boolean;
}

const blank = (key: number): CostRow => ({
  key,
  kind: "transport",
  description: "",
  payee: "",
  amount: "",
  reference: "",
  receipt: false,
});

const UNPAID = "unpaid";

function AddCostsDialog({
  orderId,
  orderNumber,
  onClose,
}: {
  orderId: string;
  orderNumber: string;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const currency = useCurrency();
  const accounts = useQuery({
    queryKey: ["treasury", "accounts"],
    queryFn: () => api.treasury.accounts(),
  });
  const [rows, setRows] = useState<CostRow[]>([blank(1)]);
  const [on, setOn] = useState("");
  const [from, setFrom] = useState("");
  const amend = (key: number, patch: Partial<CostRow>) =>
    setRows((all) => all.map((row) => (row.key === key ? { ...row, ...patch } : row)));

  const save = useMutation({
    mutationFn: () =>
      api.expenses.recordForOrder(
        orderId,
        rows.map((row) => ({
          payee_name: row.payee.trim(),
          description:
            row.description.trim() || COST_KINDS.find((kind) => kind.value === row.kind)!.label,
          net: row.amount,
          cost_kind: row.kind,
          without_receipt: !row.receipt,
          payee_reference: row.receipt ? row.reference.trim() || null : null,
          incurred_on: on || null,
          settlement: from === UNPAID ? "on_credit" : "paid",
          financial_account_id: from === UNPAID ? null : from || accounts.data?.[0]?.id || null,
        })),
      ),
    onSuccess: (made) => {
      void client.invalidateQueries({ queryKey: ["expenses"] });
      void client.invalidateQueries({ queryKey: ["treasury"] });
      void client.invalidateQueries({ queryKey: ["order-files"] });
      toast.show("success", made.length === 1 ? "Cost added." : `${made.length} costs added.`);
      onClose();
    },
  });
  const ready = rows.every((row) => row.payee.trim() && Number(row.amount) > 0);
  const total = rows.reduce((sum, row) => sum + (Number(row.amount) || 0), 0);

  return (
    <Dialog
      size="lg"
      title={`Costs of ${orderNumber}`}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            busy={save.isPending}
            disabled={!ready}
            onClick={() => save.mutate()}
          >
            Save {total > 0 ? money(total.toFixed(2), currency) : ""}
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {save.isError ? <Alert tone="error" title={describe(save.error).message} /> : null}
        <div className="form-grid">
          <Field label="Date" optional>
            {(id) => (
              <TextInput
                id={id}
                type="date"
                value={on}
                onChange={(event) => setOn(event.target.value)}
              />
            )}
          </Field>
          <Field label="Paid from" required>
            {(id) => (
              <Select id={id} value={from} onChange={(event) => setFrom(event.target.value)}>
                {(accounts.data ?? []).map((item, index) => (
                  <option key={item.id} value={index === 0 ? "" : item.id}>
                    {item.name}
                  </option>
                ))}
                <option value={UNPAID}>Not paid yet</option>
              </Select>
            )}
          </Field>
        </div>
        {rows.map((row) => (
          <div className="receive-line" key={row.key}>
            <Field label="Cost" required>
              {(id) => (
                <Select
                  id={id}
                  value={row.kind}
                  onChange={(event) =>
                    amend(row.key, { kind: event.target.value as OrderCostKind })
                  }
                >
                  {COST_KINDS.map((kind) => (
                    <option key={kind.value} value={kind.value}>
                      {kind.label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field label="Details" optional>
              {(id) => (
                <TextInput
                  id={id}
                  value={row.description}
                  onChange={(event) => amend(row.key, { description: event.target.value })}
                  placeholder="Tema to Accra"
                />
              )}
            </Field>
            <Field label="Paid to" required>
              {(id) => (
                <TextInput
                  id={id}
                  value={row.payee}
                  onChange={(event) => amend(row.key, { payee: event.target.value })}
                  placeholder="Name"
                />
              )}
            </Field>
            <Field label="Amount" required>
              {(id) => (
                <TextInput
                  id={id}
                  numeric
                  inputMode="decimal"
                  value={row.amount}
                  onChange={(event) => amend(row.key, { amount: event.target.value })}
                  placeholder="0.00"
                />
              )}
            </Field>
            <div className="row gap-4 cost-line__end">
              <Checkbox
                label="Has a receipt"
                checked={row.receipt}
                onChange={(receipt) => amend(row.key, { receipt })}
              />
              {rows.length > 1 ? (
                <Button
                  tone="plain"
                  size="compact"
                  onClick={() => setRows((all) => all.filter((item) => item.key !== row.key))}
                >
                  Remove
                </Button>
              ) : null}
            </div>
            {row.receipt ? (
              <Field label="Receipt number" optional>
                {(id) => (
                  <TextInput
                    id={id}
                    value={row.reference}
                    onChange={(event) => amend(row.key, { reference: event.target.value })}
                  />
                )}
              </Field>
            ) : null}
          </div>
        ))}
        <div>
          <Button
            tone="secondary"
            size="compact"
            onClick={() =>
              setRows((all) => [...all, blank(Math.max(...all.map((row) => row.key)) + 1)])
            }
          >
            Add another
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

function CertifyDialog({
  costs,
  busy,
  onClose,
  onCertify,
}: {
  costs: ExpenseRecord[];
  busy: boolean;
  onClose: () => void;
  onCertify: (chosen: ExpenseRecord[]) => void;
}) {
  const currency = useCurrency();
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set());
  const chosen = costs.filter((item) => !left.has(item.id));
  return (
    <Dialog
      title="Certificate of honour"
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            busy={busy}
            disabled={chosen.length === 0}
            onClick={() => onCertify(chosen)}
          >
            Generate
          </Button>
        </>
      }
    >
      <div className="stack gap-3">
        {costs.map((item) => (
          <Checkbox
            key={item.id}
            label={`${item.cost_label ?? item.category ?? item.number} · ${item.payee_name} · ${money(item.total, currency)}`}
            checked={!left.has(item.id)}
            onChange={(kept) =>
              setLeft((all) => {
                const next = new Set(all);
                if (kept) next.delete(item.id);
                else next.add(item.id);
                return next;
              })
            }
          />
        ))}
      </div>
    </Dialog>
  );
}
