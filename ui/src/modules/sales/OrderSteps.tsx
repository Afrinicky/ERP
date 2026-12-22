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
import { showDocument } from "@/lib/paper";
import type {
  PaymentChoice,
  PurchaseOrder,
  SalesOrder,
  Shipment,
  StockPosition,
} from "@/api/types";
import { GenerateDocumentDialog } from "@/components/payment";
import { Button, Card, StatusChip, useToast } from "@/components/primitives";
import { describe } from "@/lib/errors";
import { difference } from "@/lib/decimal";
import { money } from "@/lib/format";
import { useCurrency, useSession } from "@/lib/session";
import { PrepareDialog } from "@/modules/dispatch/PrepareDialog";
import { ShipmentDialog } from "@/modules/dispatch/ShipmentDialog";
import { DeliveryDialog } from "@/modules/dispatch/Steps";
import { DepositDialog, IssueDialog, ReceiptDialog } from "@/modules/finance/Receivables";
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
  | { kind: "invoice" }
  | { kind: "receipt" }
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
  const printInvoice = useMutation({
    mutationFn: async ({ invoiceId, choice }: { invoiceId: string; choice: PaymentChoice }) => {
      const issued = await api.documents.issue({
        type_code: "invoice",
        source_type: "sales_invoice",
        source_id: invoiceId,
        ...choice,
      });
      const url = await api.documents.file(issued.id);
      await showDocument(url, issued.number);
    },
    onSuccess: () => {
      setOpen(null);
      void client.invalidateQueries({ queryKey: ["documents"] });
    },
    onError: (error) => toast.show("error", describe(error).message),
  });

  const live = order.lines.filter((line) => line.state !== "cancelled");
  const wanted = (line: (typeof live)[number]) =>
    Number(line.quantity_ordered) - Number(line.quantity_cancelled);
  const bought = live.filter((line) => line.source_kind === "supplier");
  const procured = bought.every((line) => Number(line.quantity_procured) >= wanted(line));
  const received = bought.every((line) => Number(line.quantity_received) >= wanted(line));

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
    { label: "Invoiced", done: invoiced },
    { label: "Paid", done: settled },
  ];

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
    if ((delivered || !ships) && !invoiced && can("sales_invoice.issue")) {
      return { label: "Raise invoice", run: () => setOpen({ kind: "invoice" }) };
    }
    if (invoiced && owed && can("receipt.manage")) {
      return { label: "Record payment", run: () => setOpen({ kind: "receipt" }) };
    }
    return null;
  })();

  const waybill = consignments.map((item) => item.waybill).find((link) => link !== null) ?? null;
  const customer = { id: order.customer_fk, name: order.customer_name ?? "Customer" };
  const firstBill = (invoices.data ?? [])[0];

  return (
    <>
      <Card
        title="Progress"
        actions={
          <div className="row gap-2 wrap">
            {sent[0] ? (
              <Button
                tone="plain"
                size="compact"
                onClick={() =>
                  void openPurchaseOrder(sent[0]!.id).catch((error: unknown) =>
                    toast.show("error", describe(error).message),
                  )
                }
              >
                {sent[0].number}
              </Button>
            ) : null}
            {waybill ? (
              <Button
                tone="plain"
                size="compact"
                onClick={() =>
                  void api.documents
                    .file(waybill.id)
                    .then((url) => showDocument(url, waybill.number))
                    .catch((error: unknown) => toast.show("error", describe(error).message))
                }
              >
                Waybill PDF
              </Button>
            ) : null}
            {firstBill && can("document.issue") ? (
              <Button
                tone="plain"
                size="compact"
                onClick={() =>
                  setOpen({ kind: "invoice-pdf", invoiceId: firstBill.id, number: firstBill.number })
                }
              >
                Invoice PDF
              </Button>
            ) : null}
            {!invoiced && !settled && can("receipt.manage") ? (
              <Button tone="secondary" size="compact" onClick={() => setOpen({ kind: "deposit" })}>
                Record payment
              </Button>
            ) : null}
            {next ? (
              <Button tone="primary" size="compact" busy={send.isPending} onClick={next.run}>
                {next.label}
              </Button>
            ) : null}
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
          onClose={() => setOpen(null)}
        />
      ) : null}
      {open?.kind === "invoice" ? (
        <IssueDialog
          presetOrderId={order.id}
          presetBasis={ships ? "delivered" : "ordered"}
          onClose={() => setOpen(null)}
          onIssued={() => {
            setOpen(null);
            toast.show("success", "Invoice issued.");
          }}
        />
      ) : null}
      {open?.kind === "receipt" ? (
        <ReceiptDialog
          title={`Payment for ${order.number}`}
          preset={{
            customer,
            amount: difference(order.invoice_outstanding, order.invoice_withholding),
            withheld: order.invoice_withholding,
          }}
          onClose={() => setOpen(null)}
        />
      ) : null}
      {open?.kind === "invoice-pdf" ? (
        <GenerateDocumentDialog
          title={`Invoice ${open.number}`}
          busy={printInvoice.isPending}
          onClose={() => setOpen(null)}
          onGenerate={(choice) => printInvoice.mutate({ invoiceId: open.invoiceId, choice })}
        />
      ) : null}
    </>
  );
}
