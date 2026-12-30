/**
 * Where an order stands, from the customer's yes to their money, and the one thing to
 * do next.
 *
 * Each stage is read from the records it names (purchase orders, receipts, shipments,
 * invoices, deposits) and never ticked by hand. The next step opens where it is: a
 * purchase order, a receipt or a payment is taken in a dialog over the order, so the
 * operator never has to find the order again on another page.
 */

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import type {
  PaymentChoice,
  PurchaseOrder,
  SalesOrder,
  Shipment,
  StockPosition,
} from "@/api/types";
import { GenerateDocumentDialog, openIssued } from "@/components/payment";
import {
  Button,
  Card,
  Dialog,
  Field,
  RowMenu,
  StatusChip,
  TextInput,
  useToast,
} from "@/components/primitives";
import { describe } from "@/lib/errors";
import { difference } from "@/lib/decimal";
import { date as formatDate, money } from "@/lib/format";
import { useCurrency, useSession } from "@/lib/session";
import { PrepareDialog } from "@/modules/dispatch/PrepareDialog";
import { ShipmentDialog } from "@/modules/dispatch/ShipmentDialog";
import { DeliveryDialog } from "@/modules/dispatch/Steps";
import {
  DepositDialog,
  ReceiptDialog,
  openPaymentReceipt,
} from "@/modules/finance/Receivables";
import { InspectDialog } from "@/modules/inventory/Inspection";
import { RaiseDialog, openPurchaseOrder } from "@/modules/purchases/PurchaseOrders";
import { ReceiveDialog } from "@/modules/purchases/Receipts";

type Open =
  | { kind: "raise" }
  | { kind: "receive"; order: PurchaseOrder }
  | { kind: "inspect"; position: StockPosition }
  | { kind: "prepare" }
  | { kind: "shipment"; shipmentId: string }
  | { kind: "deliver"; shipment: Shipment }
  | { kind: "deposit" }
  | { kind: "receipt" }
  | { kind: "due"; thenInvoice?: boolean }
  | { kind: "pro-forma" }
  | { kind: "invoice-pdf"; invoiceId: string; number: string };

interface Step {
  label: string;
  run: () => void;
}

const SENT = ["issued", "partially_received", "received", "closed"];
const WAITING = ["draft", "approved"];

export function OrderSteps({ order }: { order: SalesOrder }) {
  const { can } = useSession();
  const currency = useCurrency();
  const toast = useToast();
  const client = useQueryClient();
  const [open, setOpen] = useState<Open | null>(null);

  const purchases = useQuery({
    queryKey: ["purchases", "for-order", order.id],
    queryFn: () => api.purchases.orders({ sales_order_id: order.id, limit: 50 }),
    enabled: can("purchase_order.view"),
  });
  const shipments = useQuery({
    queryKey: ["dispatch", "shipments", order.id],
    queryFn: () => api.dispatch.shipments({ order_id: order.id }),
    enabled: can("dispatch.view"),
  });
  const lines = useQuery({
    queryKey: ["dispatch", "shippable", order.id],
    queryFn: () => api.dispatch.shippable(order.id),
    enabled: can("dispatch.view"),
  });
  const invoices = useQuery({
    queryKey: ["receivables", "invoices", order.id],
    queryFn: () => api.receivables.invoices({ order_id: order.id }),
    enabled: can("receivable.view"),
  });
  const proFormas = useQuery({
    queryKey: ["documents", "from", "quotation", order.quotation_fk, "pro_forma"],
    queryFn: () => api.documents.issuedFrom("quotation", order.quotation_fk, "pro_forma"),
    enabled: can("document.view"),
  });
  const payments = useQuery({
    queryKey: ["receivables", "payments", order.id],
    queryFn: () => api.receivables.paymentsOf(order.id),
    enabled: can("receivable.view"),
  });
  /* Goods received into quarantine wait for inspection before they can be shipped. */
  const positions = useQuery({
    queryKey: ["inventory", "positions", "", ""],
    queryFn: () => api.inventory.positions(),
    enabled: can("inspection.manage"),
  });

  /* A draft raised earlier is sent as it stands, rather than raised a second time. */
  const send = useMutation({
    mutationFn: async (draft: PurchaseOrder) => {
      if (draft.state === "draft") await api.purchases.approve(draft.id);
      const issued = await api.purchases.issue(draft.id);
      await openPurchaseOrder(issued.id).catch((error: unknown) =>
        toast.show("error", describe(error).message),
      );
      return issued;
    },
    onSuccess: (issued) => {
      toast.show("success", `${issued.number} issued.`);
      void client.invalidateQueries({ queryKey: ["purchases"] });
      void client.invalidateQueries({ queryKey: ["sales"] });
    },
    onError: (error) => toast.show("error", describe(error).message),
  });
  const print = useMutation({
    mutationFn: async ({
      type,
      source,
      id,
      choice,
    }: {
      type: "invoice" | "pro_forma";
      source: "sales_invoice" | "quotation";
      id: string;
      choice: PaymentChoice;
    }) =>
      openIssued(
        await api.documents.issue({
          type_code: type,
          source_type: source,
          source_id: id,
          ...choice,
        }),
      ),
    onSuccess: () => {
      setOpen(null);
      void client.invalidateQueries({ queryKey: ["documents"] });
    },
    onError: (error) => toast.show("error", describe(error).message),
  });
  const told = (error: unknown) => toast.show("error", describe(error).message);
  const openFirstInvoice = async () => {
    try {
      const [bill] = await api.receivables.invoices({ order_id: order.id });
      if (bill) setOpen({ kind: "invoice-pdf", invoiceId: bill.id, number: bill.number });
      else toast.show("error", "Nothing has been received on this order to invoice yet.");
    } catch (error) {
      told(error);
    }
  };

  const live = order.lines.filter((line) => line.state !== "cancelled");
  const bought = live.filter((line) => line.source_kind === "supplier");
  const procured = bought.every((line) => Number(line.quantity_to_procure) <= 0);
  const received = bought.every((line) => line.state === "fulfilled");

  const products = new Set(bought.map((line) => line.product_fk));
  const held = (positions.data ?? []).find(
    (row) => products.has(row.product_id) && Number(row.quarantine) > 0,
  );

  const orders = (purchases.data ?? []).filter((item) => item.state !== "cancelled");
  const drafts = orders.filter((item) => WAITING.includes(item.state));
  const sent = orders.filter((item) => SENT.includes(item.state));
  const arriving = sent.filter((item) => ["issued", "partially_received"].includes(item.state));

  const consignments = (shipments.data ?? []).filter((item) => item.state !== "cancelled");
  const unsent = consignments.find((item) => item.waybill === null);
  const onTheRoad = consignments.find((item) => item.state === "dispatched");
  const dispatched = consignments.some((item) => item.waybill !== null);
  const delivered = consignments.some((item) =>
    ["delivered", "partially_delivered"].includes(item.state),
  );

  const invoiced = (invoices.data ?? []).length > 0;
  const paid = Number(order.amount_paid);
  /* What the customer withholds is not owed by them: paid less it, the order is paid. */
  const settled = Number(difference(order.balance_due, order.invoice_withholding)) <= 0;
  const owed = Number(order.invoice_outstanding) > 0;

  /* Services never go onto a waybill; goods do, stocked or bought in for the order. */
  const ships = !lines.data || lines.data.some((line) => line.ships);

  const stages: { label: string; done: boolean }[] = [
    { label: "Accepted", done: true },
    ...(bought.length > 0
      ? [
          { label: "Ordered from supplier", done: procured },
          { label: "Goods received", done: received },
        ]
      : []),
    ...(ships
      ? [
          { label: "Dispatched", done: dispatched },
          { label: "Delivered", done: delivered },
        ]
      : []),
    { label: "Paid", done: settled },
  ];

  /* Delivered, or a service with nothing to deliver: only the customer's money is awaited. */
  const finished = delivered || !ships;

  const next: Step | null = (() => {
    if (order.state === "cancelled") return null;
    if (bought.length > 0 && !procured) {
      const draft = drafts[0];
      if (draft && can("purchase_order.approve")) {
        return { label: "Issue purchase order to supplier", run: () => send.mutate(draft) };
      }
      if (!draft && can("purchase_order.manage")) {
        return { label: "Order from supplier", run: () => setOpen({ kind: "raise" }) };
      }
    }
    if (bought.length > 0 && !received && arriving[0] && can("goods_receipt.manage")) {
      const order = arriving[0];
      return { label: "Receive goods", run: () => setOpen({ kind: "receive", order }) };
    }
    if (held && !dispatched) {
      return {
        label: "Inspect goods",
        run: () => setOpen({ kind: "inspect", position: held }),
      };
    }
    if (ships && !dispatched && can("dispatch.manage")) {
      return unsent
        ? {
            label: `Dispatch ${unsent.number}`,
            run: () => setOpen({ kind: "shipment", shipmentId: unsent.id }),
          }
        : { label: "Prepare shipment", run: () => setOpen({ kind: "prepare" }) };
    }
    if (onTheRoad && !delivered && can("dispatch.manage")) {
      return {
        label: "Record delivery",
        run: () => setOpen({ kind: "deliver", shipment: onTheRoad }),
      };
    }
    return null;
  })();

  const waybill = consignments.map((item) => item.waybill).find((link) => link !== null) ?? null;
  const customer = { id: order.customer_fk, name: order.customer_name ?? "Customer" };
  const bills = invoices.data ?? [];
  const firstBill = bills[0];
  /* Delivered before delivery billed by itself: the invoice is made when it is asked for. */
  const unbilled =
    invoices.isSuccess &&
    lines.isSuccess &&
    !invoiced &&
    (delivered || (!ships && received)) &&
    order.state !== "cancelled";
  const canBill =
    can("sales_invoice.issue") || can("receipt.manage") || can("proof_of_delivery.capture");
  const priced = (proFormas.data ?? []).filter((item) => !item.replaced_at && !item.cancelled_at);
  const paidIn = payments.data ?? [];
  const lastPayment = paidIn[paidIn.length - 1];
  const canPay = order.state !== "cancelled" && !settled && can("receipt.manage");
  const pay = () => setOpen({ kind: finished || owed ? "receipt" : "deposit" });
  const receiptFor = (payment: { kind: "customer_receipt" | "customer_deposit"; id: string }) =>
    void openPaymentReceipt(payment.kind, payment.id).then(
      () => client.invalidateQueries({ queryKey: ["documents"] }),
      told,
    );

  return (
    <>
      <Card
        title="Progress"
        actions={
          <div className="row gap-2 wrap">
            {priced[0] ? (
              <Button
                tone="plain"
                size="compact"
                onClick={() =>
                  priced.length > 1
                    ? setOpen({ kind: "pro-forma" })
                    : void openIssued(priced[0]!).catch(told)
                }
              >
                Pro forma PDF
              </Button>
            ) : null}
            {sent[0] ? (
              <Button
                tone="plain"
                size="compact"
                onClick={() => void openPurchaseOrder(sent[0]!.id).catch(told)}
              >
                {sent[0].number}
              </Button>
            ) : null}
            {waybill ? (
              <Button
                tone="plain"
                size="compact"
                onClick={() => void openIssued(waybill).catch(told)}
              >
                Waybill PDF
              </Button>
            ) : null}
            {can("document.issue")
              ? bills.map((bill) => (
                  <Button
                    key={bill.id}
                    tone="plain"
                    size="compact"
                    onClick={() =>
                      setOpen({ kind: "invoice-pdf", invoiceId: bill.id, number: bill.number })
                    }
                  >
                    {bills.length > 1 ? bill.number : "Sales invoice PDF"}
                  </Button>
                ))
              : null}
            {unbilled && canBill && can("document.issue") ? (
              <Button
                tone="plain"
                size="compact"
                onClick={() => setOpen({ kind: "due", thenInvoice: true })}
              >
                Sales invoice PDF
              </Button>
            ) : null}
            {lastPayment && can("document.issue") ? (
              <Button
                tone={settled ? "primary" : "plain"}
                size="compact"
                onClick={() => receiptFor(lastPayment)}
              >
                Payment receipt
              </Button>
            ) : null}
            {canPay ? (
              <Button tone={next ? "secondary" : "primary"} size="compact" onClick={pay}>
                Record payment
              </Button>
            ) : null}
            {next ? (
              <Button tone="primary" size="compact" busy={send.isPending} onClick={next.run}>
                {next.label}
              </Button>
            ) : null}
            <RowMenu
              label={`More for ${order.number}`}
              items={[
                can("document.issue") && {
                  label: priced.length > 0 ? "New pro forma" : "Pro forma",
                  onSelect: () => setOpen({ kind: "pro-forma" }),
                },
                firstBill !== undefined &&
                  can("document.issue") && {
                    label: "Invoice PDF",
                    onSelect: () =>
                      setOpen({
                        kind: "invoice-pdf",
                        invoiceId: firstBill.id,
                        number: firstBill.number,
                      }),
                  },
                ...(paidIn.length > 1 && can("document.issue")
                  ? paidIn.map((payment) => ({
                      label: `Receipt ${payment.number}`,
                      onSelect: () => receiptFor(payment),
                    }))
                  : []),
              ]}
            />
          </div>
        }
      >
        <div className="stack gap-3">
          <ol className="journey">
            {stages.map((stage) => (
              <li
                key={stage.label}
                className={`journey__stage${stage.done ? " journey__stage--done" : ""}`}
              >
                {stage.label}
              </li>
            ))}
          </ol>
          <div className="row gap-2">
            <StatusChip tone={settled ? "ok" : paid > 0 ? "warning" : "neutral"}>
              {settled ? "Paid" : paid > 0 ? "Part paid" : "Not paid"}
            </StatusChip>
            <span className="caption">
              {money(order.amount_paid, currency)} of {money(order.total_payable, currency)}
            </span>
            {!settled && order.state !== "cancelled" && (finished || order.payment_due_on) ? (
              <span className="caption">
                {order.payment_due_on
                  ? `Payment due ${formatDate(order.payment_due_on)}`
                  : "Payment date not set"}
                {can("receipt.manage") || can("sales_invoice.issue") ? (
                  <>
                    {" · "}
                    <button
                      type="button"
                      className="text-button"
                      onClick={() => setOpen({ kind: "due" })}
                    >
                      Change
                    </button>
                  </>
                ) : null}
              </span>
            ) : null}
          </div>
        </div>
      </Card>

      {open?.kind === "raise" ? (
        <RaiseDialog presetSalesOrderId={order.id} onClose={() => setOpen(null)} />
      ) : null}
      {open?.kind === "receive" ? (
        <ReceiveDialog order={open.order} onClose={() => setOpen(null)} />
      ) : null}
      {open?.kind === "prepare" ? (
        <PrepareDialog
          orderId={order.id}
          onClose={() => setOpen(null)}
          onPrepared={(id) => setOpen({ kind: "shipment", shipmentId: id })}
        />
      ) : null}
      {open?.kind === "shipment" ? (
        <ShipmentDialog shipmentId={open.shipmentId} onClose={() => setOpen(null)} />
      ) : null}
      {open?.kind === "deliver" ? (
        <DeliveryDialog
          shipment={open.shipment}
          onClose={() => setOpen(null)}
          onDone={() => {
            void client.invalidateQueries({ queryKey: ["dispatch"] });
            void client.invalidateQueries({ queryKey: ["sales"] });
            void client.invalidateQueries({ queryKey: ["inventory"] });
          }}
        />
      ) : null}
      {open?.kind === "inspect" ? (
        <InspectDialog position={open.position} onClose={() => setOpen(null)} />
      ) : null}
      {open?.kind === "deposit" ? (
        <DepositDialog
          title={`Payment for ${order.number}`}
          preset={{
            customer,
            orderId: order.id,
            amount: difference(order.balance_due, order.invoice_withholding),
          }}
          onRecorded={(made) =>
            can("document.issue") ? receiptFor({ kind: "customer_deposit", id: made.id }) : null
          }
          onClose={() => setOpen(null)}
        />
      ) : null}
      {open?.kind === "receipt" ? (
        <ReceiptDialog
          title={`Payment for ${order.number}`}
          preset={{
            customer,
            orderId: order.id,
            amount: difference(
              owed ? order.invoice_outstanding : order.balance_due,
              order.invoice_withholding,
            ),
            withheld: order.invoice_withholding,
          }}
          onRecorded={(made) =>
            can("document.issue") ? receiptFor({ kind: "customer_receipt", id: made.id }) : null
          }
          onClose={() => setOpen(null)}
        />
      ) : null}
      {open?.kind === "due" ? (
        <PaymentDueDialog
          order={order}
          unbilled={finished && !invoiced}
          onClose={() => setOpen(null)}
          onSaved={open.thenInvoice ? () => void openFirstInvoice() : undefined}
        />
      ) : null}
      {open?.kind === "pro-forma" ? (
        <GenerateDocumentDialog
          title={`Pro forma for ${order.quotation_number ?? order.number}`}
          busy={print.isPending}
          source={{ type: "quotation", id: order.quotation_fk, kind: "pro_forma" }}
          onClose={() => setOpen(null)}
          onGenerate={(choice) =>
            print.mutate({
              type: "pro_forma",
              source: "quotation",
              id: order.quotation_fk,
              choice,
            })
          }
        />
      ) : null}
      {open?.kind === "invoice-pdf" ? (
        <GenerateDocumentDialog
          title={`Invoice ${open.number}`}
          busy={print.isPending}
          onClose={() => setOpen(null)}
          onGenerate={(choice) =>
            print.mutate({ type: "invoice", source: "sales_invoice", id: open.invoiceId, choice })
          }
        />
      ) : null}
    </>
  );
}

/** When the customer is to pay, as agreed with them. */
function PaymentDueDialog({
  order,
  unbilled,
  onClose,
  onSaved,
}: {
  order: SalesOrder;
  /** Delivered but not yet on the customer's account: setting the date puts it there. */
  unbilled: boolean;
  onClose: () => void;
  onSaved?: () => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const [dueOn, setDueOn] = useState(order.payment_due_on ?? "");
  const save = useMutation({
    mutationFn: () =>
      unbilled
        ? api.receivables.bill(order.id, dueOn)
        : api.receivables.setPaymentDue(order.id, dueOn),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["sales"] });
      void client.invalidateQueries({ queryKey: ["receivables"] });
      onClose();
      onSaved?.();
    },
    onError: (error) => toast.show("error", describe(error).message),
  });
  return (
    <Dialog
      title="Payment due"
      size="sm"
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            busy={save.isPending}
            disabled={!dueOn}
            onClick={() => save.mutate()}
          >
            Save
          </Button>
        </>
      }
    >
      <Field label="Date" required>
        {(id) => (
          <TextInput
            id={id}
            type="date"
            value={dueOn}
            onChange={(event) => setDueOn(event.target.value)}
          />
        )}
      </Field>
    </Dialog>
  );
}
