/**
 * Receivables: what customers owe, what they have paid, what they have paid in advance,
 * and the work of collecting the rest.
 *
 * An invoice earns revenue; a receipt settles it; a deposit is held as owed back until its
 * condition is met. The screen shows the same distinction in its words.
 */

import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import { showDocument } from "@/lib/paper";
import type { CustomerDeposit, CustomerReceipt, PaymentChoice, SalesInvoice } from "@/api/types";
import { PartyFinder } from "@/components/finders";
import { RecordLink, Related } from "@/components/links";
import { GenerateDocumentDialog } from "@/components/payment";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Details,
  Dialog,
  EmptyState,
  Field,
  RadioGroup,
  RowMenu,
  Select,
  Skeleton,
  StatusChip,
  Tabs,
  TextArea,
  TextInput,
  type Tone,
  useToast,
} from "@/components/primitives";
import { usePurge } from "@/components/purge";
import { LinesEditor, type AmendLine } from "@/components/amend";
import { isZero } from "@/lib/decimal";
import { describe } from "@/lib/errors";
import { date as formatDate, money, quantity, editable } from "@/lib/format";
import { useDetour, useResume } from "@/lib/detour";
import { useCurrency, useSession } from "@/lib/session";
import { useInstruction } from "@/lib/view";

type View = "invoices" | "collections" | "ageing" | "receipts" | "deposits";

const STATE_TONE: Record<SalesInvoice["state"], Tone> = {
  open: "info",
  part_settled: "warning",
  settled: "ok",
  written_off: "neutral",
};

export function Receivables() {
  const { can } = useSession();
  const [view, setView] = useState<View>("invoices");
  const [issuing, setIssuing] = useState(false);
  const [receiving, setReceiving] = useState<ReceiptState | null>(null);
  const [depositing, setDepositing] = useState<DepositState | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const [statementFor, setStatementFor] = useState<{ id: string; name: string } | null>(null);
  const detour = useDetour();

  /* ?invoice=<id> arrives from a record that names the invoice: open it. */
  const [asked, forgetAsked] = useInstruction("invoice");
  useEffect(() => {
    if (!asked) return;
    forgetAsked();
    setOpenId(asked);
  }, [asked, forgetAsked]);

  /* A payer not yet on file: add them, and come back to the payment as it was left. */
  const addCustomer = (slot: "receipt" | "deposit", from: string, typed: string, state: unknown) =>
    detour({
      kind: "customer",
      slot,
      from,
      name: typed,
      state,
      origin: "/finance?tab=receivables",
    });
  useResume<ReceiptState | DepositState>((saved, slot, created) => {
    const customer = created ?? saved.customer;
    if (slot === "receipt") setReceiving({ ...(saved as ReceiptState), customer });
    if (slot === "deposit") setDepositing({ ...(saved as DepositState), customer });
  });

  return (
    <div className="stack gap-5">
      <div className="command__bar">
        <Tabs
          items={[
            { id: "invoices", label: "Invoices" },
            { id: "collections", label: "Collections" },
            { id: "ageing", label: "Ageing" },
            { id: "receipts", label: "Receipts" },
            { id: "deposits", label: "Deposits" },
          ]}
          active={view}
          onChange={setView}
        />
        <div className="row gap-2">
          {can("receipt.manage") ? (
            <>
              <Button onClick={() => setDepositing(blankDeposit())}>Take a deposit</Button>
              <Button onClick={() => setReceiving(blankReceipt())}>Record a receipt</Button>
            </>
          ) : null}
          {can("sales_invoice.issue") ? (
            <Button tone="primary" onClick={() => setIssuing(true)}>
              Issue an invoice
            </Button>
          ) : null}
        </div>
      </div>

      {view === "invoices" ? <InvoiceList onOpen={setOpenId} /> : null}
      {view === "collections" ? <Collections onOpen={setOpenId} /> : null}
      {view === "ageing" ? <Ageing onStatement={setStatementFor} /> : null}
      {view === "receipts" ? <ReceiptList /> : null}
      {view === "deposits" ? <DepositList /> : null}

      {issuing ? (
        <IssueDialog
          onClose={() => setIssuing(false)}
          onIssued={(id) => {
            setIssuing(false);
            setOpenId(id);
          }}
        />
      ) : null}
      {receiving ? (
        <ReceiptDialog
          restored={receiving}
          onClose={() => setReceiving(null)}
          onNewCustomer={(typed, state) => addCustomer("receipt", "Record a receipt", typed, state)}
        />
      ) : null}
      {depositing ? (
        <DepositDialog
          restored={depositing}
          onClose={() => setDepositing(null)}
          onNewCustomer={(typed, state) => addCustomer("deposit", "Take a deposit", typed, state)}
        />
      ) : null}
      {openId ? <InvoiceDialog invoiceId={openId} onClose={() => setOpenId(null)} /> : null}
      {statementFor ? (
        <StatementDialog customer={statementFor} onClose={() => setStatementFor(null)} />
      ) : null}
    </div>
  );
}

// -- lists --------------------------------------------------------------------------------

function InvoiceList({ onOpen }: { onOpen: (id: string) => void }) {
  const currency = useCurrency();
  const [openOnly, setOpenOnly] = useState(true);
  const invoices = useQuery({
    queryKey: ["receivables", "invoices", openOnly],
    queryFn: () => api.receivables.invoices({ open_only: openOnly }),
  });
  return (
    <Card
      title="Invoices"
      actions={<Checkbox label="Outstanding only" checked={openOnly} onChange={setOpenOnly} />}
      flush
    >
      {invoices.isPending ? (
        <div style={{ padding: "var(--space-4)" }}>
          <Skeleton rows={4} />
        </div>
      ) : (invoices.data ?? []).length === 0 ? (
        <EmptyState title={openOnly ? "Nothing is outstanding." : "No invoice has been issued."} />
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Invoice</th>
              <th>Customer</th>
              <th>Due</th>
              <th>Status</th>
              <th className="numeric">Total</th>
              <th className="numeric">Outstanding</th>
            </tr>
          </thead>
          <tbody>
            {(invoices.data ?? []).map((item) => (
              <tr key={item.id}>
                <td>
                  <button type="button" className="text-button" onClick={() => onOpen(item.id)}>
                    {item.number}
                  </button>
                  <div className="cell-note">
                    {item.origin === "pos_sale" ? (
                      "Register sale on account"
                    ) : (
                      <RecordLink kind="order" id={item.order_id}>
                        {item.order_number}
                      </RecordLink>
                    )}
                  </div>
                </td>
                <td>
                  <RecordLink kind="party" id={item.customer_id}>
                    {item.customer}
                  </RecordLink>
                </td>
                <td>
                  {formatDate(item.due_on)}
                  {item.days_overdue > 0 ? (
                    <div className="cell-note">{item.days_overdue} days overdue</div>
                  ) : null}
                </td>
                <td>
                  <StatusChip tone={STATE_TONE[item.state]}>{item.state_label}</StatusChip>
                  {item.disputed ? <div className="cell-note">Disputed</div> : null}
                </td>
                <td className="numeric">{money(item.total, currency)}</td>
                <td className="numeric">{money(item.outstanding, currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
}

function Collections({ onOpen }: { onOpen: (id: string) => void }) {
  const currency = useCurrency();
  const list = useQuery({
    queryKey: ["receivables", "worklist"],
    queryFn: api.receivables.worklist,
  });
  return (
    <Card title="Collection worklist" flush>
      {(list.data ?? []).length === 0 ? (
        <EmptyState title="Nothing is overdue." />
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Invoice</th>
              <th>Customer</th>
              <th className="numeric">Days overdue</th>
              <th>Latest</th>
              <th>Reminder</th>
              <th className="numeric">Outstanding</th>
            </tr>
          </thead>
          <tbody>
            {(list.data ?? []).map((item) => (
              <tr key={item.invoice.id}>
                <td>
                  <button
                    type="button"
                    className="text-button"
                    onClick={() => onOpen(item.invoice.id)}
                  >
                    {item.invoice.number}
                  </button>
                </td>
                <td>{item.invoice.customer}</td>
                <td className="numeric">{item.days_overdue}</td>
                <td className="table__cell--wrap">
                  {item.latest_kind ? `${item.latest_kind}: ${item.latest_note}` : "No contact yet"}
                  {item.promised_on ? (
                    <div className="cell-note">Promised by {formatDate(item.promised_on)}</div>
                  ) : null}
                </td>
                <td>
                  {item.invoice.disputed ? (
                    <StatusChip tone="neutral">Held: disputed</StatusChip>
                  ) : item.reminder_due ? (
                    <StatusChip tone="warning">Due</StatusChip>
                  ) : (
                    <StatusChip tone="ok">Promised</StatusChip>
                  )}
                </td>
                <td className="numeric">{money(item.outstanding, currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  );
}

function Ageing({
  onStatement,
}: {
  onStatement: (customer: { id: string; name: string }) => void;
}) {
  const currency = useCurrency();
  const rows = useQuery({ queryKey: ["receivables", "ageing"], queryFn: api.receivables.ageing });
  const cell = (value: string) => (isZero(value) ? "—" : money(value, currency));
  return (
    <Card
      title="Ageing"
      flush
    >
      {(rows.data ?? []).length === 0 ? (
        <EmptyState title="No customer owes anything." />
      ) : (
        <div className="table-frame">
          <table className="table">
            <thead>
              <tr>
                <th>Customer</th>
                <th className="numeric">Not yet due</th>
                <th className="numeric">1–30</th>
                <th className="numeric">31–60</th>
                <th className="numeric">61–90</th>
                <th className="numeric">Over 90</th>
                <th className="numeric">Total</th>
                <th className="numeric">Unapplied</th>
              </tr>
            </thead>
            <tbody>
              {(rows.data ?? []).map((row) => (
                <tr key={row.customer_id}>
                  <td>
                    <button
                      type="button"
                      className="text-button"
                      onClick={() => onStatement({ id: row.customer_id, name: row.customer })}
                    >
                      {row.customer}
                    </button>
                    {row.credit_limit ? (
                      <div className="cell-note">Limit {money(row.credit_limit, currency)}</div>
                    ) : null}
                    {row.on_hold ? <div className="cell-note">Credit on hold</div> : null}
                  </td>
                  <td className="numeric">{cell(row.current)}</td>
                  <td className="numeric">{cell(row.days_1_30)}</td>
                  <td className="numeric">{cell(row.days_31_60)}</td>
                  <td className="numeric">{cell(row.days_61_90)}</td>
                  <td className="numeric">{cell(row.over_90)}</td>
                  <td className="numeric">{money(row.total, currency)}</td>
                  <td className="numeric">{cell(row.unapplied)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

/** Issue (once) and open the receipt the customer is handed for a payment. */
export async function openPaymentReceipt(
  kind: "customer_receipt" | "customer_deposit",
  id: string,
): Promise<void> {
  const issued = await api.documents.issue({
    type_code: "receipt",
    source_type: kind,
    source_id: id,
  });
  await showDocument(await api.documents.file(issued.id), issued.number);
}

export const openCustomerReceipt = (receiptId: string) =>
  openPaymentReceipt("customer_receipt", receiptId);

function ReceiptList() {
  const currency = useCurrency();
  const toast = useToast();
  const { can } = useSession();
  const receipts = useQuery({
    queryKey: ["receivables", "receipts"],
    queryFn: () => api.receivables.receipts(),
  });
  const purge = usePurge();
  return (
    <>
    {purge.dialog}
    <Card
      title="Receipts"
      flush
    >
      {(receipts.data ?? []).length === 0 ? (
        <EmptyState title="No receipt has been recorded." />
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Receipt</th>
              <th>Customer</th>
              <th>Into</th>
              <th className="numeric">Amount</th>
              <th className="numeric">Unapplied</th>
              <th style={{ width: "4%" }} />
            </tr>
          </thead>
          <tbody>
            {(receipts.data ?? []).map((item) => (
              <tr key={item.id}>
                <td>
                  {item.number}
                  <div className="cell-note">
                    {formatDate(item.received_on)}
                    {item.reference ? ` · ${item.reference}` : ""}
                  </div>
                </td>
                <td>
                  <RecordLink kind="party" id={item.customer_id}>
                    {item.customer}
                  </RecordLink>
                </td>
                <td>{item.account}</td>
                <td className="numeric">{money(item.amount, currency)}</td>
                <td className="numeric">
                  {isZero(item.unapplied) ? "—" : money(item.unapplied, currency)}
                </td>
                <td className="table__actions">
                  <RowMenu
                    label={`More for ${item.number}`}
                    items={[
                      can("document.issue") && {
                        label: "Print receipt",
                        onSelect: () =>
                          void openCustomerReceipt(item.id).catch((error: unknown) =>
                            toast.show("error", describe(error).message),
                          ),
                      },
                      purge.item("receipt", item.id),
                    ]}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
    </>
  );
}

function DepositList() {
  const currency = useCurrency();
  const deposits = useQuery({
    queryKey: ["receivables", "deposits"],
    queryFn: () => api.receivables.deposits(),
  });
  const purge = usePurge();
  return (
    <>
    {purge.dialog}
    <Card
      title="Deposits"
      flush
    >
      {(deposits.data ?? []).length === 0 ? (
        <EmptyState title="No deposit is held." />
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Deposit</th>
              <th>Customer</th>
              <th>Condition</th>
              <th>Status</th>
              <th className="numeric">Amount</th>
              <th className="numeric">Still held</th>
              <th style={{ width: "4%" }} />
            </tr>
          </thead>
          <tbody>
            {(deposits.data ?? []).map((item) => (
              <tr key={item.id}>
                <td>
                  {item.number}
                  <div className="cell-note">
                    {formatDate(item.received_on)}
                    {item.order_number ? (
                      <>
                        {" · "}
                        <RecordLink kind="order" id={item.order_id}>
                          {item.order_number}
                        </RecordLink>
                      </>
                    ) : null}
                  </div>
                </td>
                <td>
                  <RecordLink kind="party" id={item.customer_id}>
                    {item.customer}
                  </RecordLink>
                </td>
                <td>{item.condition_label}</td>
                <td>
                  <StatusChip tone={depositTone(item)}>{item.state.replace("_", " ")}</StatusChip>
                </td>
                <td className="numeric">{money(item.amount, currency)}</td>
                <td className="numeric">{money(item.held, currency)}</td>
                <td className="table__actions">
                  <RowMenu
                    label={`More for ${item.number}`}
                    items={[purge.item("deposit", item.id)]}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
    </>
  );
}

function depositTone(item: CustomerDeposit): Tone {
  return item.state === "applied" ? "ok" : item.state === "refunded" ? "neutral" : "info";
}

// -- dialogs ------------------------------------------------------------------------------

function useAccounts() {
  return useQuery({ queryKey: ["treasury", "accounts"], queryFn: () => api.treasury.accounts() });
}

type Payer = { id: string; name: string } | null;

/** A receipt as it is being written, kept while the payer is added. */
export interface ReceiptState {
  customer: Payer;
  amount: string;
  withheld: string;
  account: string;
  reference: string;
}

export function blankReceipt(): ReceiptState {
  return { customer: null, amount: "", withheld: "", account: "", reference: "" };
}

/** A deposit as it is being written, kept while the payer is added. */
export interface DepositState {
  customer: Payer;
  amount: string;
  account: string;
  order: string;
  condition: "on_invoice" | "on_delivery";
}

export function blankDeposit(): DepositState {
  return { customer: null, amount: "", account: "", order: "", condition: "on_invoice" };
}

export function ReceiptDialog({
  onClose,
  preset,
  restored,
  onNewCustomer,
  onRecorded,
  title = "Record a receipt",
}: {
  onClose: () => void;
  /** From a record that knows who is paying and how much is owed. */
  preset?: {
    customer: { id: string; name: string };
    /** The order it pays for, settled before anything else they owe. */
    orderId?: string;
    amount?: string;
    withheld?: string;
  };
  /** As it was left, on coming back from adding the payer. */
  restored?: ReceiptState;
  /** Offer to add a payer not yet on file, putting this receipt aside meanwhile. */
  onNewCustomer?: (typed: string, state: ReceiptState) => void;
  onRecorded?: (receipt: CustomerReceipt) => void;
  title?: string;
}) {
  const queries = useQueryClient();
  const toast = useToast();
  const accounts = useAccounts();
  const [customer, setCustomer] = useState<Payer>(restored?.customer ?? preset?.customer ?? null);
  const [amount, setAmount] = useState(restored?.amount ?? preset?.amount ?? "");
  const [withheld, setWithheld] = useState(
    restored?.withheld ?? (preset?.withheld && !isZero(preset.withheld) ? preset.withheld : ""),
  );
  const [account, setAccount] = useState(restored?.account ?? "");
  const [reference, setReference] = useState(restored?.reference ?? "");
  const [receivedOn, setReceivedOn] = useState("");
  const chosen = customer && customer.id ? customer : null;

  const save = useMutation({
    mutationFn: () =>
      api.receivables.receive({
        customer_id: chosen!.id,
        amount,
        withheld: withheld.trim() || null,
        financial_account_id: account || null,
        reference: reference || null,
        received_on: receivedOn || null,
        sales_order_id: preset?.orderId ?? null,
      }),
    onSuccess: (made) => {
      void queries.invalidateQueries({ queryKey: ["receivables"] });
      void queries.invalidateQueries({ queryKey: ["treasury"] });
      void queries.invalidateQueries({ queryKey: ["sales"] });
      toast.show("success", `${made.number} recorded.`);
      onClose();
      onRecorded?.(made);
    },
  });

  return (
    <Dialog
      title={title}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            size="transactional"
            busy={save.isPending}
            disabled={!chosen || !amount}
            onClick={() => save.mutate()}
          >
            Record payment
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {save.isError ? <Alert tone="error" title={describe(save.error).message} /> : null}
        <PartyFinder
          label="Customer"
          kind="customer"
          autoFocus={!chosen}
          selected={chosen}
          onSelect={(party) => setCustomer(party ? { id: party.id, name: party.name } : null)}
          onCreate={
            onNewCustomer
              ? (typed) =>
                  onNewCustomer(typed, { customer: null, amount, withheld, account, reference })
              : undefined
          }
        />
        <div className="form-grid">
          <Field label="Amount received" required>
            {(id) => (
              <TextInput
                id={id}
                numeric
                inputMode="decimal"
                value={amount}
                onChange={(e) => setAmount(e.target.value)}
                placeholder="0.00"
              />
            )}
          </Field>
          <Field label="Withholding tax deducted" optional>
            {(id) => (
              <TextInput
                id={id}
                numeric
                inputMode="decimal"
                value={withheld}
                onChange={(e) => setWithheld(e.target.value)}
                placeholder="Automatic"
              />
            )}
          </Field>
          <Field label="Into" required>
            {(id) => (
              <Select id={id} value={account} onChange={(e) => setAccount(e.target.value)}>
                <option value="">Main bank account</option>
                {(accounts.data ?? []).map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Received on" optional>
            {(id) => (
              <TextInput
                id={id}
                type="date"
                value={receivedOn}
                onChange={(e) => setReceivedOn(e.target.value)}
              />
            )}
          </Field>
          <Field label="Reference" optional>
            {(id) => (
              <TextInput
                id={id}
                value={reference}
                onChange={(e) => setReference(e.target.value)}
                placeholder="MoMo 26112012345"
              />
            )}
          </Field>
        </div>
      </div>
    </Dialog>
  );
}

export function DepositDialog({
  onClose,
  preset,
  restored,
  onNewCustomer,
  onRecorded,
  title = "Take a deposit",
}: {
  onClose: () => void;
  preset?: { customer: { id: string; name: string }; orderId: string; amount?: string };
  /** As it was left, on coming back from adding the payer. */
  restored?: DepositState;
  /** Offer to add a payer not yet on file, putting this deposit aside meanwhile. */
  onNewCustomer?: (typed: string, state: DepositState) => void;
  onRecorded?: (deposit: CustomerDeposit) => void;
  title?: string;
}) {
  const queries = useQueryClient();
  const toast = useToast();
  const accounts = useAccounts();
  const orders = useQuery({
    queryKey: ["orders", "open"],
    queryFn: () => api.orders.list(undefined, 100),
  });
  const [customer, setCustomer] = useState<Payer>(restored?.customer ?? preset?.customer ?? null);
  const [amount, setAmount] = useState(restored?.amount ?? preset?.amount ?? "");
  const [account, setAccount] = useState(restored?.account ?? "");
  const [order, setOrder] = useState(restored?.order ?? preset?.orderId ?? "");
  const [condition, setCondition] = useState<"on_invoice" | "on_delivery">(
    restored?.condition ?? "on_invoice",
  );
  const chosen = customer && customer.id ? customer : null;
  const theirs = (orders.data ?? []).filter((item) => item.customer_fk === chosen?.id);

  const save = useMutation({
    mutationFn: () =>
      api.receivables.takeDeposit({
        customer_id: chosen!.id,
        amount,
        financial_account_id: account || null,
        sales_order_id: order || null,
        condition,
      }),
    onSuccess: (made) => {
      void queries.invalidateQueries({ queryKey: ["receivables"] });
      void queries.invalidateQueries({ queryKey: ["treasury"] });
      void queries.invalidateQueries({ queryKey: ["sales"] });
      toast.show("success", `${made.number} recorded.`);
      onClose();
      onRecorded?.(made);
    },
  });

  return (
    <Dialog
      title={title}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            size="transactional"
            busy={save.isPending}
            disabled={!chosen || !amount}
            onClick={() => save.mutate()}
          >
            Record payment
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {save.isError ? <Alert tone="error" title={describe(save.error).message} /> : null}
        <PartyFinder
          label="Customer"
          kind="customer"
          autoFocus={!chosen}
          selected={chosen}
          onSelect={(party) => {
            setCustomer(party ? { id: party.id, name: party.name } : null);
            setOrder("");
          }}
          onCreate={
            onNewCustomer
              ? (typed) =>
                  onNewCustomer(typed, { customer: null, amount, account, order: "", condition })
              : undefined
          }
        />
        <div className="form-grid">
          <Field label="Amount" required>
            {(id) => (
              <TextInput
                id={id}
                numeric
                inputMode="decimal"
                value={amount}
                onChange={(e) => setAmount(e.target.value)}
                placeholder="0.00"
              />
            )}
          </Field>
          <Field label="Into" required>
            {(id) => (
              <Select id={id} value={account} onChange={(e) => setAccount(e.target.value)}>
                <option value="">Main bank account</option>
                {(accounts.data ?? []).map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Against order" optional>
            {(id) => (
              <Select
                id={id}
                value={order}
                onChange={(e) => setOrder(e.target.value)}
                disabled={!chosen}
              >
                <option value="">On account</option>
                {theirs.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.number}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        </div>
        <RadioGroup
          legend="Applied to the invoice"
          inline
          value={condition}
          onChange={setCondition}
          options={[
            { value: "on_invoice", label: "When invoiced" },
            { value: "on_delivery", label: "When delivered and invoiced" },
          ]}
        />
      </div>
    </Dialog>
  );
}

export function IssueDialog({
  onClose,
  onIssued,
  presetOrderId,
  presetBasis,
}: {
  onClose: () => void;
  onIssued: (id: string) => void;
  presetOrderId?: string;
  /** Bill the order as ordered, for orders that are never shipped. */
  presetBasis?: "delivered" | "ordered";
}) {
  const queries = useQueryClient();
  const currency = useCurrency();
  const orders = useQuery({
    queryKey: ["orders", "open"],
    queryFn: () => api.orders.list(undefined, 100),
  });
  const [orderId, setOrderId] = useState(presetOrderId ?? "");
  const [basis, setBasis] = useState<"delivered" | "ordered">(presetBasis ?? "delivered");
  const [override, setOverride] = useState("");
  const lines = useQuery({
    queryKey: ["receivables", "invoiceable", orderId],
    queryFn: () => api.receivables.invoiceable(orderId),
    enabled: Boolean(orderId),
  });

  const issue = useMutation({
    mutationFn: () =>
      api.receivables.issueInvoice({
        sales_order_id: orderId,
        basis,
        credit_override_reason: override || null,
      }),
    onSuccess: (made) => {
      void queries.invalidateQueries({ queryKey: ["receivables"] });
      void queries.invalidateQueries({ queryKey: ["sales"] });
      onIssued(made.id);
    },
  });
  const overLimit = issue.isError && describe(issue.error).message.includes("credit");

  return (
    <Dialog
      title="Issue an invoice"
      size="lg"
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            busy={issue.isPending}
            disabled={!orderId}
            onClick={() => issue.mutate()}
          >
            Issue invoice
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {issue.isError ? <Alert tone="error" title={describe(issue.error).message} /> : null}
        <div className="form-grid">
          <Field label="Sales order" required>
            {(id) => (
              <Select id={id} value={orderId} onChange={(e) => setOrderId(e.target.value)}>
                <option value="">Choose an order</option>
                {(orders.data ?? [])
                  .filter((item) => item.state !== "cancelled")
                  .map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.number} · {item.customer_name}
                    </option>
                  ))}
              </Select>
            )}
          </Field>
          <RadioGroup
            legend="Bill"
            inline
            value={basis}
            onChange={setBasis}
            options={[
              { value: "delivered", label: "What was delivered" },
              { value: "ordered", label: "Ahead of delivery" },
            ]}
          />
        </div>
        {lines.data ? (
          <table className="table">
            <thead>
              <tr>
                <th>Line</th>
                <th className="numeric">Ordered</th>
                <th className="numeric">Delivered</th>
                <th className="numeric">Invoiced</th>
                <th className="numeric">Unit price</th>
              </tr>
            </thead>
            <tbody>
              {lines.data.map((line) => (
                <tr key={line.line_id}>
                  <td>{line.description}</td>
                  <td className="numeric">{quantity(line.ordered)}</td>
                  <td className="numeric">{quantity(line.delivered)}</td>
                  <td className="numeric">{quantity(line.invoiced)}</td>
                  <td className="numeric">{money(line.unit_price, currency)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : null}
        {overLimit ? (
          <Field label="Reason for exceeding the credit limit" required>
            {(id) => (
              <TextInput id={id} value={override} onChange={(e) => setOverride(e.target.value)} />
            )}
          </Field>
        ) : null}
      </div>
    </Dialog>
  );
}

function InvoiceDialog({ invoiceId, onClose }: { invoiceId: string; onClose: () => void }) {
  const { can } = useSession();
  const currency = useCurrency();
  const toast = useToast();
  const queries = useQueryClient();
  const invoice = useQuery({
    queryKey: ["receivables", "invoice", invoiceId],
    queryFn: () => api.receivables.invoice(invoiceId),
  });
  const [action, setAction] = useState<"none" | "note" | "credit" | "writeoff">("none");
  const [text, setText] = useState("");
  const [kind, setKind] = useState<"contact" | "promise" | "dispute" | "resolved">("contact");
  const [promisedOn, setPromisedOn] = useState("");
  const [creditQuantities, setCreditQuantities] = useState<Record<string, string>>({});
  const [generating, setGenerating] = useState(false);
  const [editing, setEditing] = useState(false);
  const purge = usePurge();

  const refresh = () => {
    void queries.invalidateQueries({ queryKey: ["receivables"] });
    setAction("none");
    setText("");
  };
  const note = useMutation({
    mutationFn: () =>
      api.receivables.addNote(invoice.data!.customer_id, {
        kind,
        note: text,
        invoice_id: invoiceId,
        promised_on: kind === "promise" ? promisedOn || null : null,
      }),
    onSuccess: () => {
      refresh();
      toast.show("success", "Recorded.");
    },
  });
  const credit = useMutation({
    mutationFn: () =>
      api.receivables.credit(invoiceId, {
        lines: Object.entries(creditQuantities)
          .filter(([, value]) => value && !isZero(value))
          .map(([invoice_line_id, value]) => ({ invoice_line_id, quantity: value })),
        reason: text,
      }),
    onSuccess: (made) => {
      refresh();
      toast.show("success", `Credit note ${made.number} issued.`);
    },
  });
  /* Rendered by the service from the invoice, then opened. */
  const onPaper = useMutation({
    mutationFn: async (choice: PaymentChoice) => {
      const issued = await api.documents.issue({
        type_code: "invoice",
        source_type: "sales_invoice",
        source_id: invoiceId,
        ...choice,
      });
      const url = await api.documents.file(issued.id);
      await showDocument(url, issued.number);
      return issued;
    },
    onSuccess: (issued) => {
      setGenerating(false);
      void queries.invalidateQueries({ queryKey: ["documents"] });
      toast.show("success", `Invoice ${issued.number} rendered. A copy is kept under Documents.`);
    },
    onError: (error) => toast.show("error", describe(error).message),
  });
  const writeOff = useMutation({
    mutationFn: () => api.receivables.writeOff(invoiceId, text),
    onSuccess: () => {
      refresh();
      toast.show("success", "Written off.");
    },
  });
  const failure = note.error ?? credit.error ?? writeOff.error;
  const data = invoice.data;

  // One modal at a time: choosing what the invoice prints replaces the record, and returns to it.
  if (data && generating) {
    return (
      <GenerateDocumentDialog
        title={`Invoice ${data.number}`}
        busy={onPaper.isPending}
        onClose={() => setGenerating(false)}
        onGenerate={(choice) => onPaper.mutate(choice)}
      />
    );
  }

  if (purge.dialog) return <>{purge.dialog}</>;

  if (data && editing) return <EditInvoiceDialog invoice={data} onClose={() => setEditing(false)} />;

  return (
    <Dialog title={data ? `Invoice ${data.number}` : "Invoice"} size="lg" onClose={onClose}>
      {!data ? (
        <Skeleton rows={6} />
      ) : (
        <div className="stack gap-5">
          {failure ? <Alert tone="error" title={describe(failure).message} /> : null}
          <Related
            items={[
              [
                "Customer",
                <RecordLink kind="party" id={data.customer_id}>
                  {data.customer ?? "Customer"}
                </RecordLink>,
              ],
              data.order_id !== null && [
                "Order",
                <RecordLink kind="order" id={data.order_id}>
                  {data.order_number ?? "Order"}
                </RecordLink>,
              ],
            ]}
          />
          <Details
            rows={[
              ["Issued", formatDate(data.issued_on)],
              [
                "Due",
                `${formatDate(data.due_on)}${data.days_overdue ? ` · ${data.days_overdue} days overdue` : ""}`,
              ],
              ["Status", `${data.state_label}${data.disputed ? " · disputed" : ""}`],
              ["Total", money(data.total, currency)],
              ["Received", money(data.amount_received, currency)],
              [
                "Credited",
                isZero(data.amount_credited) ? null : money(data.amount_credited, currency),
              ],
              ["Outstanding", money(data.outstanding, currency)],
            ]}
          />
          <table className="table">
            <thead>
              <tr>
                <th>Line</th>
                <th className="numeric">Quantity</th>
                <th className="numeric">Net</th>
                <th className="numeric">Tax</th>
                <th className="numeric">Total</th>
                {action === "credit" ? <th>Credit</th> : null}
              </tr>
            </thead>
            <tbody>
              {data.lines.map((line) => (
                <tr key={line.id}>
                  <td>{line.description}</td>
                  <td className="numeric">{quantity(line.quantity)}</td>
                  <td className="numeric">{money(line.net, currency)}</td>
                  <td className="numeric">{money(line.tax, currency)}</td>
                  <td className="numeric">{money(line.total, currency)}</td>
                  {action === "credit" ? (
                    <td>
                      <TextInput
                        numeric
                        inputMode="decimal"
                        aria-label={`Quantity to credit on ${line.description}`}
                        value={creditQuantities[line.id] ?? ""}
                        onChange={(e) =>
                          setCreditQuantities((all) => ({ ...all, [line.id]: e.target.value }))
                        }
                        placeholder="0"
                      />
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>

          {action === "none" ? (
            <div className="row gap-2 wrap">
              {can("document.issue") ? (
                <Button
                  tone="primary"
                  onClick={() => setGenerating(true)}
                >
                  Invoice PDF
                </Button>
              ) : null}
              <div className="grow" />
              <RowMenu
                label={`More for ${data.number}`}
                items={[
                  can("sales_invoice.issue") &&
                    data.origin === "sales_order" && {
                      label: "Edit",
                      onSelect: () => setEditing(true),
                    },
                  purge.item("invoice", invoiceId, onClose),
                ]}
              />
            </div>
          ) : null}

          {action === "none" && !isZero(data.outstanding) ? (
            <div className="row gap-2 wrap">
              {can("receipt.manage") ? (
                <Button onClick={() => setAction("note")}>Record contact or promise</Button>
              ) : null}
              {can("sales_return.manage") && data.origin === "sales_order" ? (
                <Button onClick={() => setAction("credit")}>Credit lines</Button>
              ) : null}
              {can("debt.write_off") ? (
                <Button onClick={() => setAction("writeoff")}>Write off</Button>
              ) : null}
            </div>
          ) : null}

          {action !== "none" ? (
            <div className="stack gap-3">
              {action === "note" ? (
                <div className="form-grid">
                  <Select
                    aria-label="Kind"
                    value={kind}
                    onChange={(e) => setKind(e.target.value as typeof kind)}
                  >
                    <option value="contact">Contact</option>
                    <option value="promise">Promise to pay</option>
                    <option value="dispute">Dispute raised</option>
                    <option value="resolved">Dispute resolved</option>
                  </Select>
                  {kind === "promise" ? (
                    <TextInput
                      type="date"
                      aria-label="Promised by"
                      value={promisedOn}
                      onChange={(e) => setPromisedOn(e.target.value)}
                    />
                  ) : null}
                </div>
              ) : null}
              <Field label={action === "note" ? "What was said or agreed" : "Reason"} required>
                {(id) => (
                  <TextInput id={id} value={text} onChange={(e) => setText(e.target.value)} />
                )}
              </Field>
              <div className="row gap-2">
                <Button tone="plain" onClick={() => setAction("none")}>
                  Cancel
                </Button>
                <Button
                  tone="primary"
                  disabled={!text.trim()}
                  busy={note.isPending || credit.isPending || writeOff.isPending}
                  onClick={() =>
                    action === "note"
                      ? note.mutate()
                      : action === "credit"
                        ? credit.mutate()
                        : writeOff.mutate()
                  }
                >
                  {action === "note"
                    ? "Record"
                    : action === "credit"
                      ? "Issue credit note"
                      : `Write off ${money(data.outstanding, currency)}`}
                </Button>
              </div>
            </div>
          ) : null}
        </div>
      )}
    </Dialog>
  );
}

function EditInvoiceDialog({ invoice, onClose }: { invoice: SalesInvoice; onClose: () => void }) {
  const currency = useCurrency();
  const toast = useToast();
  const queries = useQueryClient();
  const [lines, setLines] = useState<AmendLine[]>(() =>
    invoice.lines.map((line) => ({
      line_id: line.id,
      product_id: null,
      description: line.description,
      quantity: editable(line.quantity),
      price: editable(line.unit_price),
      floor: Number(line.quantity_credited),
    })),
  );
  const [issuedOn, setIssuedOn] = useState(invoice.issued_on);
  const [dueOn, setDueOn] = useState(invoice.due_on);
  const [reference, setReference] = useState(invoice.customer_reference ?? "");
  const [notes, setNotes] = useState(invoice.notes ?? "");
  const save = useMutation({
    mutationFn: () =>
      api.receivables.amendInvoice(invoice.id, {
        lines: lines.map((line) => ({
          line_id: line.line_id!,
          description: line.description,
          quantity: line.quantity,
          unit_price: line.price,
        })),
        issued_on: issuedOn || null,
        due_on: dueOn && dueOn !== invoice.due_on ? dueOn : null,
        customer_reference: reference || null,
        notes: notes || null,
      }),
    onSuccess: (updated) => {
      void queries.invalidateQueries({ queryKey: ["receivables"] });
      void queries.invalidateQueries({ queryKey: ["sales"] });
      void queries.invalidateQueries({ queryKey: ["documents"] });
      toast.show("success", `Invoice ${updated.number} saved.`);
      onClose();
    },
  });
  return (
    <Dialog
      size="lg"
      title={`Edit invoice ${invoice.number}`}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            onClick={() => save.mutate()}
            busy={save.isPending}
            disabled={lines.length === 0 || lines.some((line) => !line.description.trim())}
          >
            Save
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {save.isError ? <Alert tone="error" title={describe(save.error).message} /> : null}
        <LinesEditor
          lines={lines}
          onChange={setLines}
          priceLabel="Unit price"
          currency={currency}
          canAdd={false}
        />
        <div className="form-grid">
          <Field label="Invoice date">
            {(id) => (
              <TextInput
                id={id}
                type="date"
                value={issuedOn}
                onChange={(event) => setIssuedOn(event.target.value)}
              />
            )}
          </Field>
          <Field label="Due on">
            {(id) => (
              <TextInput
                id={id}
                type="date"
                value={dueOn}
                onChange={(event) => setDueOn(event.target.value)}
              />
            )}
          </Field>
          <Field label="Customer reference" optional>
            {(id) => (
              <TextInput id={id} value={reference} onChange={(event) => setReference(event.target.value)} />
            )}
          </Field>
        </div>
        <Field label="Notes" optional>
          {(id) => (
            <TextArea id={id} rows={2} value={notes} onChange={(event) => setNotes(event.target.value)} />
          )}
        </Field>
      </div>
    </Dialog>
  );
}

function StatementDialog({
  customer,
  onClose,
}: {
  customer: { id: string; name: string };
  onClose: () => void;
}) {
  const currency = useCurrency();
  const start = `${new Date().getFullYear()}-01-01`;
  const statement = useQuery({
    queryKey: ["receivables", "statement", customer.id, start],
    queryFn: () => api.receivables.statement(customer.id, start),
  });
  return (
    <Dialog title={`Statement: ${customer.name}`} size="lg" onClose={onClose}>
      {!statement.data ? (
        <Skeleton rows={6} />
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Date</th>
              <th>Reference</th>
              <th>Detail</th>
              <th className="numeric">Charged</th>
              <th className="numeric">Paid or credited</th>
              <th className="numeric">Balance</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td colSpan={5}>Brought forward from {formatDate(statement.data.starts_on)}</td>
              <td className="numeric">{money(statement.data.opening, currency)}</td>
            </tr>
            {statement.data.entries.map((item, index) => (
              <tr key={index}>
                <td>{formatDate(item.posted_on)}</td>
                <td>{item.reference}</td>
                <td className="table__cell--wrap">{item.narration}</td>
                <td className="numeric">{isZero(item.debit) ? "" : money(item.debit, currency)}</td>
                <td className="numeric">
                  {isZero(item.credit) ? "" : money(item.credit, currency)}
                </td>
                <td className="numeric">{money(item.balance, currency)}</td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr>
              <th colSpan={5}>Owed at {formatDate(statement.data.ends_on)}</th>
              <th className="numeric">{money(statement.data.closing, currency)}</th>
            </tr>
          </tfoot>
        </table>
      )}
    </Dialog>
  );
}
