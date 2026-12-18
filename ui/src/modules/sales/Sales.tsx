/**
 * Sales: what customers have asked for, what they were offered, and on what terms.
 *
 * Five views over one sequence. A request becomes a comparison, a comparison becomes
 * a quotation, and the quotation carries its own cost build-up behind a permission —
 * so the screen a sales officer works on and the screen the proprietor checks margin
 * on are the same screen, read with different rights.
 */

import { useEffect } from "react";
import { useSearchParams } from "react-router-dom";

import { Button, Tabs } from "@/components/primitives";
import { ContextBar, PageHeading, WorkSurface } from "@/components/shell";
import { useSession } from "@/lib/session";
import { useInstruction, useView } from "@/lib/view";

import { PricingPolicy } from "./PricingPolicy";
import { QuotationBuilder, type BuilderMode } from "./QuotationBuilder";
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

/**
 * Building a quotation takes the whole surface. It is held in the address, as
 * ?build=new, request:<id>, edit:<id> or copy:<id>, so stepping out to add a customer
 * or a product comes back to the same quotation.
 */
function modeOf(build: string | null, customerId: string | null): BuilderMode | null {
  if (!build) return null;
  const [kind, id] = build.split(':');
  if (kind === 'new') return { kind: 'new', customerId };
  if (!id) return null;
  if (kind === 'request') return { kind: 'request', requestId: id };
  if (kind === 'edit') return { kind: 'edit', quotationId: id };
  if (kind === 'copy') return { kind: 'copy', quotationId: id };
  return null;
}

const VIEWS: { id: View; label: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "requests", label: "Requests" },
  { id: "sourcing", label: "Supplier prices" },
  { id: "quotations", label: "Quotations" },
  { id: "orders", label: "Orders" },
  { id: "policy", label: "Pricing rules" },
];

export function Sales() {
  const { can } = useSession();
  const [view] = useView<View>(NAMES, "overview");
  const [parameters, setParameters] = useSearchParams();
  /* The record a view is opened on is in the address too, so coming back to the
     page after adding a supplier or a product lands on the same record. */
  const focused = parameters.get("focus");
  const [asked, forget] = useInstruction("new");
  const current = VIEWS.find((item) => item.id === view) ?? VIEWS[0]!;
  const mayQuote = can("quotation.manage");
  const mode = mayQuote ? modeOf(parameters.get("build"), parameters.get("customer")) : null;

  const open = (next: View, id?: string | null) =>
    setParameters(
      (currentParameters) => {
        const changed = new URLSearchParams(currentParameters);
        if (next === "overview") changed.delete("tab");
        else changed.set("tab", next);
        if (id) changed.set("focus", id);
        else changed.delete("focus");
        return changed;
      },
      { replace: true },
    );
  const setFocused = (id: string | null) => open(view, id);

  /** Open the builder; ``build`` is new, request:<id>, edit:<id> or copy:<id>. */
  const build = (what: string) =>
    setParameters((currentParameters) => {
      const next = new URLSearchParams(currentParameters);
      next.set("build", what);
      next.delete("customer");
      return next;
    });

  /* Another screen may send the operator straight into the builder. */
  useEffect(() => {
    if (asked !== "quotation") return;
    forget();
    if (mayQuote) build("new");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asked, forget, mayQuote]);

  if (mode) {
    const leave = (focus?: string) =>
      setParameters(
        (currentParameters) => {
          const next = new URLSearchParams(currentParameters);
          next.delete("build");
          next.delete("customer");
          if (focus) {
            next.set("tab", "quotations");
            next.set("focus", focus);
          }
          return next;
        },
        { replace: true },
      );
    return (
      <QuotationBuilder
        key={parameters.get("build") ?? ""}
        mode={mode}
        onCancel={() => leave()}
        onSaved={(quotation) => leave(quotation.id)}
      />
    );
  }

  return (
    <>
      <ContextBar
        trail={["Sales", current.label]}
        actions={
          mayQuote ? (
            <Button tone="primary" size="compact" onClick={() => build("new")}>
              New quotation
            </Button>
          ) : null
        }
      />
      <WorkSurface>
        <PageHeading title="Sales" />
        <Tabs
          items={VIEWS.map(({ id, label }) => ({ id, label }))}
          active={view}
          onChange={(next) => open(next)}
        />
        {view === "overview" ? (
          <SalesOverview onOpen={(next) => open(next as View)} />
        ) : null}
        {view === "requests" ? (
          <Requests
            canManage={can("rfq.manage")}
            focusId={focused}
            onFocus={setFocused}
            onSource={(requestId) => open("sourcing", requestId)}
            onQuote={
              can("quotation.manage")
                ? (requestId) => build(`request:${requestId}`)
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
                ? (requestId) => build(`request:${requestId}`)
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
            onNew={can("quotation.manage") ? () => build("new") : undefined}
            onEdit={can("quotation.manage") ? (id) => build(`edit:${id}`) : undefined}
            onCopy={can("quotation.manage") ? (id) => build(`copy:${id}`) : undefined}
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
