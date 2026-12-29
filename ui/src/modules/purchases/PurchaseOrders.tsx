/**
 * Purchase orders: raised from a sales order's chosen sources or for replenishment,
 * approved, issued, received against.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import { showDocument } from "@/lib/paper";
import type {
  PurchaseLineInput,
  PurchaseOrder,
  SalesOrder,
  SuggestedOrder,
} from "@/api/types";
import {
  Alert,
  Button,
  Card,
  ConfirmDialog,
  Details,
  Dialog,
  EmptyState,
  Field,
  RadioGroup,
  RowMenu,
  Select,
  Skeleton,
  StatusChip,
  Stepper,
  TextArea,
  TextInput,
  useToast,
} from "@/components/primitives";
import { PartyFinder, ProductFinder } from "@/components/finders";
import { ResumeBar, useAutosave } from "@/lib/autosave";
import { useDetour, useResume } from "@/lib/detour";
import { liveParameters, useInstruction } from "@/lib/view";
import { RecordLink, Related } from "@/components/links";
import { usePurge } from "@/components/purge";
import { LinesEditor, type AmendLine } from "@/components/amend";
import { describe } from "@/lib/errors";
import { date as formatDate, humanise, money, quantity, editable } from "@/lib/format";
import { useCurrency, useSession } from "@/lib/session";

type Tone = "neutral" | "info" | "ok" | "warning" | "error";

export const PURCHASE_TONE: Record<PurchaseOrder["state"], Tone> = {
  draft: "neutral",
  approved: "info",
  issued: "info",
  partially_received: "warning",
  received: "ok",
  closed: "neutral",
  cancelled: "neutral",
};

export function PurchaseOrders({
  canManage,
  canApprove,
  canReceive,
  onReceive,
}: {
  canManage: boolean;
  canApprove: boolean;
  canReceive: boolean;
  onReceive: (orderId: string) => void;
}) {
  const currency = useCurrency();
  const client = useQueryClient();
  const toast = useToast();
  const [state, setState] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);
  const [raising, setRaising] = useState<RaiseState | null>(null);
  const [parameters, setParameters] = useSearchParams();
  const asked = parameters.get("new");
  const forSupplier = parameters.get("supplier");
  const [cancelling, setCancelling] = useState<PurchaseOrder | null>(null);
  const [removing, setRemoving] = useState<PurchaseOrder | null>(null);
  const [editing, setEditing] = useState<PurchaseOrder | null>(null);
  const purge = usePurge();

  /* The "New" menu opens the form straight away; a supplier's page names the supplier. */
  useEffect(() => {
    if (asked !== "order") return;
    /* Both are cleared in one change, so the instruction is not read twice. */
    setParameters(
      () => {
        const changed = liveParameters();
        changed.delete("new");
        changed.delete("supplier");
        return changed;
      },
      { replace: true },
    );
    if (!canManage) return;
    if (!forSupplier) {
      setRaising(blankRaise());
      return;
    }
    void api.parties.read(forSupplier).then(
      (party) => setRaising({ ...blankRaise(), supplier: { id: party.id, name: party.name } }),
      () => setRaising(blankRaise()),
    );
  }, [asked, forSupplier, setParameters, canManage]);

  /* Back from adding a supplier or a product: the form as it was, with the new record in it. */
  useResume<RaiseState>((saved, slot, created) => {
    if (created && slot.startsWith("line:")) {
      const line = slot.slice("line:".length);
      setRaising({
        ...saved,
        choices: { ...saved.choices, [line]: { ...saved.choices?.[line], supplier: created } },
      });
      return;
    }
    if (created && slot === "supplier") {
      setRaising({ ...saved, supplier: created });
      return;
    }
    if (created && slot.startsWith("product:")) {
      const index = Number(slot.split(":")[1]);
      void api.catalogue.read(created.id).then(
        (product) =>
          setRaising({
            ...saved,
            lines: saved.lines.map((line, position) =>
              position === index
                ? { ...line, product_id: product.id, description: product.name }
                : line,
            ),
          }),
        () => setRaising(saved),
      );
      return;
    }
    setRaising(saved);
  });

  const orders = useQuery({
    queryKey: ["purchases", "orders", state],
    queryFn: () => api.purchases.orders({ state: state || undefined, limit: 50 }),
  });

  const act = useMutation({
    mutationFn: async ({ id, action }: { id: string; action: "approve" | "issue" | "close" }) => {
      if (action === "approve") return api.purchases.approve(id);
      if (action === "close") return api.purchases.close(id);
      const issued = await api.purchases.issue(id);
      await openPurchaseOrder(issued.id).catch((error: unknown) =>
        toast.show("error", describe(error).message),
      );
      return issued;
    },
    onSuccess: (updated) => {
      toast.show("success", `${updated.number ?? "The order"} is now ${humanise(updated.state)}.`);
      void client.invalidateQueries({ queryKey: ["purchases"] });
      void client.invalidateQueries({ queryKey: ["sales"] });
    },
    onError: (error) => toast.show("error", describe(error).message),
  });

  /* An order never sent to the supplier leaves no trace but the audit trail. */
  const remove = useMutation({
    mutationFn: (order: PurchaseOrder) => api.purchases.removeOrder(order.id),
    onSuccess: (_, order) => {
      toast.show("success", `Draft for ${order.supplier_name ?? "the supplier"} deleted.`);
      setRemoving(null);
      if (openId === order.id) setOpenId(null);
      void client.invalidateQueries({ queryKey: ["purchases"] });
      void client.invalidateQueries({ queryKey: ["sales"] });
    },
    onError: (error) => {
      setRemoving(null);
      toast.show("error", describe(error).message);
    },
  });

  /* ?open=<id> arrives from a record that names this purchase order: show it. */
  const [opening, forgetOpening] = useInstruction("open");
  useEffect(() => {
    if (!opening) return;
    forgetOpening();
    setOpenId(opening);
  }, [opening, forgetOpening]);
  const inList = (orders.data ?? []).find((item) => item.id === openId) ?? null;
  const single = useQuery({
    queryKey: ["purchases", "orders", "one", openId],
    queryFn: () => api.purchases.order(openId!),
    enabled: openId !== null && orders.isSuccess && inList === null,
  });
  const open = inList ?? (single.data?.id === openId ? single.data : null) ?? null;

  return (
    <div className="stack gap-5">
      {/* The order opened sits above the list, as an order does in Sales. */}
      {open ? <OrderLines order={open} /> : null}
      <Card
        title={`${orders.data?.length ?? 0} purchase orders`}
        actions={
          <div className="row gap-2">
            <Select
              aria-label="Filter by state"
              value={state}
              onChange={(event) => setState(event.target.value)}
            >
              <option value="">Every state</option>
              <option value="draft">Draft</option>
              <option value="approved">Approved</option>
              <option value="issued">Issued</option>
              <option value="partially_received">Partially received</option>
              <option value="received">Received</option>
              <option value="closed">Closed</option>
              <option value="cancelled">Cancelled</option>
            </Select>
            {canManage ? (
              <Button tone="primary" onClick={() => setRaising(blankRaise())}>
                New purchase order
              </Button>
            ) : null}
          </div>
        }
        flush
      >
        {orders.isPending ? (
          <div style={{ padding: "var(--space-4)" }}>
            <Skeleton rows={5} />
          </div>
        ) : (orders.data ?? []).length === 0 ? (
          <EmptyState
            title="No purchase orders yet"
            action={
              canManage ? (
                <Button tone="primary" onClick={() => setRaising(blankRaise())}>
                  New purchase order
                </Button>
              ) : null
            }
          />
        ) : (
          <div className="table-frame">
            <table className="table">
              <thead>
                <tr>
                  <th style={{ width: "13%" }}>Number</th>
                  <th>Supplier</th>
                  <th style={{ width: "12%" }}>For</th>
                  <th style={{ width: "10%" }}>Ordered</th>
                  <th style={{ width: "10%" }}>Expected</th>
                  <th style={{ width: "13%" }} className="numeric">
                    Total
                  </th>
                  <th style={{ width: "13%" }}>Standing</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {(orders.data ?? []).map((item) => (
                  <tr key={item.id} className={item.id === openId ? "table__row--on" : undefined}>
                    <td className="numeric">{item.number ?? <span className="caption">Draft</span>}</td>
                    <td>
                      <RecordLink kind="party" id={item.supplier_fk}>
                        {item.supplier_name ?? "—"}
                      </RecordLink>
                    </td>
                    <td className="caption">
                      {item.sales_order_fk ? (
                        <RecordLink kind="order" id={item.sales_order_fk}>
                          {item.sales_order_number ?? "Order"}
                        </RecordLink>
                      ) : (
                        humanise(item.purpose)
                      )}
                    </td>
                    <td>{formatDate(item.ordered_on)}</td>
                    <td>{item.expected_on ? formatDate(item.expected_on) : "—"}</td>
                    <td className="numeric">{money(item.total, currency)}</td>
                    <td>
                      <StatusChip tone={PURCHASE_TONE[item.state]}>{humanise(item.state)}</StatusChip>
                    </td>
                    <td className="table__actions">
                      {canApprove && item.state === "draft" ? (
                        <Button
                          tone="plain"
                          size="compact"
                          onClick={() => act.mutate({ id: item.id, action: "approve" })}
                        >
                          Approve
                        </Button>
                      ) : null}
                      {canApprove && item.state === "approved" ? (
                        <Button
                          tone="plain"
                          size="compact"
                          onClick={() => act.mutate({ id: item.id, action: "issue" })}
                        >
                          Issue
                        </Button>
                      ) : null}
                      {canReceive && (item.state === "issued" || item.state === "partially_received") ? (
                        <Button tone="plain" size="compact" onClick={() => onReceive(item.id)}>
                          Receive
                        </Button>
                      ) : null}
                      <Button
                        tone="plain"
                        size="compact"
                        onClick={() => setOpenId(item.id === openId ? null : item.id)}
                      >
                        {item.id === openId ? "Close" : "Open"}
                      </Button>
                      <RowMenu
                        label={`More for ${item.number ?? "draft purchase order"}`}
                        items={[
                          canManage &&
                            EDITABLE.includes(item.state) && {
                              label: "Edit",
                              onSelect: () => setEditing(item),
                            },
                          item.number !== null &&
                            !["draft", "approved", "cancelled"].includes(item.state) && {
                              label: "Purchase order PDF",
                              onSelect: () =>
                                void openPurchaseOrder(item.id).catch((error: unknown) =>
                                  toast.show("error", describe(error).message),
                                ),
                            },
                          canManage &&
                            item.state === "partially_received" && {
                              label: "Close short",
                              onSelect: () => act.mutate({ id: item.id, action: "close" }),
                            },
                          canManage &&
                            UNSENT.includes(item.state) && {
                              label: "Delete",
                              tone: "danger",
                              onSelect: () => setRemoving(item),
                            },
                          canManage &&
                            item.state === "issued" && {
                              label: "Cancel order",
                              tone: "danger",
                              onSelect: () => setCancelling(item),
                            },
                          purge.item("purchase-order", item.id, () => setOpenId(null)),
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

      {raising ? <RaiseDialog restored={raising} onClose={() => setRaising(null)} /> : null}
      {editing ? <EditOrderDialog orderId={editing.id} onClose={() => setEditing(null)} /> : null}
      {purge.dialog}
      {cancelling ? (
        <CancelDialog order={cancelling} onClose={() => setCancelling(null)} />
      ) : null}
      {removing ? (
        <ConfirmDialog
          title="Delete purchase order"
          record={`Draft for ${removing.supplier_name ?? "supplier"} · ${money(removing.total, currency)}`}
          consequence="This cannot be undone."
          confirmLabel="Delete"
          busy={remove.isPending}
          onConfirm={() => remove.mutate(removing)}
          onClose={() => setRemoving(null)}
        />
      ) : null}
    </div>
  );
}

/** Never sent to the supplier: still the business's own to change or throw away. */
const UNSENT = ["draft", "approved"];

const EDITABLE = ["draft", "approved", "issued", "partially_received", "received"];

function EditOrderDialog({ orderId, onClose }: { orderId: string; onClose: () => void }) {
  const client = useQueryClient();
  const toast = useToast();
  const currency = useCurrency();
  const order = useQuery({
    queryKey: ["purchases", "orders", "one", orderId],
    queryFn: () => api.purchases.order(orderId),
  });
  const [form, setForm] = useState<{
    supplier: { id: string; name: string } | null;
    lines: AmendLine[];
    expected_on: string;
    supplier_reference: string;
    notes: string;
    salesOrderId: string;
  } | null>(null);
  /* Bought before it was said who for: it can still be put against a customer's order. */
  const unassigned = order.data !== undefined && order.data.sales_order_fk === null;
  const wanting = useWantingOrders(unassigned);
  useEffect(() => {
    const loaded = order.data;
    if (!loaded || form) return;
    setForm({
      supplier: { id: loaded.supplier_fk, name: loaded.supplier_name ?? "Supplier" },
      lines: loaded.lines.map((line) => ({
        line_id: line.id,
        product_id: line.product_fk,
        description: line.description,
        quantity: editable(line.quantity_ordered),
        price: editable(line.unit_cost),
        floor: Math.max(Number(line.quantity_received), Number(line.quantity_invoiced)),
      })),
      expected_on: loaded.expected_on ?? "",
      supplier_reference: loaded.supplier_reference ?? "",
      notes: loaded.notes ?? "",
      salesOrderId: "",
    });
  }, [order.data, form]);

  const save = useMutation({
    mutationFn: () => {
      const loaded = order.data!;
      const current = form!;
      const before = new Map(loaded.lines.map((line) => [line.id, line]));
      return api.purchases.amend(orderId, {
        supplier_id: current.supplier!.id,
        sales_order_id: current.salesOrderId || loaded.sales_order_fk,
        warehouse_id: loaded.warehouse_fk,
        currency_code: loaded.currency_code,
        exchange_rate: loaded.exchange_rate,
        expected_on: current.expected_on || null,
        supplier_reference: current.supplier_reference || null,
        notes: current.notes || null,
        lines: current.lines
          .filter((line) => line.description.trim())
          .map((line) => {
            const earlier = line.line_id ? before.get(line.line_id) : undefined;
            return {
              line_id: line.line_id,
              product_id: line.product_id,
              description: line.description,
              quantity: line.quantity,
              unit_cost: line.price,
              sales_order_line_id: earlier?.sales_order_line_fk ?? null,
              discount_rate: earlier?.discount_rate,
              expected_on: earlier?.expected_on ?? null,
              notes: earlier?.notes ?? null,
            };
          }),
      });
    },
    onSuccess: (updated) => {
      toast.show("success", `${updated.number ?? "The draft"} saved.`);
      void client.invalidateQueries({ queryKey: ["purchases"] });
      void client.invalidateQueries({ queryKey: ["sales"] });
      void client.invalidateQueries({ queryKey: ["documents"] });
      onClose();
    },
  });

  const loaded = order.data;
  const started = loaded?.lines.some(
    (line) => Number(line.quantity_received) > 0 || Number(line.quantity_invoiced) > 0,
  );
  return (
    <Dialog
      size="lg"
      title={`Edit ${loaded?.number ?? "purchase order"}`}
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
            disabled={!form?.supplier || !form.lines.some((line) => line.description.trim())}
          >
            Save
          </Button>
        </>
      }
    >
      {!form || !loaded ? (
        <Skeleton rows={4} />
      ) : (
        <div className="stack gap-4">
          {save.isError ? <Alert tone="error" title={describe(save.error).message} /> : null}
          {started ? (
            <Details rows={[["Supplier", form.supplier?.name ?? "—"]]} />
          ) : (
            <PartyFinder
              label="Supplier"
              kind="supplier"
              selected={form.supplier}
              onSelect={(party) =>
                setForm({ ...form, supplier: party ? { id: party.id, name: party.name } : null })
              }
            />
          )}
          {unassigned && wanting.orders.length > 0 ? (
            <Field label="Customer order" optional>
              {(id) => (
                <Select
                  id={id}
                  value={form.salesOrderId}
                  onChange={(event) => setForm({ ...form, salesOrderId: event.target.value })}
                >
                  <option value="">None, for stock</option>
                  {wanting.orders.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.number} · {item.customer_name ?? "Customer"}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          ) : null}
          <LinesEditor
            lines={form.lines}
            onChange={(lines) => setForm({ ...form, lines })}
            priceLabel="Unit cost"
            currency={currency}
          />
          <div className="form-grid">
            <Field label="Expected on" optional>
              {(id) => (
                <TextInput
                  id={id}
                  type="date"
                  value={form.expected_on}
                  onChange={(event) => setForm({ ...form, expected_on: event.target.value })}
                />
              )}
            </Field>
            <Field label="Supplier reference" optional>
              {(id) => (
                <TextInput
                  id={id}
                  value={form.supplier_reference}
                  onChange={(event) => setForm({ ...form, supplier_reference: event.target.value })}
                />
              )}
            </Field>
          </div>
          <Field label="Notes" optional>
            {(id) => (
              <TextArea
                id={id}
                rows={2}
                value={form.notes}
                onChange={(event) => setForm({ ...form, notes: event.target.value })}
              />
            )}
          </Field>
        </div>
      )}
    </Dialog>
  );
}

function OrderLines({ order }: { order: PurchaseOrder }) {
  const currency = useCurrency();
  return (
    <Card title={order.number ?? "Draft purchase order"} flush>
      <div className="card__related">
        <Related
          items={[
            [
              "Supplier",
              <RecordLink kind="party" id={order.supplier_fk}>
                {order.supplier_name ?? "Supplier"}
              </RecordLink>,
            ],
            order.sales_order_fk !== null && [
              "For order",
              <RecordLink kind="order" id={order.sales_order_fk}>
                {order.sales_order_number ?? "Order"}
              </RecordLink>,
            ],
            ["Currency", order.currency_code],
            order.supplier_reference !== null && ["Their reference", order.supplier_reference],
          ]}
        />
      </div>
      <div className="table-frame">
        <table className="table table--compact">
          <thead>
            <tr>
              <th style={{ width: "4%" }}>#</th>
              <th>Item</th>
              <th className="numeric">Ordered</th>
              <th className="numeric">Received</th>
              <th className="numeric">Accepted</th>
              <th className="numeric">Invoiced</th>
              <th className="numeric">Unit cost</th>
              <th className="numeric">Amount</th>
            </tr>
          </thead>
          <tbody>
            {order.lines.map((line) => (
              <tr key={line.id}>
                <td className="numeric">{line.position}</td>
                <td>{line.description}</td>
                <td className="numeric">{quantity(line.quantity_ordered)}</td>
                <td className="numeric">{quantity(line.quantity_received)}</td>
                <td className="numeric">
                  {quantity(line.quantity_accepted)}
                  {Number(line.quantity_rejected) > 0 ? (
                    <span className="cell-note">{quantity(line.quantity_rejected)} rejected</span>
                  ) : null}
                </td>
                <td className="numeric">{quantity(line.quantity_invoiced)}</td>
                <td className="numeric">{money(line.net_unit_cost, currency)}</td>
                <td className="numeric">{money(line.line_total, currency)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="card__foot">
        <Details
          rows={[
            ["Net", money(order.net_total, currency)],
            ["Total", money(order.total, currency)],
            ["Expected", order.expected_on ? formatDate(order.expected_on) : "Not stated"],
          ]}
        />
      </div>
    </Card>
  );
}

/**
 * Raising an order: from a sales order's chosen sources, one draft per supplier, or
 * typed for replenishment.
 */
/** Put an issued purchase order on paper and open it, to send to the supplier. */
export async function openPurchaseOrder(orderId: string): Promise<void> {
  const issued = await api.documents.issue({
    type_code: "purchase_order",
    source_type: "purchase_order",
    source_id: orderId,
  });
  const url = await api.documents.file(issued.id);
  await showDocument(url, issued.number);
}

/** The supplier and price given for an order line quoted without a supplier. */
interface Choice {
  supplier?: { id: string; name: string } | null;
  unitCost?: string;
}

/** What a purchase order holds while it is being written. */
export interface RaiseState {
  supplier: { id: string; name: string } | null;
  lines: PurchaseLineInput[];
  notes: string;
  /** Buying for a customer's order: which one, and what was chosen for its lines. */
  salesOrderId?: string;
  choices?: Record<string, Choice>;
}

/** Customer orders with something nobody has yet been asked to supply. */
function useWantingOrders(enabled = true) {
  const orders = useQuery({
    queryKey: ["sales", "orders", "for-purchasing"],
    queryFn: () => api.orders.list(undefined, 200),
    enabled,
  });
  return {
    all: orders.data ?? [],
    orders: (orders.data ?? []).filter(
      (item) =>
        item.state !== "cancelled" &&
        item.lines.some((line) => Number(line.quantity_to_procure) > 0),
    ),
    ready: orders.isSuccess,
  };
}

const RAISE_ORIGIN = "/purchases?tab=orders";

export function blankRaise(): RaiseState {
  return { supplier: null, lines: [{ description: "", quantity: "1", unit_cost: "0" }], notes: "" };
}

export function RaiseDialog({
  onClose,
  presetSalesOrderId,
  restored,
  onRaised,
}: {
  onClose: () => void;
  /** Buying for this customer order: the order is chosen and the suggestions shown. */
  presetSalesOrderId?: string;
  /** Buying for stock, as it was left: on coming back from adding a supplier or product. */
  restored?: RaiseState;
  onRaised?: (orders: PurchaseOrder[]) => void;
}) {
  const detour = useDetour();
  const client = useQueryClient();
  const toast = useToast();
  const currency = useCurrency();
  const { can } = useSession();
  const mayIssue = can("purchase_order.approve");
  const resumed = restored && (restored.supplier !== null || restored.lines.some((line) => line.description));
  const [chosenMode, setMode] = useState<"order" | "replenishment" | null>(
    presetSalesOrderId || restored?.salesOrderId ? "order" : resumed ? "replenishment" : null,
  );
  const [salesOrderId, setSalesOrderId] = useState(
    presetSalesOrderId ?? restored?.salesOrderId ?? "",
  );
  const [choices, setChoices] = useState<Record<string, Choice>>(restored?.choices ?? {});
  const start: RaiseState = restored
    ? { supplier: restored.supplier, lines: restored.lines, notes: restored.notes }
    : blankRaise();
  const [supplier, setSupplier] = useState(start.supplier);
  const [lines, setLines] = useState<PurchaseLineInput[]>(start.lines);
  const [notes, setNotes] = useState(start.notes);
  const supplierId = supplier?.id ?? "";

  /* Buying for stock is kept as it is typed, and offered back on coming back. */
  const baseline = useRef(JSON.stringify(resumed ? blankRaise() : start));
  const unchanged = useCallback(
    (state: RaiseState) => JSON.stringify(state) === baseline.current,
    [],
  );
  const autosave = useAutosave<RaiseState>({
    name: presetSalesOrderId ? null : "purchase-order:new",
    value: useMemo(() => ({ supplier, lines, notes }), [supplier, lines, notes]),
    blank: unchanged,
    restore: (state) => {
      setMode("replenishment");
      setSupplier(state.supplier);
      setLines(state.lines);
      setNotes(state.notes);
    },
    skip: Boolean(resumed),
  });

  /* Leave to add a supplier or a product, and come back to this form as it was. */
  const away = (kind: "supplier" | "product", slot: string, typed: string) =>
    detour<RaiseState>({
      kind,
      slot,
      from: "New purchase order",
      name: typed,
      state:
        mode === "order"
          ? { supplier, lines, notes, salesOrderId, choices }
          : { supplier, lines, notes },
      origin: RAISE_ORIGIN,
      preset: kind === "product" ? { item_class: "stocked" } : undefined,
    });

  const wanting = useWantingOrders();
  const chosenOrder: SalesOrder | undefined = wanting.all.find((item) => item.id === salesOrderId);
  /* The order the form was opened for stays on the list, even with nothing left to buy. */
  const openOrders =
    chosenOrder && !wanting.orders.includes(chosenOrder)
      ? [chosenOrder, ...wanting.orders]
      : wanting.orders;
  /* With no customer order to buy for, buying for stock is the only sensible start. */
  const mode =
    chosenMode ?? (wanting.ready && wanting.orders.length === 0 ? "replenishment" : "order");
  const suggestions = useQuery({
    queryKey: ["purchases", "suggest", salesOrderId],
    queryFn: () => api.purchases.suggest(salesOrderId),
    enabled: mode === "order" && Boolean(salesOrderId),
  });

  const placed = (suggestions.data ?? []).filter((item) => item.supplier_id !== null);
  const unplaced = (suggestions.data ?? [])
    .filter((item) => item.supplier_id === null)
    .flatMap((item) => item.lines);
  const choiceOf = (line: PurchaseLineInput) => {
    const choice = choices[line.sales_order_line_id ?? ""];
    return {
      supplier: choice?.supplier ?? null,
      unitCost: choice?.unitCost ?? editable(line.unit_cost),
    };
  };
  const choose = (line: PurchaseLineInput, patch: Choice) => {
    const key = line.sales_order_line_id ?? "";
    setChoices((rows) => ({ ...rows, [key]: { ...rows[key], ...patch } }));
  };
  /* One order per supplier, whether the quotation named the supplier or the buyer did. */
  const toRaise = (): SuggestedOrder[] => {
    const orders = placed.map((item) => ({ ...item, lines: [...item.lines] }));
    for (const line of unplaced) {
      const { supplier: chosen, unitCost } = choiceOf(line);
      if (!chosen) continue;
      const bought = { ...line, unit_cost: unitCost };
      const same = orders.find(
        (item) =>
          item.supplier_id === chosen.id &&
          item.currency_code === currency.code &&
          Number(item.exchange_rate) === 1,
      );
      if (same) same.lines.push(bought);
      else
        orders.push({
          supplier_id: chosen.id,
          supplier_name: chosen.name,
          currency_code: currency.code,
          exchange_rate: "1",
          expected_on: null,
          supplier_quotation_id: null,
          lines: [bought],
        });
    }
    return orders;
  };
  const priced = unplaced.every((line) => {
    const { supplier: chosen, unitCost } = choiceOf(line);
    return !chosen || (unitCost.trim() !== "" && Number(unitCost) >= 0);
  });

  const raise = useMutation({
    mutationFn: async ({
      payloads,
      send,
    }: {
      payloads: SuggestedOrder[] | null;
      send: boolean;
    }) => {
      const drafts = await raiseDrafts(payloads);
      if (!send) return drafts;
      // Approved, numbered and put on paper in one step, for whoever may approve.
      const sent: PurchaseOrder[] = [];
      for (const draft of drafts) {
        await api.purchases.approve(draft.id);
        const issued = await api.purchases.issue(draft.id);
        sent.push(issued);
        // The order stands once issued; a page that fails to open is printed again later.
        await openPurchaseOrder(issued.id).catch((error: unknown) =>
          toast.show("error", describe(error).message),
        );
      }
      return sent;
    },
    onSuccess: (raised) => {
      const numbers = raised.map((order) => order.number).filter(Boolean);
      toast.show(
        "success",
        numbers.length > 0
          ? `${numbers.join(", ")} issued.`
          : raised.length === 1
            ? "Purchase order saved as a draft."
            : `${raised.length} draft purchase orders saved, one per supplier.`,
      );
      void client.invalidateQueries({ queryKey: ["purchases"] });
      void client.invalidateQueries({ queryKey: ["sales"] });
      autosave.clear();
      onRaised?.(raised);
      onClose();
    },
  });

  const raiseDrafts = async (payloads: SuggestedOrder[] | null) => {
      if (payloads) {
        const raised: PurchaseOrder[] = [];
        for (const suggestion of payloads) {
          raised.push(
            await api.purchases.raise({
              supplier_id: suggestion.supplier_id!,
              sales_order_id: salesOrderId,
              supplier_quotation_id: suggestion.supplier_quotation_id,
              currency_code: suggestion.currency_code,
              exchange_rate: suggestion.exchange_rate,
              expected_on: suggestion.expected_on,
              lines: suggestion.lines,
            }),
          );
        }
        return raised;
      }
      return [
        await api.purchases.raise({
          supplier_id: supplierId,
          purpose: "replenishment",
          lines: lines.filter((line) => line.description.trim()),
          notes: notes || null,
        }),
      ];
  };

  const amend = (index: number, patch: Partial<PurchaseLineInput>) =>
    setLines((rows) => rows.map((row, position) => (position === index ? { ...row, ...patch } : row)));

  const ready =
    mode === "order"
      ? Boolean(salesOrderId) && priced && toRaise().length > 0
      : Boolean(supplierId) && lines.some((line) => line.description.trim());

  return (
    <Dialog
      size="lg"
      title="New purchase order"
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone={mayIssue ? "secondary" : "primary"}
            onClick={() =>
              raise.mutate({
                payloads: mode === "order" ? toRaise() : null,
                send: false,
              })
            }
            busy={raise.isPending && raise.variables?.send === false}
            disabled={!ready || raise.isPending}
          >
            Save draft
          </Button>
          {mayIssue ? (
            <Button
              tone="primary"
              onClick={() =>
                raise.mutate({
                  payloads: mode === "order" ? toRaise() : null,
                  send: true,
                })
              }
              busy={raise.isPending && raise.variables?.send === true}
              disabled={!ready || raise.isPending}
            >
              Issue to supplier
            </Button>
          ) : null}
        </>
      }
    >
      <div className="stack gap-4">
        <ResumeBar autosave={autosave} />
        {raise.isError ? <Alert tone="error" title={describe(raise.error).message} /> : null}
        <RadioGroup
          legend="Buying for"
          inline
          value={mode}
          onChange={(next) => setMode(next)}
          options={[
            { value: "replenishment", label: "Stock" },
            { value: "order", label: "A customer order" },
          ]}
        />

        {mode === "order" ? (
          <>
            <Field label="Sales order" required>
              {(id) => (
                <Select
                  id={id}
                  value={salesOrderId}
                  onChange={(event) => setSalesOrderId(event.target.value)}
                >
                  <option value="">Choose an order</option>
                  {openOrders.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.number} · {item.customer_name ?? "Customer"}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            {salesOrderId && suggestions.isPending ? <Skeleton rows={3} /> : null}
            {salesOrderId && suggestions.data && suggestions.data.length === 0 ? (
              <Alert
                tone="info"
                title={
                  chosenOrder?.lines.some((line) => Number(line.quantity_to_procure) > 0)
                    ? "Already on a draft purchase order."
                    : "Nothing left to procure on this order."
                }
              />
            ) : null}
            {suggestions.isError ? (
              <Alert tone="error" title={describe(suggestions.error).message} />
            ) : null}
            {unplaced.map((line) => {
              const choice = choiceOf(line);
              const key = line.sales_order_line_id ?? line.description;
              const others = unplaced.some((row) => row !== line && !choiceOf(row).supplier);
              return (
                <div className="stack gap-2" key={key}>
                  <p className="caption caption--strong">
                    {line.description} · {quantity(line.quantity)}
                  </p>
                  <div className="form-grid">
                    <PartyFinder
                      label="Supplier"
                      kind="supplier"
                      selected={choice.supplier}
                      onSelect={(party) =>
                        choose(line, { supplier: party ? { id: party.id, name: party.name } : null })
                      }
                      onCreate={(typed) => away("supplier", `line:${key}`, typed)}
                    />
                    <Field label="Unit cost">
                      {(id) => (
                        <TextInput
                          id={id}
                          numeric
                          inputMode="decimal"
                          value={choice.unitCost}
                          onChange={(event) => choose(line, { unitCost: event.target.value })}
                        />
                      )}
                    </Field>
                  </div>
                  {choice.supplier && others ? (
                    <div>
                      <Button
                        tone="plain"
                        size="compact"
                        onClick={() =>
                          unplaced
                            .filter((row) => !choiceOf(row).supplier)
                            .forEach((row) => choose(row, { supplier: choice.supplier }))
                        }
                      >
                        Use {choice.supplier.name} for the rest
                      </Button>
                    </div>
                  ) : null}
                </div>
              );
            })}
            {placed.map((suggestion) => (
              <Card key={suggestion.supplier_id} title={suggestion.supplier_name ?? "Supplier"} flush>
                <div className="table-frame">
                  <table className="table table--compact">
                    <thead>
                      <tr>
                        <th>Item</th>
                        <th className="numeric">Quantity</th>
                        <th className="numeric">Unit cost</th>
                      </tr>
                    </thead>
                    <tbody>
                      {suggestion.lines.map((line, index) => (
                        <tr key={index}>
                          <td>{line.description}</td>
                          <td className="numeric">{quantity(line.quantity)}</td>
                          <td className="numeric">{money(line.unit_cost, currency)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Card>
            ))}
          </>
        ) : (
          <>
            <PartyFinder
              label="Supplier"
              kind="supplier"
              selected={supplier}
              onSelect={(party) => setSupplier(party ? { id: party.id, name: party.name } : null)}
              onCreate={(typed) => away("supplier", "supplier", typed)}
              autoFocus={!supplier}
            />
            <p className="caption caption--strong">Items</p>
            {lines.map((line, index) => (
              <div className="form-grid" key={index}>
                <Field label="Product" optional full>
                  {() => (
                    <ProductFinder
                      label="Product"
                      onSelect={(product) =>
                        amend(index, { product_id: product.id, description: product.name })
                      }
                      onCreate={(typed) => away("product", `product:${index}`, typed)}
                    />
                  )}
                </Field>
                <Field label="Description" required>
                  {(id) => (
                    <TextInput
                      id={id}
                      value={line.description}
                      onChange={(event) => amend(index, { description: event.target.value })}
                    />
                  )}
                </Field>
                <Field label="Quantity">
                  {(id) => (
                    <Stepper
                      id={id}
                      size="standard"
                      min={1}
                      value={line.quantity}
                      onChange={(value) => amend(index, { quantity: value })}
                    />
                  )}
                </Field>
                <Field label="Unit cost">
                  {(id) => (
                    <TextInput
                      id={id}
                      numeric
                      inputMode="decimal"
                      value={line.unit_cost}
                      onChange={(event) => amend(index, { unit_cost: event.target.value })}
                    />
                  )}
                </Field>
              </div>
            ))}
            <div>
              <Button
                tone="plain"
                size="compact"
                onClick={() =>
                  setLines((rows) => [...rows, { description: "", quantity: "1", unit_cost: "0" }])
                }
              >
                Add item
              </Button>
            </div>
            <Field label="Notes" optional>
              {(id) => (
                <TextArea
                  id={id}
                  rows={2}
                  value={notes}
                  onChange={(event) => setNotes(event.target.value)}
                />
              )}
            </Field>
          </>
        )}
      </div>
    </Dialog>
  );
}

function CancelDialog({ order, onClose }: { order: PurchaseOrder; onClose: () => void }) {
  const client = useQueryClient();
  const toast = useToast();
  const [reason, setReason] = useState("");
  const cancel = useMutation({
    mutationFn: () => api.purchases.cancelOrder(order.id, reason),
    onSuccess: () => {
      toast.show("success", `${order.number ?? "The draft"} cancelled.`);
      void client.invalidateQueries({ queryKey: ["purchases"] });
      void client.invalidateQueries({ queryKey: ["sales"] });
      onClose();
    },
  });
  return (
    <Dialog
      size="sm"
      title={`Cancel ${order.number ?? "this draft"}`}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Keep it
          </Button>
          <Button
            tone="destructive"
            onClick={() => cancel.mutate()}
            busy={cancel.isPending}
            disabled={!reason.trim()}
          >
            Cancel the order
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {cancel.isError ? <Alert tone="error" title={describe(cancel.error).message} /> : null}
        <Field label="Reason" required hint="Recorded in the audit trail.">
          {(id) => (
            <TextArea
              id={id}
              rows={3}
              value={reason}
              onChange={(event) => setReason(event.target.value)}
            />
          )}
        </Field>
      </div>
    </Dialog>
  );
}
