/**
 * Sales: what customers have asked for, what they were offered, and on what terms.
 *
 * Five views over one sequence. A request becomes a comparison, a comparison becomes
 * a quotation, and the quotation carries its own cost build-up behind a permission —
 * so the screen a sales officer works on and the screen the proprietor checks margin
 * on are the same screen, read with different rights.
 */

import { useEffect, useState } from "react";

import { Tabs } from "@/components/primitives";
import { ContextBar, PageHeading, WorkSurface } from "@/components/shell";
import { useSession } from "@/lib/session";
import { useInstruction, useView } from "@/lib/view";

import { PricingPolicy } from "./PricingPolicy";
import { QuotationBuilder } from "./QuotationBuilder";
import { Orders } from "./Orders";
import { Quotations } from "./Quotations";
import { Requests } from "./Requests";
import { SalesOverview } from "./SalesOverview";
import { Sourcing } from "./Sourcing";

type View = "overview" | "requests" | "sourcing" | "quotations" | "orders" | "policy";

const NAMES = [
  "overview",
  "requests",
  "sourcing",
  "quotations",
  "orders",
  "policy",
] as const satisfies readonly View[];

/** Building a quotation takes the whole surface, so it is a state and not a tab. */
type Building =
  | { on: true; requestId: string | null; quotationId?: string | null }
  | { on: false };

const VIEWS: { id: View; label: string; detail: string }[] = [
  {
    id: "overview",
    label: "Position",
    detail:
      "What is out with customers, what has been won, and what is waiting on you.",
  },
  {
    id: "requests",
    label: "Requests",
    detail: "Enquiries received, and what each one is still waiting for.",
  },
  {
    id: "sourcing",
    label: "Sourcing",
    detail:
      "Supplier offers against a request, compared on landed cost rather than list price.",
  },
  {
    id: "quotations",
    label: "Quotations",
    detail:
      "Offers made, their cost build-up, and the terms the customer was given.",
  },
  {
    id: "orders",
    label: "Orders",
    detail:
      "What each customer has agreed to, where every line stands, and the purchase orders serving it.",
  },
  {
    id: "policy",
    label: "Pricing policy",
    detail:
      "The margin, discount limits and instalment terms every quotation is priced by.",
  },
];

export function Sales() {
  const { can } = useSession();
  const [view, setView] = useView<View>(NAMES, "overview");
  const [focused, setFocused] = useState<string | null>(null);
  const [building, setBuilding] = useState<Building>({ on: false });
  const [asked, forget] = useInstruction("new");
  const current = VIEWS.find((item) => item.id === view) ?? VIEWS[0]!;

  const open = (next: View, requestId?: string) => {
    setFocused(requestId ?? null);
    setView(next);
  };

  /* Another screen may send the operator straight into the builder. */
  const mayQuote = can("quotation.manage");
  useEffect(() => {
    if (asked !== "quotation") return;
    forget();
    if (mayQuote) setBuilding({ on: true, requestId: null });
  }, [asked, forget, mayQuote]);

  if (building.on) {
    return (
      <QuotationBuilder
        requestId={building.requestId}
        quotationId={building.quotationId ?? null}
        onCancel={() => setBuilding({ on: false })}
        onSaved={(quotation) => {
          setBuilding({ on: false });
          setFocused(quotation.id);
          setView("quotations");
        }}
      />
    );
  }

  return (
    <>
      <ContextBar trail={["Sales", current.label]} />
      <WorkSurface>
        <PageHeading title="Sales" detail={current.detail} />
        <Tabs
          items={VIEWS.map(({ id, label }) => ({ id, label }))}
          active={view}
          onChange={(next) => open(next)}
        />
        {view === "overview" ? (
          <SalesOverview
            onOpen={(next) => open(next as View)}
            onNewQuotation={
              can("quotation.manage")
                ? () => setBuilding({ on: true, requestId: null })
                : undefined
            }
          />
        ) : null}
        {view === "requests" ? (
          <Requests
            canManage={can("rfq.manage")}
            onSource={(requestId) => open("sourcing", requestId)}
            onQuote={
              can("quotation.manage")
                ? (requestId) => setBuilding({ on: true, requestId })
                : undefined
            }
          />
        ) : null}
        {view === "sourcing" ? (
          <Sourcing
            requestId={focused}
            canManage={can("supplier_quotation.manage")}
            canAsk={can("supplier_rfq.manage")}
            onSelect={setFocused}
            onQuote={
              can("quotation.manage")
                ? (requestId) => setBuilding({ on: true, requestId })
                : undefined
            }
          />
        ) : null}
        {view === "quotations" ? (
          <Quotations
            canSeeCosting={can("costing.view")}
            canManage={can("quotation.manage")}
            canIssue={can("quotation.issue")}
            canApprove={can("quotation.approve")}
            canIssueDocument={can("document.issue")}
            canOrder={can("sales_order.manage")}
            focusId={focused}
            onConverted={(order) => open("orders", order.id)}
            onNew={
              can("quotation.manage")
                ? () => setBuilding({ on: true, requestId: null })
                : undefined
            }
            onEdit={
              can("quotation.manage")
                ? (quotationId) => setBuilding({ on: true, requestId: null, quotationId })
                : undefined
            }
          />
        ) : null}
        {view === "orders" ? (
          <Orders
            canManage={can("sales_order.manage")}
            canSeeCosting={can("costing.view")}
            focusId={focused}
          />
        ) : null}
        {view === "policy" ? (
          <PricingPolicy canManage={can("price_list.manage")} />
        ) : null}
      </WorkSurface>
    </>
  );
}
