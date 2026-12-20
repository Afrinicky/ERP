/**
 * One shipment: where it stands, what it carries, the documents issued for it, and the
 * proof of delivery. The next step is always the one large action in the footer.
 */

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import type { DocumentLink, PaymentChoice, Shipment } from "@/api/types";
import { RecordLink, Related } from "@/components/links";
import { GenerateDocumentDialog } from "@/components/payment";
import {
  Alert,
  Button,
  Details,
  Dialog,
  Field,
  Skeleton,
  StatusChip,
  Stepper,
  TextInput,
  useToast,
} from "@/components/primitives";
import { describe } from "@/lib/errors";
import { date as formatDate, dateTime, quantity } from "@/lib/format";
import { useSession } from "@/lib/session";

import { STATE_TONE } from "./Dispatch";
import { DeliveryDialog, DispatchDetailsDialog, ReturnDialog } from "./Steps";

type DocumentKindName = "pick_list" | "packing_list" | "waybill" | "delivery_note";

/* The papers that travel with the goods to the person who pays, so they carry payment details. */
const CARRIED: DocumentKindName[] = ["waybill", "delivery_note"];

const DOCUMENTS: { kind: DocumentKindName; label: string; after: Shipment["state"][] }[] = [
  {
    kind: "pick_list",
    label: "Pick list",
    after: ["prepared", "packed", "dispatched", "delivered", "partially_delivered", "failed"],
  },
  {
    kind: "packing_list",
    label: "Packing list",
    after: ["packed", "dispatched", "delivered", "partially_delivered", "failed"],
  },
  {
    kind: "waybill",
    label: "Waybill",
    after: ["dispatched", "delivered", "partially_delivered", "failed"],
  },
  {
    kind: "delivery_note",
    label: "Delivery note",
    after: ["dispatched", "delivered", "partially_delivered", "failed"],
  },
];

const JOURNEY: { label: string; reached: (shipment: Shipment) => boolean }[] = [
  { label: "Prepared", reached: () => true },
  { label: "Packed", reached: (shipment) => shipment.packed_on !== null },
  { label: "Dispatched", reached: (shipment) => shipment.dispatched_on !== null },
  { label: "Delivered", reached: (shipment) => shipment.delivered_on !== null },
];

export function ShipmentDialog({
  shipmentId,
  onClose,
}: {
  shipmentId: string;
  onClose: () => void;
}) {
  const { can } = useSession();
  const client = useQueryClient();
  const toast = useToast();
  const [packages, setPackages] = useState("1");
  const [step, setStep] = useState<"dispatch" | "deliver" | null>(null);
  const [returning, setReturning] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [generating, setGenerating] = useState<DocumentKindName | null>(null);
  const [reason, setReason] = useState("");

  const shipment = useQuery({
    queryKey: ["dispatch", "shipment", shipmentId],
    queryFn: () => api.dispatch.shipment(shipmentId),
  });

  const refresh = (next: Shipment) => {
    client.setQueryData(["dispatch", "shipment", shipmentId], next);
    void client.invalidateQueries({ queryKey: ["dispatch", "shipments"] });
    void client.invalidateQueries({ queryKey: ["dispatch", "shippable"] });
    void client.invalidateQueries({ queryKey: ["inventory"] });
    void client.invalidateQueries({ queryKey: ["sales"] });
  };

  const pack = useMutation({
    mutationFn: () => api.dispatch.pack(shipmentId, Number(packages)),
    onSuccess: (next) => {
      refresh(next);
      toast.show("success", `${next.number} packed: ${next.package_count} packages.`);
    },
  });
  const cancel = useMutation({
    mutationFn: () => api.dispatch.cancel(shipmentId, reason),
    onSuccess: (next) => {
      refresh(next);
      setCancelling(false);
      toast.show("success", `${next.number} withdrawn.`);
    },
  });
  const issue = useMutation({
    mutationFn: async ({ kind, choice }: { kind: DocumentKindName; choice?: PaymentChoice }) => {
      const issued = await api.dispatch.issueDocument(shipmentId, kind, choice);
      const url = await api.documents.file(issued.id);
      window.open(url, "_blank", "noreferrer");
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
      return issued;
    },
    onSuccess: () => {
      setGenerating(null);
      void shipment.refetch();
    },
    onError: (error) => toast.show("error", describe(error).message),
  });

  const data = shipment.data;
  const failure = pack.error ?? cancel.error;

  // One modal at a time: a step replaces the shipment record, and returns to it.
  if (data && generating) {
    return (
      <GenerateDocumentDialog
        title={`${generating === "waybill" ? "Waybill" : "Delivery note"} for ${data.number}`}
        busy={issue.isPending}
        onClose={() => setGenerating(null)}
        onGenerate={(choice) => issue.mutate({ kind: generating, choice })}
      />
    );
  }
  if (data && step === "dispatch") {
    return <DispatchDetailsDialog shipment={data} onClose={() => setStep(null)} onDone={refresh} />;
  }
  if (data && step === "deliver") {
    return <DeliveryDialog shipment={data} onClose={() => setStep(null)} onDone={refresh} />;
  }
  if (data && returning) {
    return (
      <ReturnDialog
        shipment={data}
        lineId={returning}
        onClose={() => setReturning(null)}
        onDone={refresh}
      />
    );
  }

  return (
    <>
      <Dialog
        size="lg"
        title={data ? `Shipment ${data.number}` : "Shipment"}
        onClose={onClose}
        footer={data ? <Footer /> : undefined}
      >
        {!data ? (
          <Skeleton rows={6} />
        ) : (
          <div className="stack gap-5">
            {failure ? <Alert tone="error" title={describe(failure).message} /> : null}
            <ol className="journey" aria-label="Progress">
              {JOURNEY.map((stage) => (
                <li
                  key={stage.label}
                  className={`journey__stage${stage.reached(data) ? " journey__stage--done" : ""}`}
                >
                  {stage.label}
                </li>
              ))}
            </ol>
            <div className="row gap-3 wrap">
              <StatusChip tone={STATE_TONE[data.state]}>{data.state_label}</StatusChip>
            </div>
            <Related
              items={[
                [
                  "Order",
                  <RecordLink kind="order" id={data.order_id}>
                    {data.order_number ?? "Order"}
                  </RecordLink>,
                ],
                [
                  "Customer",
                  <RecordLink kind="party" id={data.customer_id}>
                    {data.customer ?? "Customer"}
                  </RecordLink>,
                ],
                ["From", data.warehouse],
              ]}
            />

            <Details
              rows={(
                [
                  [
                    "Deliver to",
                    (data.destination ?? data.customer_address)?.split("\n").join(", ") ?? null,
                  ],
                  [
                    "Carriage",
                    data.dispatched_on
                      ? [data.mode_label, data.carrier, data.driver, data.vehicle]
                          .filter(Boolean)
                          .join(" · ")
                      : null,
                  ],
                  ["Packages", data.package_count ? String(data.package_count) : null],
                  ["Tracking reference", data.tracking_reference],
                  ["Dispatched", data.dispatched_on ? formatDate(data.dispatched_on) : null],
                ] as [string, string | null][]
              ).filter(([, value]) => value)}
            />

            <div className="table-frame">
              <table className="table table--compact">
                <thead>
                  <tr>
                    <th>Item</th>
                    <th style={{ width: "11%" }} className="numeric">
                      Shipped
                    </th>
                    <th style={{ width: "11%" }} className="numeric">
                      Delivered
                    </th>
                    <th style={{ width: "24%" }}>Exceptions</th>
                    {data.state === "delivered" || data.state === "partially_delivered" ? (
                      <th style={{ width: "13%" }} />
                    ) : null}
                  </tr>
                </thead>
                <tbody>
                  {data.lines.map((line) => (
                    <tr key={line.id}>
                      <td>
                        <span className="cell-strong">{line.description}</span>
                        <span className="cell-note">
                          {line.sku}
                          {line.serials.length ? ` · ${line.serials.join(", ")}` : ""}
                        </span>
                      </td>
                      <td className="numeric">{quantity(line.quantity)}</td>
                      <td className="numeric">
                        {data.delivered_on ? quantity(line.delivered) : "—"}
                      </td>
                      <td>
                        {data.exceptions
                          .filter((entry) => entry.line_position === line.position)
                          .map((entry) => `${entry.kind_label} ${quantity(entry.quantity)}`)
                          .join("; ") || "—"}
                      </td>
                      {data.state === "delivered" || data.state === "partially_delivered" ? (
                        <td className="table__actions">
                          {can("sales_return.manage") && Number(line.delivered) > 0 ? (
                            <Button
                              tone="plain"
                              size="compact"
                              onClick={() => setReturning(line.id)}
                            >
                              Accept return
                            </Button>
                          ) : null}
                        </td>
                      ) : null}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {data.exceptions.length ? (
              <div className="stack gap-2">
                {data.exceptions.map((entry) => (
                  <p className="caption" key={entry.id}>
                    {formatDate(entry.occurred_on)} · Line {entry.line_position} ·{" "}
                    {entry.kind_label} {quantity(entry.quantity)}: {entry.reason}
                    {entry.kind === "customer_return"
                      ? entry.replacement_owed
                        ? " · replacement owed"
                        : " · cancelled from the order"
                      : ""}
                  </p>
                ))}
              </div>
            ) : null}

            <section className="stack gap-3">
              <h3 className="section-label">Documents</h3>
              <div className="row gap-3 wrap">
                {DOCUMENTS.map((entry) => {
                  const issued = data[entry.kind] as DocumentLink | null;
                  const available = entry.after.includes(data.state) || issued !== null;
                  return (
                    <Button
                      key={entry.kind}
                      tone="secondary"
                      size="touch"
                      disabled={!available || !can("waybill.issue")}
                      busy={issue.isPending && issue.variables?.kind === entry.kind}
                      onClick={() =>
                        // A document already issued is reprinted as kept; only a new one asks.
                        CARRIED.includes(entry.kind) && !issued
                          ? setGenerating(entry.kind)
                          : issue.mutate({ kind: entry.kind })
                      }
                    >
                      {issued
                        ? `${entry.label} ${issued.number}`
                        : `Issue ${entry.label.toLowerCase()}`}
                    </Button>
                  );
                })}
              </div>
            </section>

            {data.proof ? (
              <section className="stack gap-2">
                <h3 className="section-label">Proof of delivery</h3>
                <Details
                  rows={[
                    [
                      "Received by",
                      `${data.proof.recipient_name}${data.proof.recipient_role ? `, ${data.proof.recipient_role}` : ""}`,
                    ],
                    ["Received", dateTime(data.proof.acknowledged_at)],
                    [
                      "Place",
                      data.proof.location ? data.proof.location.split("\n").join(", ") : null,
                    ],
                    [
                      "Evidence",
                      data.proof.has_evidence
                        ? `${data.proof.evidence_kind === "signature" ? "Signature" : "Scanned copy"} on the waybill`
                        : "Recorded without an image",
                    ],
                  ]}
                />
              </section>
            ) : null}

            {cancelling ? (
              <Field label="Reason for withdrawing the shipment" required>
                {(id) => (
                  <TextInput
                    id={id}
                    value={reason}
                    onChange={(event) => setReason(event.target.value)}
                    placeholder="Customer asked us to hold delivery"
                  />
                )}
              </Field>
            ) : null}
          </div>
        )}
      </Dialog>
    </>
  );

  function Footer() {
    if (!data) return null;
    const manage = can("dispatch.manage");
    const withdraw =
      manage && (data.state === "prepared" || data.state === "packed") ? (
        cancelling ? (
          <Button
            tone="destructive"
            onClick={() => cancel.mutate()}
            busy={cancel.isPending}
            disabled={!reason.trim()}
          >
            Withdraw
          </Button>
        ) : (
          <Button tone="plain" onClick={() => setCancelling(true)}>
            Withdraw shipment
          </Button>
        )
      ) : null;
    return (
      <>
        <Button tone="plain" onClick={onClose}>
          Close
        </Button>
        {withdraw}
        {manage && data.state === "prepared" ? (
          <div className="row gap-3">
            <Stepper
              label="Packages"
              min={1}
              value={packages}
              onChange={setPackages}
              unit="packages"
            />
            <Button
              tone="primary"
              size="transactional"
              onClick={() => pack.mutate()}
              busy={pack.isPending}
              disabled={Number(packages) < 1}
            >
              Mark as packed
            </Button>
          </div>
        ) : null}
        {manage && data.state === "packed" ? (
          <Button tone="primary" size="transactional" onClick={() => setStep("dispatch")}>
            Dispatch
          </Button>
        ) : null}
        {can("proof_of_delivery.capture") && data.state === "dispatched" ? (
          <Button tone="primary" size="transactional" onClick={() => setStep("deliver")}>
            Record delivery
          </Button>
        ) : null}
      </>
    );
  }
}
