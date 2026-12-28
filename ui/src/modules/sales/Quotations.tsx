/**
 * Quotations: the offer, and the cost build-up behind it.
 *
 * The build-up is a separate request, behind the costing permission. A sales officer
 * sees the offer; the proprietor sees what it is made of. The same record, read with
 * different rights.
 */

import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import { showDocument } from "@/lib/paper";
import type { PaymentChoice, Quotation, SalesOrder } from "@/api/types";
import { GenerateDocumentDialog } from "@/components/payment";
import {
  Alert,
  Button,
  Card,
  ConfirmDialog,
  Details,
  Dialog,
  EmptyState,
  Field,
  Select,
  RowMenu,
  Skeleton,
  StatusChip,
  TextArea,
  useToast,
} from "@/components/primitives";
import { usePurge } from "@/components/purge";
import { describe } from "@/lib/errors";
import { date as formatDate, humanise, money, quantity } from "@/lib/format";
import { useCurrency } from "@/lib/session";
import { useInstruction } from "@/lib/view";
import { RecordLink, Related, RequestLink } from "@/components/links";

import { AcceptanceDialog } from "./AcceptanceDialog";
import { CostBuildUp } from "./CostBuildUp";
import { STATE_TONE } from "./SalesOverview";

/** The states from which a quotation may be put on paper. */
const ON_PAPER = ["issued", "accepted", "expired", "superseded"];
/** The states in which a quotation is still the business's own, to edit or delete. */
const EDITABLE = ["draft", "pending_approval"];

interface Paper {
  quotation: Quotation;
  typeCode: "quotation" | "pro_forma";
}

export function Quotations({
  canSeeCosting,
  canManage,
  canIssue,
  canApprove,
  canIssueDocument,
  canOrder,
  focusId,
  onConverted,
  onNew,
  onEdit,
  onCopy,
}: {
  canSeeCosting: boolean;
  canManage: boolean;
  canIssue: boolean;
  canApprove: boolean;
  canIssueDocument: boolean;
  canOrder: boolean;
  /** A quotation just saved, so the list marks it rather than leaving it to be found. */
  focusId?: string | null;
  onConverted: (order: SalesOrder) => void;
  onNew?: () => void;
  onEdit?: (id: string) => void;
  /** Start a new quotation from this one: a clone. */
  onCopy?: (id: string) => void;
}) {
  const currency = useCurrency();
  const client = useQueryClient();
  const toast = useToast();
  const [state, setState] = useState("");
  const [open, setOpen] = useState<Quotation | null>(null);
  const [deciding, setDeciding] = useState<Quotation | null>(null);
  const [revising, setRevising] = useState<Quotation | null>(null);
  const [accepting, setAccepting] = useState<Quotation | null>(null);
  const [removing, setRemoving] = useState<Quotation | null>(null);
  const [generating, setGenerating] = useState<Paper | null>(null);
  const purge = usePurge();

  /* ?open=<id> arrives from a record that names this quotation: show it. */
  const [opening, forgetOpening] = useInstruction("open");
  useEffect(() => {
    if (!opening) return;
    forgetOpening();
    void api.quotations.read(opening).then(setOpen, () => undefined);
  }, [opening, forgetOpening]);

  /* An issued quotation is changed as its next revision, under the same number. */
  const reopen = useMutation({
    mutationFn: (quotation: Quotation) => api.quotations.revise(quotation.id, "Edited"),
    onSuccess: (created) => {
      void client.invalidateQueries({ queryKey: ["sales"] });
      onEdit?.(created.id);
    },
    onError: (error) => toast.show("error", describe(error).message),
  });

  const remove = useMutation({
    mutationFn: (quotation: Quotation) => api.quotations.remove(quotation.id),
    onSuccess: (_, quotation) => {
      toast.show("success", `${quotation.number} deleted.`);
      setRemoving(null);
      void client.invalidateQueries({ queryKey: ["sales"] });
    },
    onError: (error) => toast.show("error", describe(error).message),
  });

  const convert = useMutation({
    mutationFn: (quotation: Quotation) => api.orders.convert(quotation.id, {}),
    onSuccess: (order) => {
      toast.show("success", `Converted to ${order.number}.`);
      void client.invalidateQueries({ queryKey: ["sales"] });
      onConverted(order);
    },
    onError: (error) => toast.show("error", describe(error).message),
  });

  /**
   * Put a quotation on paper.
   *
   * Two documents come off the same record: the quotation the customer was offered,
   * and the pro forma invoice they pay against. Both render through the published
   * template and both are kept as the bytes that were sent.
   */
  const onPaper = useMutation({
    mutationFn: async ({
      quotation,
      typeCode,
      choice,
    }: Paper & { choice: PaymentChoice }) => {
      const issued = await api.documents.issue({
        type_code: typeCode,
        source_type: "quotation",
        source_id: quotation.id,
        ...choice,
      });
      return { url: await api.documents.file(issued.id), number: issued.number };
    },
    onSuccess: ({ url, number }) => {
      setGenerating(null);
      void showDocument(url, number);
      void client.invalidateQueries({ queryKey: ["documents"] });
    },
    onError: (error) => toast.show("error", describe(error).message),
  });

  const quotations = useQuery({
    queryKey: ["sales", "quotations", state],
    queryFn: () =>
      api.quotations.list({ state: state || undefined, limit: 50 }),
  });

  /* An accepted quotation converts once. Where an order already serves it, the row
     opens that order rather than offering a conversion the service will refuse. */
  const orders = useQuery({
    queryKey: ["sales", "orders", "by-quotation"],
    queryFn: () => api.orders.list(undefined, 100),
    enabled: canOrder,
  });
  const orderFor = new Map((orders.data ?? []).map((order) => [order.quotation_fk, order]));

  /*
   * A quotation just saved is named above the list with the action that follows it.
   * Leaving the operator to find their own work in a list of fifty is how a saved
   * draft comes to be saved twice; opening it in a dialog would cover the actions.
   */
  const focused = focusId
    ? (quotations.data?.items.find((item) => item.id === focusId) ?? null)
    : null;

  const act = useMutation({
    mutationFn: ({
      id,
      action,
    }: {
      id: string;
      action: "submit" | "approve" | "issue";
    }) =>
      action === "submit"
        ? api.quotations.submit(id)
        : action === "approve"
          ? api.quotations.approve(id)
          : api.quotations.issue(id),
    onSuccess: (updated) => {
      toast.show(
        "success",
        `${updated.number} is now ${humanise(updated.state)}.`,
      );
      void client.invalidateQueries({ queryKey: ["sales"] });
    },
    onError: (error) => toast.show("error", describe(error).message),
  });

  const paperBusy = (quotation: Quotation, typeCode: "quotation" | "pro_forma") =>
    onPaper.isPending &&
    onPaper.variables?.quotation.id === quotation.id &&
    onPaper.variables?.typeCode === typeCode;

  /** The buttons for what follows, for a quotation just saved. */
  const nextFor = (quotation: Quotation) => (
    <>
      {onEdit && EDITABLE.includes(quotation.state) ? (
        <Button tone="secondary" size="compact" onClick={() => onEdit(quotation.id)}>
          Edit
        </Button>
      ) : null}
      {canManage && quotation.state === "draft" && quotation.requires_approval ? (
        <Button
          tone="primary"
          size="compact"
          busy={act.isPending}
          onClick={() => act.mutate({ id: quotation.id, action: "submit" })}
        >
          Send for approval
        </Button>
      ) : null}
      {canIssue && quotation.state === "draft" && !quotation.requires_approval ? (
        <Button
          tone="primary"
          size="compact"
          busy={act.isPending}
          onClick={() => act.mutate({ id: quotation.id, action: "issue" })}
        >
          Issue
        </Button>
      ) : null}
      {canIssueDocument && ON_PAPER.includes(quotation.state) ? (
        <>
          <Button
            tone="secondary"
            size="compact"
            busy={paperBusy(quotation, "quotation")}
            onClick={() => setGenerating({ quotation, typeCode: "quotation" })}
          >
            Quotation PDF
          </Button>
          <Button
            tone="secondary"
            size="compact"
            busy={paperBusy(quotation, "pro_forma")}
            onClick={() => setGenerating({ quotation, typeCode: "pro_forma" })}
          >
            Pro forma
          </Button>
        </>
      ) : null}
      {canOrder && quotation.state === "issued" ? (
        <Button tone="primary" size="compact" onClick={() => setAccepting(quotation)}>
          Customer accepted
        </Button>
      ) : null}
    </>
  );

  return (
    <div className="stack gap-5">
      {focused ? (
        <Alert
          tone="success"
          title={`${focused.number} · ${humanise(focused.state)}`}
          actions={nextFor(focused)}
        />
      ) : null}
      <Card
        title={`${quotations.data?.total ?? 0} ${(quotations.data?.total ?? 0) === 1 ? "quotation" : "quotations"}`}
        actions={
          <>
            {onNew ? (
              <Button tone="primary" size="compact" onClick={onNew}>
                New quotation
              </Button>
            ) : null}
            <Select
            aria-label="Filter by state"
            value={state}
            onChange={(event) => setState(event.target.value)}
          >
            <option value="">Every state</option>
            <option value="draft">Draft</option>
            <option value="pending_approval">Pending approval</option>
            <option value="issued">Issued</option>
            <option value="accepted">Accepted</option>
            <option value="rejected">Rejected</option>
            <option value="expired">Expired</option>
            <option value="superseded">Superseded</option>
            </Select>
          </>
        }
        flush
      >
        {quotations.isPending ? (
          <div style={{ padding: "var(--space-4)" }}>
            <Skeleton rows={5} />
          </div>
        ) : (quotations.data?.items ?? []).length === 0 ? (
          <EmptyState
            title={state ? `No ${humanise(state).toLowerCase()} quotations` : "No quotations yet"}
            action={
              onNew && !state ? (
                <Button tone="primary" onClick={onNew}>
                  New quotation
                </Button>
              ) : undefined
            }
          />
        ) : (
          <div className="table-frame">
            <table className="table table--compact">
              <thead>
                <tr>
                  <th style={{ width: "13%" }}>Number</th>
                  <th>Customer</th>
                  <th style={{ width: "11%" }}>Quoted</th>
                  <th style={{ width: "11%" }}>Valid until</th>
                  <th className="numeric" style={{ width: "15%" }}>
                    Total payable
                  </th>
                  <th style={{ width: "12%" }}>Standing</th>
                  <th style={{ width: "20%" }} />
                </tr>
              </thead>
              <tbody>
                {(quotations.data?.items ?? []).map((item) => (
                  <tr
                    key={item.id}
                    className={item.id === focusId ? "table__row--on" : undefined}
                  >
                    <td>
                      {item.number}
                      {item.revision > 1 ? (
                        <span className="cell-note">
                          Revision {item.revision}
                        </span>
                      ) : null}
                    </td>
                    <td className="table__cell--wrap">
                      <RecordLink kind="party" id={item.customer_fk}>
                        {item.customer_name ?? "—"}
                      </RecordLink>
                      {item.payment_plan === "instalment" ? (
                        <span className="cell-note">
                          {item.instalment_months} months ·{" "}
                          {humanise(item.instalment_frequency ?? "monthly")}
                        </span>
                      ) : null}
                    </td>
                    <td>{formatDate(item.quoted_on)}</td>
                    <td>
                      {item.valid_until ? formatDate(item.valid_until) : "—"}
                    </td>
                    <td className="numeric">
                      {money(item.total_payable, currency)}
                    </td>
                    <td>
                      <StatusChip tone={STATE_TONE[item.state] ?? "neutral"}>
                        {humanise(item.state)}
                      </StatusChip>
                      {item.requires_approval && item.approved_at === null ? (
                        <span className="cell-note">Approval required</span>
                      ) : null}
                    </td>
                    <td className="table__actions">
                      <Button tone="plain" size="compact" onClick={() => setOpen(item)}>
                        Open
                      </Button>
                      {onEdit && EDITABLE.includes(item.state) ? (
                        <Button tone="plain" size="compact" onClick={() => onEdit(item.id)}>
                          Edit
                        </Button>
                      ) : null}
                      {canManage && item.state === "draft" && item.requires_approval ? (
                        <Button
                          tone="plain"
                          size="compact"
                          onClick={() => act.mutate({ id: item.id, action: "submit" })}
                        >
                          Submit
                        </Button>
                      ) : null}
                      {canApprove && item.state === "pending_approval" ? (
                        <Button
                          tone="plain"
                          size="compact"
                          onClick={() => act.mutate({ id: item.id, action: "approve" })}
                        >
                          Approve
                        </Button>
                      ) : null}
                      {canIssue && item.state === "draft" && !item.requires_approval ? (
                        <Button
                          tone="plain"
                          size="compact"
                          onClick={() => act.mutate({ id: item.id, action: "issue" })}
                        >
                          Issue
                        </Button>
                      ) : null}
                      {canOrder && item.state === "issued" ? (
                        <Button tone="plain" size="compact" onClick={() => setAccepting(item)}>
                          Accept
                        </Button>
                      ) : null}
                      {canOrder && item.state === "accepted" ? (
                        orderFor.has(item.id) ? (
                          <Button
                            tone="plain"
                            size="compact"
                            onClick={() => onConverted(orderFor.get(item.id)!)}
                          >
                            {orderFor.get(item.id)!.number}
                          </Button>
                        ) : (
                          <Button
                            tone="plain"
                            size="compact"
                            busy={convert.isPending && convert.variables?.id === item.id}
                            onClick={() => convert.mutate(item)}
                          >
                            Convert
                          </Button>
                        )
                      ) : null}
                      <RowMenu
                        label={`More for ${item.number}`}
                        items={[
                          canIssueDocument &&
                            ON_PAPER.includes(item.state) && {
                              label: "Quotation PDF",
                              onSelect: () => setGenerating({ quotation: item, typeCode: "quotation" }),
                            },
                          canIssueDocument &&
                            ON_PAPER.includes(item.state) && {
                              label: "Pro forma",
                              onSelect: () => setGenerating({ quotation: item, typeCode: "pro_forma" }),
                            },
                          onCopy ? { label: "Clone", onSelect: () => onCopy(item.id) } : null,
                          canManage &&
                            item.state === "issued" && {
                              label: "Declined or expired",
                              onSelect: () => setDeciding(item),
                            },
                          canManage &&
                            onEdit !== undefined &&
                            item.state === "issued" && {
                              label: "Edit",
                              onSelect: () => reopen.mutate(item),
                            },
                          canManage &&
                            ["accepted", "rejected", "expired"].includes(item.state) && {
                              label: "Revise",
                              onSelect: () => setRevising(item),
                            },
                          canManage &&
                            EDITABLE.includes(item.state) && {
                              label: "Delete",
                              tone: "danger" as const,
                              onSelect: () => setRemoving(item),
                            },
                          purge.item("quotation", item.id, () => setOpen(null)),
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

      {open ? (
        <QuotationDetail
          quotation={open}
          order={orderFor.get(open.id) ?? null}
          canSeeCosting={canSeeCosting}
          onClose={() => setOpen(null)}
        />
      ) : null}
      {deciding ? (
        <DecideDialog quotation={deciding} onClose={() => setDeciding(null)} />
      ) : null}
      {accepting ? (
        <AcceptanceDialog
          quotation={accepting}
          onClose={() => setAccepting(null)}
          onConverted={onConverted}
        />
      ) : null}
      {revising ? (
        <ReviseDialog quotation={revising} onClose={() => setRevising(null)} />
      ) : null}
      {removing ? (
        <ConfirmDialog
          title="Delete quotation"
          record={`${removing.number} · ${removing.customer_name ?? ""}`}
          consequence="This cannot be undone."
          confirmLabel="Delete"
          busy={remove.isPending}
          onConfirm={() => remove.mutate(removing)}
          onClose={() => setRemoving(null)}
        />
      ) : null}
      {purge.dialog}
      {generating ? (
        <GenerateDocumentDialog
          title={`${generating.typeCode === "pro_forma" ? "Pro forma" : "Quotation"} for ${generating.quotation.number}`}
          busy={onPaper.isPending}
          source={{
            type: "quotation",
            id: generating.quotation.id,
            kind: generating.typeCode,
          }}
          onClose={() => setGenerating(null)}
          onGenerate={(choice) => onPaper.mutate({ ...generating, choice })}
        />
      ) : null}
    </div>
  );
}

function QuotationDetail({
  quotation,
  order,
  canSeeCosting,
  onClose,
}: {
  quotation: Quotation;
  /** The order it was converted to, if it has been. */
  order: SalesOrder | null;
  canSeeCosting: boolean;
  onClose: () => void;
}) {
  const currency = useCurrency();
  const [tab, setTab] = useState<"offer" | "costing" | "schedule">("offer");

  const costing = useQuery({
    queryKey: ["sales", "costing", quotation.id],
    queryFn: () => api.quotations.costing(quotation.id),
    enabled: canSeeCosting && tab === "costing",
  });
  const schedule = useQuery({
    queryKey: ["sales", "schedule", quotation.id],
    queryFn: () => api.quotations.schedule(quotation.id),
    enabled: tab === "schedule",
  });

  return (
    <Dialog
      size="lg"
      title={`${quotation.number}${quotation.revision > 1 ? ` revision ${quotation.revision}` : ""}`}
      onClose={onClose}
    >
      <div className="stack gap-4">
        <div className="row gap-2">
          <Button
            tone={tab === "offer" ? "primary" : "plain"}
            size="compact"
            onClick={() => setTab("offer")}
          >
            The offer
          </Button>
          {canSeeCosting ? (
            <Button
              tone={tab === "costing" ? "primary" : "plain"}
              size="compact"
              onClick={() => setTab("costing")}
            >
              Cost build-up
            </Button>
          ) : null}
          {quotation.payment_plan === "instalment" ? (
            <Button
              tone={tab === "schedule" ? "primary" : "plain"}
              size="compact"
              onClick={() => setTab("schedule")}
            >
              Repayment schedule
            </Button>
          ) : null}
        </div>

        {tab === "offer" ? (
          <div className="stack gap-4">
            <Related
              items={[
                [
                  "Customer",
                  <RecordLink kind="party" id={quotation.customer_fk}>
                    {quotation.customer_name ?? "Customer"}
                  </RecordLink>,
                ],
                quotation.request_fk !== null && [
                  "Request",
                  <RequestLink id={quotation.request_fk} />,
                ],
                order !== null && [
                  "Order",
                  <RecordLink kind="order" id={order.id}>
                    {order.number}
                  </RecordLink>,
                ],
              ]}
            />
            <Details
              rows={[
                ["Quoted", formatDate(quotation.quoted_on)],
                [
                  "Valid until",
                  quotation.valid_until
                    ? formatDate(quotation.valid_until)
                    : "No expiry",
                ],
                ["Standing", humanise(quotation.state)],
              ]}
            />
            <div className="table-frame">
              <table className="table table--compact">
                <thead>
                  <tr>
                    <th className="numeric" style={{ width: "6%" }}>
                      #
                    </th>
                    <th>Item</th>
                    <th className="numeric" style={{ width: "11%" }}>
                      Quantity
                    </th>
                    <th className="numeric" style={{ width: "14%" }}>
                      Unit price
                    </th>
                    <th className="numeric" style={{ width: "12%" }}>
                      Discount
                    </th>
                    <th className="numeric" style={{ width: "13%" }}>
                      Tax
                    </th>
                    <th className="numeric" style={{ width: "15%" }}>
                      Amount
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {quotation.lines.map((line) => (
                    <tr key={line.id}>
                      <td className="numeric">{line.position}</td>
                      <td className="table__cell--wrap">
                        {line.description}
                        {line.specification ? (
                          <span className="cell-note">
                            {line.specification}
                          </span>
                        ) : null}
                      </td>
                      <td className="numeric">{quantity(line.quantity)}</td>
                      <td className="numeric">
                        {money(line.unit_net_price, currency)}
                      </td>
                      <td className="numeric">
                        {money(line.discount_amount, currency)}
                      </td>
                      <td className="numeric">
                        {money(line.tax_amount, currency)}
                      </td>
                      <td className="numeric">
                        {money(line.total_payable, currency)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Details
              rows={[
                ["Net of discount", money(quotation.net_total, currency)],
                ...(quotation.payment_plan === "instalment"
                  ? ([
                      [
                        "Finance charge",
                        money(quotation.finance_charge_total, currency),
                      ],
                    ] as [string, string][])
                  : []),
                ["Tax", money(quotation.tax_total, currency)],
                ["Total payable", money(quotation.total_payable, currency)],
              ]}
            />
            {quotation.terms ? (
              <p className="muted">{quotation.terms}</p>
            ) : null}
          </div>
        ) : null}

        {tab === "costing" ? (
          costing.isPending ? (
            <Skeleton rows={6} />
          ) : costing.data ? (
            <CostBuildUp costing={costing.data} />
          ) : (
            <EmptyState title="The cost build-up is not available." />
          )
        ) : null}

        {tab === "schedule" ? (
          schedule.isPending ? (
            <Skeleton rows={5} />
          ) : schedule.data ? (
            <div className="stack gap-4">
              <Details
                rows={[
                  ["Deposit", money(schedule.data.deposit, currency)],
                  [
                    "Instalment",
                    money(schedule.data.instalment_amount, currency),
                  ],
                  ["Frequency", humanise(schedule.data.frequency ?? "monthly")],
                  ["Duration", `${schedule.data.duration_months ?? 0} months`],
                  [
                    "First due",
                    schedule.data.first_due_on
                      ? formatDate(schedule.data.first_due_on)
                      : "—",
                  ],
                  [
                    "Final due",
                    schedule.data.final_due_on
                      ? formatDate(schedule.data.final_due_on)
                      : "—",
                  ],
                  [
                    "Finance charge",
                    money(schedule.data.finance_charge, currency),
                  ],
                  [
                    "Total payable",
                    money(schedule.data.total_payable, currency),
                  ],
                ]}
              />
              <div className="table-frame">
                <table className="table table--compact">
                  <thead>
                    <tr>
                      <th className="numeric" style={{ width: "10%" }}>
                        #
                      </th>
                      <th style={{ width: "30%" }}>Due</th>
                      <th className="numeric" style={{ width: "30%" }}>
                        Amount
                      </th>
                      <th style={{ width: "30%" }}>Standing</th>
                    </tr>
                  </thead>
                  <tbody>
                    {schedule.data.instalments.map((row) => (
                      <tr key={row.id}>
                        <td className="numeric">
                          {row.is_deposit ? "" : row.sequence}
                        </td>
                        <td>{formatDate(row.due_on)}</td>
                        <td className="numeric">
                          {money(row.amount, currency)}
                        </td>
                        <td>
                          <StatusChip
                            tone={row.is_deposit ? "accent" : "neutral"}
                          >
                            {row.is_deposit ? "Deposit" : humanise(row.state)}
                          </StatusChip>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ) : (
            <EmptyState title="No schedule has been generated." />
          )
        ) : null}
      </div>
    </Dialog>
  );
}

function DecideDialog({
  quotation,
  onClose,
}: {
  quotation: Quotation;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const [state, setState] = useState("rejected");
  const [reason, setReason] = useState("");

  const decide = useMutation({
    mutationFn: () =>
      api.quotations.decide(quotation.id, { state, reason: reason || null }),
    onSuccess: (updated) => {
      toast.show(
        "success",
        `${updated.number} recorded as ${humanise(updated.state)}.`,
      );
      void client.invalidateQueries({ queryKey: ["sales"] });
      onClose();
    },
  });

  return (
    <Dialog
      title={`Record the answer to ${quotation.number}`}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={() => decide.mutate()} busy={decide.isPending}>
            Record
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {decide.isError ? (
          <Alert tone="error" title={describe(decide.error).message} />
        ) : null}
        <Field label="Outcome" required>
          {(id) => (
            <Select
              id={id}
              value={state}
              onChange={(event) => setState(event.target.value)}
            >
              <option value="rejected">Declined</option>
              <option value="expired">Expired</option>
            </Select>
          )}
        </Field>
        <Field
          label="Reason"
          hint="Required on a rejection. It is the most useful thing a lost quotation leaves behind."
        >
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

function ReviseDialog({
  quotation,
  onClose,
}: {
  quotation: Quotation;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const [reason, setReason] = useState("");

  const revise = useMutation({
    mutationFn: () => api.quotations.revise(quotation.id, reason),
    onSuccess: (created) => {
      toast.show(
        "success",
        `${created.number} revision ${created.revision} opened as a draft.`,
      );
      void client.invalidateQueries({ queryKey: ["sales"] });
      onClose();
    },
  });

  return (
    <Dialog
      title={`Revise ${quotation.number}`}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            onClick={() => revise.mutate()}
            busy={revise.isPending}
            disabled={!reason.trim()}
          >
            Open revision
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {revise.isError ? (
          <Alert tone="error" title={describe(revise.error).message} />
        ) : null}
        <p className="muted">
          The current quotation is superseded and stays on the record with its
          figures and its costing snapshot. The revision opens as a draft
          carrying the same number.
        </p>
        <Field label="Why the revision is needed" required>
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
