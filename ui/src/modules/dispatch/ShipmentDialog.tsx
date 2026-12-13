/**
 * One shipment: where it stands, what it carries, the documents issued for it, and the
 * proof of delivery. The next step is always the one large action in the footer.
 */

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import type { DocumentLink, Shipment } from "@/api/types";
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
import { usePaper } from "@/components/paper";
import { describe } from "@/lib/errors";
import { date as formatDate, dateTime, quantity } from "@/lib/format";
import { useSession } from "@/lib/session";

import { ReviseDocumentDialog } from "@/components/revise";

import { STATE_TONE } from "./Dispatch";
import { CarriageDialog, DeliveryDialog, DispatchDetailsDialog, ReturnDialog } from "./Steps";

type DocumentKindName = "pick_list" | "packing_list" | "waybill" | "delivery_note";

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
  const paper = usePaper();
  const [packages, setPackages] = useState("1");
  const [step, setStep] = useState<"dispatch" | "deliver" | "carriage" | null>(null);
  const [revising, setRevising] = useState<DocumentLink | null>(null);
  const [returning, setReturning] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const [reason, setReason] = useState("");

  const shipment = useQuery({
    queryKey: ["dispatch", "shipment", shipmentId],
    queryFn: () => api.dispatch.shipment(shipmentId),
  });

  const refresh = (next: Shipment) => {
    client.setQueryData(["dispatch", "shipment", shipmentId], next);
    void client.invalidateQueries({ queryKey: ["dispatch", "shipments"] });
    void client.invalidateQueries({ queryKey: ["inventory"] });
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
    mutationFn: async (kind: DocumentKindName) => {
      const issued = await api.dispatch.issueDocument(shipmentId, kind);
      return { issued, url: await api.documents.file(issued.id) };
    },
    onSuccess: ({ issued, url }) => {
      paper({ url, name: issued.number });
      void shipment.refetch();
    },
    onError: (error) => toast.show("error", describe(error).message),
  });

  const data = shipment.data;
  const failure = pack.error ?? cancel.error;

  // One modal at a time: a step replaces the shipment record, and returns to it.
  if (data && step === "dispatch") {
    return <DispatchDetailsDialog shipment={data} onClose={() => setStep(null)} onDone={refresh} />;
  }
  if (data && step === "deliver") {
    return <DeliveryDialog shipment={data} onClose={() => setStep(null)} onDone={refresh} />;
  }
  if (data && step === "carriage") {
    return <CarriageDialog shipment={data} onClose={() => setStep(null)} onDone={refresh} />;
  }
  if (data && revising) {
    return (
      <ReviseDocumentDialog
        documentId={revising.id}
        number={revising.number}
        revision={revising.revision}
        label={DOCUMENTS.find((entry) => entry.kind === revising.kind)?.label ?? "document"}
        onClose={() => setRevising(null)}
        onRevised={() => void shipment.refetch()}
      />
    );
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
              <span className="caption">
                {data.order_number} · {data.customer} · from {data.warehouse}
              </span>
            </div>

            <Details
              rows={[
                ["Deliver to", data.destination ? data.destination.split("\n").join(", ") : null],
                [
                  // Shown before dispatch as well, since these are the details a pick
                  // list and a packing list carry and the operator may correct them.
                  "Carriage",
                  [data.carrier, data.driver, data.vehicle].some(Boolean) || data.dispatched_on
                    ? [data.mode_label, data.carrier, data.driver, data.vehicle]
                        .filter(Boolean)
                        .join(" · ")
                    : null,
                ],
                ["Packages", data.package_count ? String(data.package_count) : null],
                ["Tracking reference", data.tracking_reference],
                ["Dispatched", data.dispatched_on ? formatDate(data.dispatched_on) : null],
              ]}
            />
            {can("dispatch.manage") && data.state !== "cancelled" ? (
              <div className="row gap-2">
                <Button tone="plain" size="compact" onClick={() => setStep("carriage")}>
                  Correct the carriage details
                </Button>
              </div>
            ) : null}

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
                  const label = issued
                    ? `${entry.label} ${issued.number}${issued.revision > 1 ? ` rev. ${issued.revision}` : ""}`
                    : `Issue ${entry.label.toLowerCase()}`;
                  return (
                    <div className="row gap-1" key={entry.kind}>
                      <Button
                        tone="secondary"
                        size="touch"
                        disabled={!available || !can("waybill.issue")}
                        busy={issue.isPending && issue.variables === entry.kind}
                        onClick={() => issue.mutate(entry.kind)}
                      >
                        {label}
                      </Button>
                      {issued && can("document.issue") ? (
                        <Button tone="plain" size="compact" onClick={() => setRevising(issued)}>
                          Revise
                        </Button>
                      ) : null}
                    </div>
                  );
                })}
              </div>
              <p className="caption">
                Each is issued once. Correct the carriage details or the order, then revise the
                document: it carries the same number at the next revision, and the one it
                replaces stays on file.
              </p>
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
              Stage and pack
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
            Confirm delivery
          </Button>
        ) : null}
      </>
    );
  }
}
