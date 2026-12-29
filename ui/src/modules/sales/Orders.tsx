/**
 * Sales orders: what the customer agreed to, where each line stands, and the purchase
 * orders serving it.
 *
 * The position is read from the lines — ordered, procured, received — and never set by
 * hand. The cost variance sits in its own card behind the costing permission, because
 * a sales officer reads the order and the proprietor reads what it is costing.
 */

import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import type { SalesOrder, SalesOrderLine } from "@/api/types";
import {
  Alert,
  Button,
  Card,
  Details,
  Dialog,
  EmptyState,
  Field,
  RowMenu,
  Select,
  Skeleton,
  StatusChip,
  TextArea,
  TextInput,
  useToast,
} from "@/components/primitives";
import { LinesEditor, type AmendLine } from "@/components/amend";
import { describe } from "@/lib/errors";
import { date as formatDate, humanise, money, quantity, editable } from "@/lib/format";
import { useCurrency, useSession } from "@/lib/session";
import { RecordLink, RecordLinks, Related, RequestLink } from "@/components/links";
import { openIssued } from "@/components/payment";
import { usePurge } from "@/components/purge";

import { OrderCosts } from "./OrderCosts";
import { OrderSteps } from "./OrderSteps";

type Tone = "neutral" | "info" | "ok" | "warning" | "error";

export const STAGE_TONE: Record<SalesOrder["stage"], Tone> = {
  to_source: "info",
  awaiting_supplier: "warning",
  ready_to_ship: "info",
  in_transit: "info",
  to_invoice: "warning",
  awaiting_payment: "warning",
  completed: "ok",
  cancelled: "neutral",
};

export const STAGE_LABEL: Record<SalesOrder["stage"], string> = {
  to_source: "To source",
  awaiting_supplier: "Awaiting supplier",
  ready_to_ship: "Ready to ship",
  in_transit: "In transit",
  to_invoice: "Awaiting payment",
  awaiting_payment: "Awaiting payment",
  completed: "Completed",
  cancelled: "Cancelled",
};

type Show = "" | "active" | "completed" | "cancelled";

function shows(order: SalesOrder, show: Show): boolean {
  if (show === "") return true;
  if (show === "active") return order.stage !== "completed" && order.stage !== "cancelled";
  return order.stage === show;
}

const LINE_LABEL: Record<SalesOrderLine["state"], string> = {
  open: "To source",
  backordered: "Awaiting supplier",
  fulfilled: "Sourced",
  cancelled: "Cancelled",
};

const LINE_TONE: Record<SalesOrderLine["state"], Tone> = {
  open: "info",
  backordered: "warning",
  fulfilled: "ok",
  cancelled: "neutral",
};

export function Orders({
  canManage,
  canSeeCosting,
  focusId,
}: {
  canManage: boolean;
  canSeeCosting: boolean;
  focusId?: string | null;
}) {
  const currency = useCurrency();
  const [show, setShow] = useState<Show>("");
  const [openId, setOpenId] = useState<string | null>(focusId ?? null);
  const [cancelling, setCancelling] = useState<SalesOrder | null>(null);
  const [editing, setEditing] = useState<SalesOrder | null>(null);
  const purge = usePurge();

  const orders = useQuery({
    queryKey: ["sales", "orders"],
    queryFn: () => api.orders.list(undefined, 200),
  });

  /* A link from another record names the order to open, whether or not it is listed. */
  useEffect(() => {
    if (focusId) setOpenId(focusId);
  }, [focusId]);
  const inList = (orders.data ?? []).find((item) => item.id === openId) ?? null;
  const single = useQuery({
    queryKey: ["sales", "orders", "one", openId],
    queryFn: () => api.orders.read(openId!),
    enabled: openId !== null && orders.isSuccess && inList === null,
  });

  const listed = (orders.data ?? []).filter((item) => shows(item, show));
  const open = inList ?? (single.data?.id === openId ? single.data : null) ?? null;

  return (
    <div className="stack gap-5">
      {open ? (
        <OrderDetail
          order={open}
          canManage={canManage}
          canSeeCosting={canSeeCosting}
          onCancel={() => setCancelling(open)}
        />
      ) : null}
      <Card
        title={`${listed.length} order${listed.length === 1 ? "" : "s"}`}
        actions={
          <Select
            aria-label="Show"
            value={show}
            onChange={(event) => setShow(event.target.value as Show)}
          >
            <option value="">All orders</option>
            <option value="active">In progress</option>
            <option value="completed">Completed</option>
            <option value="cancelled">Cancelled</option>
          </Select>
        }
        flush
      >
        {orders.isPending ? (
          <div style={{ padding: "var(--space-4)" }}>
            <Skeleton rows={5} />
          </div>
        ) : listed.length === 0 ? (
          <EmptyState title={(orders.data ?? []).length === 0 ? "No orders yet" : "No orders here"} />
        ) : (
          <div className="table-frame">
            <table className="table">
              <thead>
                <tr>
                  <th style={{ width: "14%" }}>Number</th>
                  <th>Customer</th>
                  <th style={{ width: "11%" }}>Ordered</th>
                  <th style={{ width: "11%" }}>Required by</th>
                  <th style={{ width: "14%" }} className="numeric">
                    Total
                  </th>
                  <th style={{ width: "15%" }}>Stage</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {listed.map((item) => (
                  <tr key={item.id} className={item.id === openId ? "table__row--on" : undefined}>
                    <td className="numeric">
                      {item.number}
                      {item.customer_reference ? (
                        <span className="cell-note">Their ref {item.customer_reference}</span>
                      ) : null}
                    </td>
                    <td>
                      <RecordLink kind="party" id={item.customer_fk}>
                        {item.customer_name ?? "—"}
                      </RecordLink>
                    </td>
                    <td>{formatDate(item.ordered_on)}</td>
                    <td>{item.required_by ? formatDate(item.required_by) : "—"}</td>
                    <td className="numeric">{money(item.total_payable, currency)}</td>
                    <td>
                      <StatusChip tone={STAGE_TONE[item.stage]}>{STAGE_LABEL[item.stage]}</StatusChip>
                    </td>
                    <td className="table__actions">
                      <Button
                        tone="plain"
                        size="compact"
                        onClick={() => setOpenId(item.id === openId ? null : item.id)}
                      >
                        {item.id === openId ? "Close" : "Open"}
                      </Button>
                      <RowMenu
                        label={`More for ${item.number}`}
                        items={[
                          canManage &&
                            item.state !== "cancelled" && {
                              label: "Edit",
                              onSelect: () => setEditing(item),
                            },
                          purge.item("sales-order", item.id, () => setOpenId(null)),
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

      {cancelling ? (
        <CancelDialog order={cancelling} onClose={() => setCancelling(null)} />
      ) : null}
      {editing ? <EditOrderDialog orderId={editing.id} onClose={() => setEditing(null)} /> : null}
      {purge.dialog}
    </div>
  );
}

function EditOrderDialog({ orderId, onClose }: { orderId: string; onClose: () => void }) {
  const client = useQueryClient();
  const toast = useToast();
  const currency = useCurrency();
  const order = useQuery({
    queryKey: ["sales", "orders", "one", orderId],
    queryFn: () => api.orders.read(orderId),
  });
  const [form, setForm] = useState<{
    lines: AmendLine[];
    customer_reference: string;
    required_by: string;
    notes: string;
  } | null>(null);
  useEffect(() => {
    const loaded = order.data;
    if (!loaded || form) return;
    setForm({
      lines: loaded.lines.map((line) => ({
        line_id: line.id,
        product_id: line.product_fk,
        description: line.description,
        quantity: editable(line.quantity_ordered),
        price: editable(line.unit_price),
        floor: Math.max(Number(line.quantity_procured), Number(line.quantity_on_hand)),
      })),
      customer_reference: loaded.customer_reference ?? "",
      required_by: loaded.required_by ?? "",
      notes: loaded.notes ?? "",
    });
  }, [order.data, form]);

  const save = useMutation({
    mutationFn: () => {
      const before = new Map(order.data!.lines.map((line) => [line.id, line]));
      return api.orders.amend(orderId, {
        customer_reference: form!.customer_reference || null,
        required_by: form!.required_by || null,
        notes: form!.notes || null,
        lines: form!.lines
          .filter((line) => line.description.trim())
          .map((line) => ({
            line_id: line.line_id,
            product_id: line.product_id,
            description: line.description,
            quantity: line.quantity,
            unit_price: line.price,
            specification: line.line_id ? (before.get(line.line_id)?.specification ?? null) : null,
          })),
      });
    },
    onSuccess: (updated) => {
      toast.show("success", `${updated.number} saved.`);
      void client.invalidateQueries({ queryKey: ["sales"] });
      void client.invalidateQueries({ queryKey: ["receivables"] });
      onClose();
    },
  });

  return (
    <Dialog
      size="lg"
      title={`Edit ${order.data?.number ?? "order"}`}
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
            disabled={!form || !form.lines.some((line) => line.description.trim())}
          >
            Save
          </Button>
        </>
      }
    >
      {!form ? (
        <Skeleton rows={4} />
      ) : (
        <div className="stack gap-4">
          {save.isError ? <Alert tone="error" title={describe(save.error).message} /> : null}
          <LinesEditor
            lines={form.lines}
            onChange={(lines) => setForm({ ...form, lines })}
            priceLabel="Unit price"
            currency={currency}
          />
          <div className="form-grid">
            <Field label="Customer reference" optional>
              {(id) => (
                <TextInput
                  id={id}
                  value={form.customer_reference}
                  onChange={(event) => setForm({ ...form, customer_reference: event.target.value })}
                />
              )}
            </Field>
            <Field label="Required by" optional>
              {(id) => (
                <TextInput
                  id={id}
                  type="date"
                  value={form.required_by}
                  onChange={(event) => setForm({ ...form, required_by: event.target.value })}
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

/** Units received against units ordered, as a short bar with the figures beside it. */
function OrderDetail({
  order,
  canManage,
  canSeeCosting,
  onCancel,
}: {
  order: SalesOrder;
  canManage: boolean;
  canSeeCosting: boolean;
  onCancel: () => void;
}) {
  const currency = useCurrency();
  const live = order.state !== "cancelled" && order.state !== "fulfilled";
  return (
    <div className="stack gap-5">
      <OrderSteps order={order} />
      <Card
        title={order.number}
        actions={
          canManage && live ? (
            <Button tone="plain" size="compact" onClick={onCancel}>
              Cancel order
            </Button>
          ) : undefined
        }
        flush
      >
        <div className="card__related">
          <OrderRelated order={order} />
        </div>
        <div className="table-frame">
          <table className="table table--compact">
            <thead>
              <tr>
                <th style={{ width: "4%" }}>#</th>
                <th>Item</th>
                <th style={{ width: "9%" }}>Source</th>
                <th style={{ width: "9%" }} className="numeric">
                  Ordered
                </th>
                <th style={{ width: "9%" }} className="numeric">
                  Procured
                </th>
                <th style={{ width: "9%" }} className="numeric">
                  Received
                </th>
                <th style={{ width: "12%" }} className="numeric">
                  Unit price
                </th>
                <th style={{ width: "12%" }} className="numeric">
                  Amount
                </th>
                <th style={{ width: "12%" }}>Sourcing</th>
              </tr>
            </thead>
            <tbody>
              {order.lines.map((line) => (
                <tr key={line.id}>
                  <td className="numeric">{line.position}</td>
                  <td>
                    {line.description}
                    {line.specification ? (
                      <span className="cell-note">{line.specification}</span>
                    ) : null}
                    {line.substitution_reason ? (
                      <span className="cell-note">Substituted: {line.substitution_reason}</span>
                    ) : null}
                  </td>
                  <td className="caption">{humanise(line.source_kind)}</td>
                  <td className="numeric">
                    {quantity(line.quantity_ordered)}
                    {Number(line.quantity_cancelled) > 0 ? (
                      <span className="cell-note">−{quantity(line.quantity_cancelled)} cancelled</span>
                    ) : null}
                  </td>
                  <td className="numeric">
                    {quantity(
                      Math.max(Number(line.quantity_procured), Number(line.quantity_on_hand)),
                    )}
                  </td>
                  <td className="numeric">{quantity(line.quantity_on_hand)}</td>
                  <td className="numeric">{money(line.unit_price, currency)}</td>
                  <td className="numeric">{money(line.line_total, currency)}</td>
                  <td>
                    <StatusChip tone={LINE_TONE[line.state]}>{LINE_LABEL[line.state]}</StatusChip>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="card__foot">
          <Details
            rows={[
              ["Net", money(order.net_total, currency)],
              ["Tax", money(order.tax_total, currency)],
              ["Total payable", money(order.total_payable, currency)],
            ]}
          />
        </div>
      </Card>

      <OrderCosts orderId={order.id} orderNumber={order.number} closed={order.state === "cancelled"} />

      {canSeeCosting ? <CostVariance orderId={order.id} /> : null}
    </div>
  );
}

/**
 * What the order is tied to, each opening its own record: the customer, the quotation
 * and request it came from, and what has been raised for it since.
 *
 * The queries are the ones the progress card makes, so naming them costs nothing.
 */
function OrderRelated({ order }: { order: SalesOrder }) {
  const { can } = useSession();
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
  const toast = useToast();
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
  const priced = (proFormas.data ?? []).filter((item) => !item.replaced_at && !item.cancelled_at);
  const raised = (purchases.data ?? []).filter((item) => item.state !== "cancelled");
  const sent = (shipments.data ?? []).filter((item) => item.state !== "cancelled");
  return (
    <Related
      items={[
        [
          "Customer",
          <RecordLink kind="party" id={order.customer_fk}>
            {order.customer_name ?? "Customer"}
          </RecordLink>,
        ],
        [
          "Quotation",
          <RecordLink kind="quotation" id={order.quotation_fk}>
            {order.quotation_number ?? "Quotation"}
          </RecordLink>,
        ],
        order.request_fk !== null && [
          "Request",
          <RequestLink id={order.request_fk} />,
        ],
        priced.length > 0 && [
          "Pro forma",
          <span className="record-links">
            {priced.map((item, index) => (
              <span key={item.id}>
                {index > 0 ? ", " : null}
                <button
                  type="button"
                  className="text-button record-link"
                  onClick={() =>
                    void openIssued(item).catch((error: unknown) =>
                      toast.show("error", describe(error).message),
                    )
                  }
                >
                  {item.number}
                </button>
              </span>
            ))}
          </span>,
        ],
        ["Payment", humanise(order.payment_plan)],
        can("purchase_order.view") && [
          "Purchase orders",
          <RecordLinks
            kind="purchaseOrder"
            items={raised.map((item) => ({ id: item.id, label: item.number ?? "Draft" }))}
            empty="None yet"
          />,
        ],
        can("dispatch.view") && [
          "Shipments",
          <RecordLinks
            kind="shipment"
            items={sent.map((item) => ({ id: item.id, label: item.number }))}
            empty="None yet"
          />,
        ],
        (invoices.data ?? []).length > 0 && [
          "Customer account",
          <RecordLinks
            kind="invoice"
            items={(invoices.data ?? []).map((item) => ({ id: item.id, label: item.number }))}
            empty="None yet"
          />,
        ],
      ]}
    />
  );
}

function CostVariance({ orderId }: { orderId: string }) {
  const currency = useCurrency();
  const report = useQuery({
    queryKey: ["sales", "orders", orderId, "variance"],
    queryFn: () => api.orders.costVariance(orderId),
  });
  if (report.isPending) {
    return (
      <Card title="Cost variance">
        <Skeleton rows={3} />
      </Card>
    );
  }
  if (!report.data) return null;
  const data = report.data;
  const known = data.lines_known === data.lines.length;
  return (
    <Card
      title="Cost variance"
      subtitle={
        known ? "Internal" : `Known for ${data.lines_known} of ${data.lines.length} lines · Internal`
      }
      flush
    >
      <div className="table-frame">
        <table className="table table--compact">
          <thead>
            <tr>
              <th style={{ width: "4%" }}>#</th>
              <th>Item</th>
              <th className="numeric">Quantity</th>
              <th className="numeric">Expected / unit</th>
              <th className="numeric">Actual / unit</th>
              <th className="numeric">Difference / unit</th>
              <th className="numeric">Difference</th>
            </tr>
          </thead>
          <tbody>
            {data.lines.map((line) => (
              <tr key={line.line_id}>
                <td className="numeric">{line.position}</td>
                <td>{line.description}</td>
                <td className="numeric">{quantity(line.quantity)}</td>
                <td className="numeric">{money(line.expected_unit_cost, currency)}</td>
                <td className="numeric">
                  {line.actual_unit_cost ? money(line.actual_unit_cost, currency) : "—"}
                </td>
                <td className="numeric">{line.per_unit ? money(line.per_unit, currency) : "—"}</td>
                <td className="numeric">{line.total ? money(line.total, currency) : "—"}</td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr>
              <td colSpan={3}>Order</td>
              <td className="numeric">{money(data.expected_total, currency)}</td>
              <td className="numeric">
                {data.actual_total ? money(data.actual_total, currency) : "—"}
              </td>
              <td />
              <td className="numeric">
                {data.variance_total ? money(data.variance_total, currency) : "—"}
              </td>
            </tr>
          </tfoot>
        </table>
      </div>
    </Card>
  );
}

function CancelDialog({ order, onClose }: { order: SalesOrder; onClose: () => void }) {
  const client = useQueryClient();
  const toast = useToast();
  const [reason, setReason] = useState("");
  const cancel = useMutation({
    mutationFn: () => api.orders.cancel(order.id, reason),
    onSuccess: () => {
      toast.show("success", `${order.number} cancelled.`);
      void client.invalidateQueries({ queryKey: ["sales"] });
      onClose();
    },
  });
  return (
    <Dialog
      size="sm"
      title={`Cancel ${order.number}`}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Keep the order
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
        <Alert tone="warning" title="Outstanding quantity on every line is cancelled.">
          An order that has received goods is cancelled line by line instead.
        </Alert>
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
