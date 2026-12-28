/**
 * Orders in Finance and Reports: what each was worth, what it cost and what it left, and
 * for one order, everything that happened on it with every document at hand.
 */

import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";

import { api } from "@/api/client";
import type { OrderFileEntry, OrderFileSummary, OrderPaper } from "@/api/types";
import { recordPath } from "@/components/links";
import { openIssued } from "@/components/payment";
import {
  Button,
  Card,
  EmptyState,
  Field,
  Skeleton,
  StatusChip,
  Tabs,
  TextInput,
  useToast,
} from "@/components/primitives";
import { isZero } from "@/lib/decimal";
import { describe } from "@/lib/errors";
import { date as formatDate, money } from "@/lib/format";
import { showDocument } from "@/lib/paper";
import { useCurrency } from "@/lib/session";
import { liveParameters } from "@/lib/view";
import { OrderCosts } from "@/modules/sales/OrderCosts";
import { STAGE_LABEL, STAGE_TONE } from "@/modules/sales/Orders";

const PAGE = 50;

export function OrderFiles() {
  const [parameters, setParameters] = useSearchParams();
  const open = parameters.get("order");
  const show = (id: string | null) =>
    setParameters(() => {
      const changed = liveParameters();
      if (id) changed.set("order", id);
      else changed.delete("order");
      return changed;
    });
  return open ? (
    <OneOrder id={open} onBack={() => show(null)} />
  ) : (
    <OrderList onOpen={(id) => show(id)} />
  );
}

function OrderList({ onOpen }: { onOpen: (id: string) => void }) {
  const currency = useCurrency();
  const [search, setSearch] = useState("");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [offset, setOffset] = useState(0);
  const list = useQuery({
    queryKey: ["order-files", search, start, end, offset],
    queryFn: () =>
      api.orderFiles.list({
        search: search || undefined,
        start: start || undefined,
        end: end || undefined,
        offset,
        limit: PAGE,
      }),
    placeholderData: (before) => before,
  });
  const total = list.data?.total ?? 0;
  const narrow = (set: (value: string) => void) => (value: string) => {
    set(value);
    setOffset(0);
  };

  return (
    <div className="stack gap-5">
      <Card>
        <div className="form-grid">
          <Field label="Find" optional>
            {(id) => (
              <TextInput
                id={id}
                type="search"
                value={search}
                onChange={(event) => narrow(setSearch)(event.target.value)}
                placeholder="Order, customer or reference"
              />
            )}
          </Field>
          <Field label="From" optional>
            {(id) => (
              <TextInput
                id={id}
                type="date"
                value={start}
                onChange={(event) => narrow(setStart)(event.target.value)}
              />
            )}
          </Field>
          <Field label="To" optional>
            {(id) => (
              <TextInput
                id={id}
                type="date"
                value={end}
                onChange={(event) => narrow(setEnd)(event.target.value)}
              />
            )}
          </Field>
        </div>
      </Card>
      <Card
        title="Orders"
        flush
        actions={
          total > PAGE ? (
            <>
              <Button
                tone="plain"
                size="compact"
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - PAGE))}
              >
                Previous
              </Button>
              <Button
                tone="plain"
                size="compact"
                disabled={offset + PAGE >= total}
                onClick={() => setOffset(offset + PAGE)}
              >
                Next
              </Button>
            </>
          ) : undefined
        }
      >
        {list.isPending ? (
          <div style={{ padding: "var(--space-5)" }}>
            <Skeleton rows={6} />
          </div>
        ) : list.isError ? (
          <EmptyState title={describe(list.error).message} />
        ) : list.data.items.length === 0 ? (
          <EmptyState title="No orders." />
        ) : (
          <div className="table-frame">
            <table className="table">
              <thead>
                <tr>
                  <th>Order</th>
                  <th>Status</th>
                  <th className="numeric">Payable</th>
                  <th className="numeric">Received</th>
                  <th className="numeric">Outstanding</th>
                  <th className="numeric">Costs</th>
                  <th className="numeric">Profit</th>
                </tr>
              </thead>
              <tbody>
                {list.data.items.map((item) => (
                  <tr key={item.id}>
                    <td>
                      <button
                        type="button"
                        className="text-button record-link"
                        onClick={() => onOpen(item.id)}
                      >
                        {item.number}
                      </button>
                      <div className="cell-note">
                        {formatDate(item.ordered_on)} · {item.customer}
                      </div>
                    </td>
                    <td>
                      <StatusChip tone={STAGE_TONE[item.stage]}>
                        {STAGE_LABEL[item.stage]}
                      </StatusChip>
                    </td>
                    <td className="numeric">{money(item.money.payable, currency)}</td>
                    <td className="numeric">{money(item.money.received, currency)}</td>
                    <td className="numeric">{money(item.money.outstanding, currency)}</td>
                    <td className="numeric">{money(item.money.spent, currency)}</td>
                    <td className="numeric">
                      <Profit order={item} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}

function Profit({ order }: { order: OrderFileSummary }) {
  const currency = useCurrency();
  return (
    <>
      <span className={Number(order.money.profit) < 0 ? "loss" : undefined}>
        {money(order.money.profit, currency)}
      </span>
      <div className="cell-note">
        {order.money.margin === null ? "" : `${order.money.margin}%`}
        {order.money.goods_estimated ? " · estimate" : ""}
      </div>
    </>
  );
}

type Stage = "all" | OrderFileEntry["stage"];

const STAGES: { id: Stage; label: string }[] = [
  { id: "all", label: "All" },
  { id: "quote", label: "Quotation" },
  { id: "supply", label: "Purchasing" },
  { id: "delivery", label: "Delivery" },
  { id: "cost", label: "Costs" },
  { id: "payment", label: "Payments" },
];

function OneOrder({ id, onBack }: { id: string; onBack: () => void }) {
  const currency = useCurrency();
  const [stage, setStage] = useState<Stage>("all");
  const file = useQuery({
    queryKey: ["order-files", "one", id],
    queryFn: () => api.orderFiles.read(id),
  });
  const back = (
    <Button tone="plain" size="compact" onClick={onBack}>
      All orders
    </Button>
  );
  if (file.isPending) return <Skeleton rows={8} height={28} />;
  if (file.isError) return <EmptyState title={describe(file.error).message} action={back} />;

  const { order, entries } = file.data;
  const figures = order.money;
  const rows: [string, string, boolean?][] = [
    ["Sold for, before tax", money(figures.revenue, currency)],
    [
      figures.goods_estimated ? "Cost of goods (estimate)" : "Cost of goods",
      money(figures.goods, currency),
    ],
    ...file.data.costs.map((cost): [string, string] => [
      cost.label,
      money(cost.amount, currency),
    ]),
    ...(isZero(figures.commission)
      ? []
      : [["Commission", money(figures.commission, currency)] as [string, string]]),
    ...(isZero(figures.lost)
      ? []
      : [["Written off", money(figures.lost, currency)] as [string, string]]),
    [Number(figures.profit) < 0 ? "Loss" : "Profit", money(figures.profit, currency), true],
  ];
  const shown = entries.filter((entry) => stage === "all" || entry.stage === stage);

  return (
    <div className="stack gap-5">
      <Card
        title={`${order.number} · ${order.customer}`}
        actions={
          <>
            <StatusChip tone={STAGE_TONE[order.stage]}>{STAGE_LABEL[order.stage]}</StatusChip>
            <Link to={recordPath.order(order.id)} className="text-button record-link">
              Go to order
            </Link>
            {back}
          </>
        }
      >
        <div className="order-money">
          <dl className="order-money__account">
            {rows.map(([label, value, last]) => (
              <div key={label} className={last ? "order-money__result" : undefined}>
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
          <dl className="order-money__account">
            {(
              [
                ["Payable, with tax", figures.payable],
                ["Received", figures.received],
                ["Outstanding", figures.outstanding],
              ] as const
            ).map(([label, value], index) => (
              <div key={label} className={index === 2 ? "order-money__result" : undefined}>
                <dt>{label}</dt>
                <dd>{money(value, currency)}</dd>
              </div>
            ))}
          </dl>
        </div>
      </Card>

      <Card title="History" flush>
        <div className="card__related">
          <Tabs items={STAGES} active={stage} onChange={setStage} />
        </div>
        {shown.length === 0 ? (
          <EmptyState title="Nothing here." />
        ) : (
          <div className="table-frame">
            <table className="table table--compact">
              <thead>
                <tr>
                  <th style={{ width: "12%" }}>Date</th>
                  <th style={{ width: "18%" }}>What</th>
                  <th style={{ width: "14%" }}>Number</th>
                  <th>With</th>
                  <th style={{ width: "14%" }} className="numeric">
                    Amount
                  </th>
                  <th style={{ width: "27%" }}>Documents</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((entry, index) => (
                  <tr key={`${entry.record_id}-${index}`}>
                    <td>{formatDate(entry.on)}</td>
                    <td>
                      {entry.label}
                      {entry.state ? <div className="cell-note">{entry.state}</div> : null}
                    </td>
                    <td>
                      <Opened entry={entry} orderId={order.id} />
                    </td>
                    <td>{entry.party ?? "—"}</td>
                    <td className="numeric">
                      {entry.amount === null
                        ? "—"
                        : entry.currency && entry.currency !== currency.code
                          ? `${entry.currency} ${money(entry.amount, { ...currency, symbol: "" })}`
                          : money(entry.amount, currency)}
                    </td>
                    <td>
                      <Papers papers={entry.papers} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <OrderCosts
        orderId={order.id}
        orderNumber={order.number}
        closed={order.stage === "cancelled"}
      />
    </div>
  );
}

/** The record behind an entry, opened where it is kept. */
function Opened({ entry, orderId }: { entry: OrderFileEntry; orderId: string }): ReactNode {
  const path = (
    {
      request: recordPath.request(entry.record_id),
      quotation: recordPath.quotation(entry.record_id),
      acceptance: recordPath.order(orderId),
      sales_order: recordPath.order(entry.record_id),
      supplier_request: "/sales?tab=requests",
      supplier_quotation: "/sales?tab=requests",
      purchase_order: recordPath.purchaseOrder(entry.record_id),
      goods_receipt: "/purchases?tab=receipts",
      supplier_invoice: "/purchases?tab=invoices",
      supplier_payment: "/purchases?tab=payables",
      shipment: recordPath.shipment(entry.record_id),
      sales_invoice: recordPath.invoice(entry.record_id),
      customer_credit_note: "/finance?tab=receivables",
      customer_deposit: "/finance?tab=receivables",
      customer_receipt: "/finance?tab=receivables",
      expense: "/finance?tab=expenses",
    } as Record<string, string>
  )[entry.record];
  if (!path) return entry.number;
  return (
    <Link to={path} className="text-button record-link">
      {entry.number || "Open"}
    </Link>
  );
}

function Papers({ papers }: { papers: OrderPaper[] }) {
  const toast = useToast();
  if (papers.length === 0) return <>—</>;
  const open = (paper: OrderPaper) =>
    paper.kind === "document"
      ? openIssued({ id: paper.id, number: paper.label })
      : api.attachments.file(paper.id).then((url) => showDocument(url, paper.label));
  return (
    <div className="papers">
      {papers.map((paper) => (
        <button
          key={paper.id}
          type="button"
          className="text-button record-link"
          onClick={() =>
            void open(paper).catch((error: unknown) =>
              toast.show("error", describe(error).message),
            )
          }
        >
          {paper.label}
        </button>
      ))}
    </div>
  );
}
