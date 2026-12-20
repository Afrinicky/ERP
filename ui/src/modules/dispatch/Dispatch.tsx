/**
 * Dispatch: consignments for customer orders, from the bay to the customer's signature.
 *
 * Three views in the order the work happens: what is being prepared, what is on the road,
 * and what has been closed. Each shipment opens to its own record, where the next step is
 * the one large action.
 */

import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { api } from "@/api/client";
import type { Shipment, ShipmentStateName } from "@/api/types";
import {
  Button,
  Card,
  EmptyState,
  RowMenu,
  Skeleton,
  StatusChip,
  Tabs,
  type Tone,
} from "@/components/primitives";
import { RecordLink } from "@/components/links";
import { ContextBar, PageHeading, WorkSurface } from "@/components/shell";
import { usePurge } from "@/components/purge";
import { date as formatDate, quantity } from "@/lib/format";
import { useSession } from "@/lib/session";
import { useInstruction, useView } from "@/lib/view";

import { PrepareDialog } from "./PrepareDialog";
import { ShipmentDialog } from "./ShipmentDialog";
import { DispatchDetailsDialog } from "./Steps";

type View = "preparing" | "transit" | "closed";

const VIEWS: { id: View; label: string; states: ShipmentStateName[] }[] = [
  {
    id: "preparing",
    label: "To dispatch",
    states: ["prepared", "packed"],
  },
  {
    id: "transit",
    label: "In transit",
    states: ["dispatched"],
  },
  {
    id: "closed",
    label: "Completed",
    states: ["delivered", "partially_delivered", "failed", "cancelled"],
  },
];

export const STATE_TONE: Record<ShipmentStateName, Tone> = {
  prepared: "neutral",
  packed: "info",
  dispatched: "accent",
  delivered: "ok",
  partially_delivered: "warning",
  failed: "error",
  cancelled: "neutral",
};

export function Dispatch() {
  const { can } = useSession();
  const [view, setView] = useView<View>(["preparing", "transit", "closed"], "preparing");
  const [preparing, setPreparing] = useState(false);
  const [openId, setOpenId] = useState<string | null>(null);
  /* ?order=<id> arrives from the order itself: prepare that order's shipment. */
  const [forOrder, forget] = useInstruction("order");
  const mayDispatch = can("dispatch.manage");
  useEffect(() => {
    if (!forOrder) return;
    if (mayDispatch) setPreparing(true);
    else forget();
  }, [forOrder, forget, mayDispatch]);
  /* ?shipment=<id> opens that shipment, for the step an order is waiting on. */
  const [forShipment, forgetShipment] = useInstruction("shipment");
  useEffect(() => {
    if (!forShipment) return;
    setOpenId(forShipment);
    forgetShipment();
  }, [forShipment, forgetShipment]);
  const current = VIEWS.find((item) => item.id === view) ?? VIEWS[0]!;

  const shipments = useQuery({
    queryKey: ["dispatch", "shipments"],
    queryFn: () => api.dispatch.shipments(),
  });
  const all = shipments.data ?? [];
  const rows = all.filter((item) => current.states.includes(item.state));
  const count = (states: ShipmentStateName[]) =>
    String(all.filter((item) => states.includes(item.state)).length);

  return (
    <>
      <ContextBar trail={["Deliveries", current.label]} />
      <WorkSurface>
        <PageHeading title="Deliveries" />
        <Tabs
          items={VIEWS.map(({ id, label, states }) => ({
            id,
            label: shipments.data ? `${label} · ${count(states)}` : label,
          }))}
          active={view}
          onChange={setView}
        />
        <Card
          title={current.label}
          actions={
            can("dispatch.manage") ? (
              <Button tone="primary" onClick={() => setPreparing(true)}>
                Prepare a shipment
              </Button>
            ) : undefined
          }
          flush
        >
          {shipments.isPending ? (
            <div style={{ padding: "var(--space-4)" }}>
              <Skeleton rows={4} />
            </div>
          ) : rows.length === 0 ? (
            <EmptyState
              title={
                view === "preparing"
                  ? "Nothing is being prepared."
                  : view === "transit"
                    ? "Nothing is on the road."
                    : "No consignment has been closed yet."
              }
              action={
                view === "preparing" && can("dispatch.manage") ? (
                  <Button tone="primary" onClick={() => setPreparing(true)}>
                    Prepare a shipment
                  </Button>
                ) : undefined
              }
            />
          ) : (
            <ShipmentTable rows={rows} onOpen={setOpenId} />
          )}
        </Card>
      </WorkSurface>
      {preparing ? (
        <PrepareDialog
          orderId={forOrder ?? undefined}
          onClose={() => {
            setPreparing(false);
            forget();
          }}
          onPrepared={(id) => {
            setPreparing(false);
            forget();
            setOpenId(id);
          }}
        />
      ) : null}
      {openId ? <ShipmentDialog shipmentId={openId} onClose={() => setOpenId(null)} /> : null}
    </>
  );
}

function ShipmentTable({ rows, onOpen }: { rows: Shipment[]; onOpen: (id: string) => void }) {
  const purge = usePurge();
  const { can } = useSession();
  const [editing, setEditing] = useState<Shipment | null>(null);
  return (
    <div className="table-frame">
      {purge.dialog}
      {editing ? (
        <DispatchDetailsDialog
          amend
          shipment={editing}
          onClose={() => setEditing(null)}
          onDone={() => undefined}
        />
      ) : null}
      <table className="table">
        <thead>
          <tr>
            <th style={{ width: "15%" }}>Shipment</th>
            <th style={{ width: "20%" }}>Customer</th>
            <th>Goods</th>
            <th style={{ width: "16%" }}>Carriage</th>
            <th style={{ width: "11%" }}>Dispatched</th>
            <th style={{ width: "13%" }}>Standing</th>
            <th style={{ width: "11%" }} />
          </tr>
        </thead>
        <tbody>
          {rows.map((item) => (
            <tr key={item.id}>
              <td>
                <span className="cell-strong">{item.number}</span>
                {item.waybill ? (
                  <span className="cell-note">Waybill {item.waybill.number}</span>
                ) : null}
              </td>
              <td>
                <RecordLink kind="party" id={item.customer_id}>
                  {item.customer ?? "—"}
                </RecordLink>
                {item.order_number ? (
                  <span className="cell-note">
                    <RecordLink kind="order" id={item.order_id}>
                      {item.order_number}
                    </RecordLink>
                  </span>
                ) : null}
              </td>
              <td>
                {item.lines.map((line) => `${quantity(line.quantity)} × ${line.sku}`).join(", ")}
                {item.exceptions.length ? (
                  <span className="cell-note">
                    {item.exceptions.map((entry) => entry.kind_label).join(", ")}
                  </span>
                ) : null}
              </td>
              <td>
                {item.dispatched_on ? item.mode_label : "—"}
                {item.carrier || item.driver ? (
                  <span className="cell-note">{item.carrier ?? item.driver}</span>
                ) : null}
              </td>
              <td>{item.dispatched_on ? formatDate(item.dispatched_on) : "—"}</td>
              <td>
                <StatusChip tone={STATE_TONE[item.state]}>{item.state_label}</StatusChip>
              </td>
              <td className="table__actions">
                <Button tone="plain" size="compact" onClick={() => onOpen(item.id)}>
                  Open
                </Button>
                <RowMenu
                  label={`More for ${item.number}`}
                  items={[
                    can("dispatch.manage") &&
                      item.state !== "cancelled" && {
                        label: "Edit",
                        onSelect: () => setEditing(item),
                      },
                    purge.item("shipment", item.id),
                  ]}
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
