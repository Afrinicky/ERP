/**
 * Purchases: what is bought, what arrived, what the supplier billed, and what is owed.
 *
 * Four views in the order the work happens. Quantities at the receiving bench use the
 * transactional stepper; the payment screen offers suggested amounts and carries one
 * primary action, as the design system requires.
 */

import { useState } from "react";

import { Tabs } from "@/components/primitives";
import { ContextBar, PageHeading, WorkSurface } from "@/components/shell";
import { useSession } from "@/lib/session";
import { useView } from "@/lib/view";

import { Invoices } from "./Invoices";
import { Payables } from "./Payables";
import { PurchaseOrders } from "./PurchaseOrders";
import { Receipts } from "./Receipts";

type View = "orders" | "receipts" | "invoices" | "payables";

const VIEWS: { id: View; label: string }[] = [
  {
    id: "orders",
    label: "Orders",
  },
  {
    id: "receipts",
    label: "Goods received",
  },
  {
    id: "invoices",
    label: "Supplier bills",
  },
  {
    id: "payables",
    label: "Payments",
  },
];

export function Purchases() {
  const { can } = useSession();
  const [view, setView] = useView<View>(
    ["orders", "receipts", "invoices", "payables"],
    "orders",
  );
  const [focusedOrder, setFocusedOrder] = useState<string | null>(null);
  const current = VIEWS.find((item) => item.id === view) ?? VIEWS[0]!;

  return (
    <>
      <ContextBar trail={["Purchases", current.label]} />
      <WorkSurface>
        <PageHeading title="Purchases" />
        <Tabs
          items={VIEWS.map(({ id, label }) => ({ id, label }))}
          active={view}
          onChange={(next) => {
            setFocusedOrder(null);
            setView(next);
          }}
        />
        {view === "orders" ? (
          <PurchaseOrders
            canManage={can("purchase_order.manage")}
            canApprove={can("purchase_order.approve")}
            canReceive={can("goods_receipt.manage")}
            onReceive={(orderId) => {
              setFocusedOrder(orderId);
              setView("receipts");
            }}
          />
        ) : null}
        {view === "receipts" ? (
          <Receipts canReceive={can("goods_receipt.manage")} focusOrderId={focusedOrder} />
        ) : null}
        {view === "invoices" ? (
          <Invoices
            canManage={can("supplier_invoice.manage")}
            canApproveVariance={can("match_variance.approve")}
          />
        ) : null}
        {view === "payables" ? <Payables canPay={can("payment.manage")} /> : null}
      </WorkSurface>
    </>
  );
}
