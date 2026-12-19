/**
 * Inventory: what is held, where, in what state, and how it moves.
 *
 * Views follow the storekeeper's day: stock on hand, the order being assembled, goods
 * awaiting inspection, transfers, counts, expiry, the ledger itself, and valuation.
 */

import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { Tabs } from "@/components/primitives";
import { ContextBar, PageHeading, WorkSurface } from "@/components/shell";
import { useSession } from "@/lib/session";
import { liveParameters, useInstruction, useView } from "@/lib/view";

import { Assembly } from "./Assembly";
import { Counts } from "./Counts";
import { Expiry } from "./Expiry";
import { Inspection } from "./Inspection";
import { Movements } from "./Movements";
import { StockOnHand } from "./StockOnHand";
import { Transfers } from "./Transfers";
import { Valuation } from "./Valuation";

type View =
  | "stock"
  | "assembly"
  | "inspection"
  | "transfers"
  | "counts"
  | "expiry"
  | "ledger"
  | "valuation";

const NAMES = [
  "stock",
  "assembly",
  "inspection",
  "transfers",
  "counts",
  "expiry",
  "ledger",
  "valuation",
] as const satisfies readonly View[];

const VIEWS: { id: View; label: string; permission?: string }[] = [
  { id: "stock", label: "On hand" },
  {
    id: "assembly",
    label: "Picking",
  },
  {
    id: "inspection",
    label: "Inspection",
  },
  { id: "transfers", label: "Transfers" },
  { id: "counts", label: "Stock counts" },
  { id: "expiry", label: "Expiry" },
  { id: "ledger", label: "Movements" },
  {
    id: "valuation",
    label: "Valuation",
    permission: "costing.view",
  },
];

export function Inventory() {
  const { can } = useSession();
  const [view, setView] = useView<View>(NAMES, "stock");
  /* ?record=<sku> arrives from a product record: put some of that item on a shelf. */
  const [parameters, setParameters] = useSearchParams();
  const recordFor = parameters.get("record");
  /* ?new=opening arrives from Home and the New menu: record stock straight away. */
  const [asked, forgetAsked] = useInstruction("new");
  const [startOpening, setStartOpening] = useState(false);
  useEffect(() => {
    if (asked !== "opening") return;
    forgetAsked();
    setStartOpening(true);
  }, [asked, forgetAsked]);
  const visible = VIEWS.filter((item) => !item.permission || can(item.permission));
  const current = visible.find((item) => item.id === view) ?? visible[0]!;

  return (
    <>
      <ContextBar trail={["Stock", current.label]} />
      <WorkSurface>
        <PageHeading title="Stock" />
        <Tabs
          items={visible.map(({ id, label }) => ({ id, label }))}
          active={current.id}
          onChange={setView}
        />
        {current.id === "stock" ? (
          <StockOnHand
            key={recordFor ?? (startOpening ? "opening" : "stock")}
            canAdjust={can("stock.adjust")}
            canTransfer={can("stock.transfer")}
            showCost={can("costing.view")}
            recordFor={recordFor}
            startOpening={startOpening}
            onRecorded={() => {
              setStartOpening(false);
              setParameters(
                () => {
                  const next = liveParameters();
                  next.delete("record");
                  return next;
                },
                { replace: true },
              );
            }}
          />
        ) : null}
        {current.id === "assembly" ? <Assembly canAssemble={can("assembly.manage")} /> : null}
        {current.id === "inspection" ? <Inspection canInspect={can("inspection.manage")} /> : null}
        {current.id === "transfers" ? <Transfers canTransfer={can("stock.transfer")} /> : null}
        {current.id === "counts" ? (
          <Counts canCount={can("stock_count.manage")} canApprove={can("stock_count.approve")} />
        ) : null}
        {current.id === "expiry" ? <Expiry /> : null}
        {current.id === "ledger" ? (
          <Movements canReverse={can("stock.adjust")} showCost={can("costing.view")} />
        ) : null}
        {current.id === "valuation" ? <Valuation /> : null}
      </WorkSurface>
    </>
  );
}
