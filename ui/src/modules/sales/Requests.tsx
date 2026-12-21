/**
 * Customer requests: what was asked for, and what each enquiry is waiting for.
 *
 * The state is shown as a standing rather than a bare status word, because "open"
 * and "sourcing" mean different things to the person deciding what to do next.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api } from "@/api/client";
import type { Product, QuotationRequest } from "@/api/types";
import { ItemInput, PartyFinder } from "@/components/finders";
import { RecordLink, RecordLinks, Related } from "@/components/links";
import { Icons } from "@/components/icons";
import {
  Alert,
  Button,
  Card,
  ConfirmDialog,
  Dialog,
  EmptyState,
  Field,
  Select,
  RowMenu,
  Skeleton,
  StatusChip,
  TextArea,
  TextInput,
  type Tone,
  useToast,
} from "@/components/primitives";
import { usePurge } from "@/components/purge";
import { describe, fieldError } from "@/lib/errors";
import { ResumeBar, useAutosave } from "@/lib/autosave";
import { useDetour, useResume } from "@/lib/detour";
import { date as formatDate, humanise, quantity } from "@/lib/format";
import { useInstruction } from "@/lib/view";

const STATE_TONE: Record<string, Tone> = {
  draft: "neutral",
  open: "info",
  sourcing: "warning",
  quoted: "ok",
  closed: "neutral",
  cancelled: "error",
};

interface LineForm {
  description: string;
  quantity: string;
  specification: string;
  /** Set where the line was taken from the catalogue rather than typed. */
  productId: string | null;
  sku: string | null;
  unitId: string | null;
}

const blankLine = (): LineForm => ({
  description: "",
  quantity: "1",
  specification: "",
  productId: null,
  sku: null,
  unitId: null,
});

export function Requests({
  canManage,
  focusId,
  onFocus,
  onSource,
  onQuote,
}: {
  canManage: boolean;
  /** A request just recorded, named above the list with what follows. */
  focusId?: string | null;
  onFocus: (requestId: string | null) => void;
  onSource: (requestId: string) => void;
  /** Quote on the request, carrying the customer's own lines into the builder. */
  onQuote?: (requestId: string) => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const [state, setState] = useState("");
  const [capturing, setCapturing] = useState<{ restored: CaptureState | null } | null>(null);
  const [detail, setDetail] = useState<QuotationRequest | null>(null);
  const [cancelling, setCancelling] = useState<QuotationRequest | null>(null);
  const [removing, setRemoving] = useState<QuotationRequest | null>(null);
  const purge = usePurge();

  /* ?open=<id> arrives from a quotation or an order that names this request: show it. */
  const [opening, forgetOpening] = useInstruction("open");
  useEffect(() => {
    if (!opening) return;
    forgetOpening();
    void api.sourcing.request(opening).then(setDetail, () => undefined);
  }, [opening, forgetOpening]);

  /* The "New" menu, and coming back from adding a customer or a product. */
  const [asked, forget] = useInstruction("new");
  useEffect(() => {
    if (asked !== "request") return;
    forget();
    if (canManage) setCapturing((current) => current ?? { restored: null });
  }, [asked, forget, canManage]);
  useResume<CaptureState>((saved, slot, created) => {
    let restored = saved;
    if (created && slot === "customer") restored = { ...saved, customer: created };
    if (created && slot.startsWith("product:")) {
      const index = Number(slot.split(":")[1]);
      void api.catalogue.read(created.id).then(
        (product) =>
          setCapturing({
            restored: {
              ...saved,
              lines: saved.lines.map((line, position) =>
                position === index
                  ? {
                      ...line,
                      productId: product.id,
                      sku: product.sku,
                      description: product.name,
                      unitId: product.sales_unit_fk ?? product.stock_unit_fk,
                    }
                  : line,
              ),
            },
          }),
        () => setCapturing({ restored: saved }),
      );
      return;
    }
    setCapturing({ restored });
  });

  const requests = useQuery({
    queryKey: ["sales", "requests", state],
    queryFn: () =>
      api.sourcing.requests({ state: state || undefined, limit: 50 }),
  });

  const settle = useMutation({
    mutationFn: ({ id, next, reason }: { id: string; next: string; reason?: string }) =>
      api.sourcing.setRequestState(id, next, reason),
    onSuccess: (updated) => {
      toast.show("success", `${updated.number} is now ${humanise(updated.state)}.`);
      setCancelling(null);
      void client.invalidateQueries({ queryKey: ["sales"] });
    },
    onError: (error) => toast.show("error", describe(error).message),
  });

  const remove = useMutation({
    mutationFn: (request: QuotationRequest) => api.sourcing.deleteRequest(request.id),
    onSuccess: (_, request) => {
      toast.show("success", `${request.number} deleted.`);
      setRemoving(null);
      if (request.id === focusId) onFocus(null);
      void client.invalidateQueries({ queryKey: ["sales"] });
    },
    onError: (error) => {
      setRemoving(null);
      toast.show("error", describe(error).message);
    },
  });

  const focused = focusId
    ? (requests.data?.items.find((item) => item.id === focusId) ?? null)
    : null;
  const open = (item: QuotationRequest) => !["closed", "cancelled"].includes(item.state);

  return (
    <div className="stack gap-5">
      {focused ? (
        <Alert
          tone="success"
          title={`${focused.number} · ${focused.customer_name ?? ""}`}
          actions={
            <>
              <Button tone="secondary" size="compact" onClick={() => onSource(focused.id)}>
                Get supplier prices
              </Button>
              {onQuote ? (
                <Button tone="primary" size="compact" onClick={() => onQuote(focused.id)}>
                  Quote
                </Button>
              ) : null}
            </>
          }
        />
      ) : null}
      <Card
        title={`${requests.data?.total ?? 0} request${requests.data?.total === 1 ? "" : "s"}`}
        actions={
          <div className="row gap-2">
            {canManage ? (
              <Button
                tone="primary"
                size="compact"
                onClick={() => setCapturing({ restored: null })}
              >
                New request
              </Button>
            ) : null}
            <Select
              aria-label="Filter by state"
              value={state}
              onChange={(event) => setState(event.target.value)}
            >
              <option value="">Every state</option>
              <option value="open">Open</option>
              <option value="sourcing">Sourcing</option>
              <option value="quoted">Quoted</option>
              <option value="closed">Closed</option>
              <option value="cancelled">Cancelled</option>
            </Select>
          </div>
        }
        flush
      >
        {requests.isPending ? (
          <div style={{ padding: "var(--space-4)" }}>
            <Skeleton rows={5} />
          </div>
        ) : (requests.data?.items ?? []).length === 0 ? (
          <EmptyState
            title="No requests yet"
            action={
              canManage && !state ? (
                <Button tone="primary" onClick={() => setCapturing({ restored: null })}>
                  New request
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
                  <th style={{ width: "12%" }}>Received</th>
                  <th style={{ width: "12%" }}>Required by</th>
                  <th className="numeric" style={{ width: "7%" }}>
                    Items
                  </th>
                  <th style={{ width: "11%" }}>Standing</th>
                  <th style={{ width: "22%" }} />
                </tr>
              </thead>
              <tbody>
                {(requests.data?.items ?? []).map((item) => (
                  <tr
                    key={item.id}
                    className={item.id === focusId ? "table__row--on" : undefined}
                  >
                    <td>
                      {item.number}
                      {item.customer_reference ? (
                        <span className="cell-note">Their ref {item.customer_reference}</span>
                      ) : null}
                    </td>
                    <td className="table__cell--wrap">
                      <RecordLink kind="party" id={item.customer_fk}>
                        {item.customer_name ?? "—"}
                      </RecordLink>
                    </td>
                    <td>{formatDate(item.received_on)}</td>
                    <td>{item.required_by ? formatDate(item.required_by) : "—"}</td>
                    <td className="numeric">{item.lines.length}</td>
                    <td>
                      <StatusChip tone={STATE_TONE[item.state] ?? "neutral"}>
                        {humanise(item.state === "draft" ? "open" : item.state)}
                      </StatusChip>
                    </td>
                    <td className="table__actions">
                      <Button tone="plain" size="compact" onClick={() => setDetail(item)}>
                        Open
                      </Button>
                      {open(item) ? (
                        <Button tone="plain" size="compact" onClick={() => onSource(item.id)}>
                          Supplier prices
                        </Button>
                      ) : null}
                      {onQuote && open(item) ? (
                        <Button tone="secondary" size="compact" onClick={() => onQuote(item.id)}>
                          Quote
                        </Button>
                      ) : null}
                      <RowMenu
                        label={`More for ${item.number}`}
                        items={[
                          canManage &&
                            item.state === "quoted" && {
                              label: "Close",
                              onSelect: () => settle.mutate({ id: item.id, next: "closed" }),
                            },
                          canManage &&
                            open(item) && {
                              label: "Cancel request",
                              onSelect: () => setCancelling(item),
                            },
                          canManage && {
                            label: "Delete",
                            tone: "danger" as const,
                            onSelect: () => setRemoving(item),
                          },
                          purge.item("customer-request", item.id, () => setDetail(null)),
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

      {purge.dialog}
      {detail ? (
        <Dialog
          size="lg"
          title={`${detail.number} · ${detail.customer_name ?? "Customer"}`}
          onClose={() => setDetail(null)}
          footer={
            open(detail) ? (
              <>
                <Button
                  tone="secondary"
                  onClick={() => {
                    setDetail(null);
                    onSource(detail.id);
                  }}
                >
                  Supplier prices
                </Button>
                {onQuote ? (
                  <Button
                    tone="primary"
                    onClick={() => {
                      setDetail(null);
                      onQuote(detail.id);
                    }}
                  >
                    Quote
                  </Button>
                ) : null}
              </>
            ) : undefined
          }
        >
          <div className="stack gap-4">
            <RequestRelated request={detail} />
            <div className="table-frame">
              <table className="table table--compact">
                <thead>
                  <tr>
                    <th className="numeric" style={{ width: "8%" }}>
                      #
                    </th>
                    <th>Item</th>
                    <th className="numeric" style={{ width: "18%" }}>
                      Quantity
                    </th>
                    <th style={{ width: "20%" }}>Required by</th>
                  </tr>
                </thead>
                <tbody>
                  {detail.lines.map((line) => (
                    <tr key={line.id}>
                      <td className="numeric">{line.position}</td>
                      <td className="table__cell--wrap">
                        {line.description}
                        {line.specification ? (
                          <span className="cell-note">{line.specification}</span>
                        ) : null}
                      </td>
                      <td className="numeric">{quantity(line.quantity)}</td>
                      <td>{line.required_by ? formatDate(line.required_by) : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </Dialog>
      ) : null}

      {capturing ? (
        <CaptureRequest
          restored={capturing.restored}
          onClose={() => setCapturing(null)}
          onSaved={(created) => {
            setCapturing(null);
            onFocus(created.id);
            void client.invalidateQueries({ queryKey: ["sales"] });
          }}
        />
      ) : null}
      {cancelling ? (
        <ConfirmDialog
          title="Cancel request"
          record={`${cancelling.number} · ${cancelling.customer_name ?? ""}`}
          consequence="The request stays on record as cancelled."
          confirmLabel="Cancel request"
          requireReason
          busy={settle.isPending}
          onConfirm={(reason) =>
            settle.mutate({ id: cancelling.id, next: "cancelled", reason })
          }
          onClose={() => setCancelling(null)}
        />
      ) : null}
      {removing ? (
        <ConfirmDialog
          title="Delete request"
          record={`${removing.number} · ${removing.customer_name ?? ""}`}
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

interface CaptureState {
  customer: { id: string; name: string } | null;
  reference: string;
  requiredBy: string;
  notes: string;
  lines: LineForm[];
}

const blankCapture = (): CaptureState => ({
  customer: null,
  reference: "",
  requiredBy: "",
  notes: "",
  lines: [blankLine()],
});

/** The address that opens the form again, for coming back from adding a record. */
const CAPTURE_ORIGIN = "/sales?tab=requests";

function CaptureRequest({
  restored,
  onClose,
  onSaved,
}: {
  restored: CaptureState | null;
  onClose: () => void;
  onSaved: (created: QuotationRequest) => void;
}) {
  const toast = useToast();
  const detour = useDetour();
  const [form, setForm] = useState<CaptureState>(restored ?? blankCapture());
  const baseline = useRef(JSON.stringify(blankCapture()));
  const unchanged = useCallback(
    (state: CaptureState) => JSON.stringify(state) === baseline.current,
    [],
  );
  const autosave = useAutosave<CaptureState>({
    name: "request:new",
    value: form,
    blank: unchanged,
    restore: setForm,
    skip: restored !== null,
  });
  const patch = (changes: Partial<CaptureState>) =>
    setForm((state) => ({ ...state, ...changes }));
  const amend = (index: number, changes: Partial<LineForm>) =>
    setForm((state) => ({
      ...state,
      lines: state.lines.map((row, position) =>
        position === index ? { ...row, ...changes } : row,
      ),
    }));

  const create = useMutation({
    mutationFn: () =>
      api.sourcing.createRequest({
        customer_id: form.customer?.id,
        customer_reference: form.reference || null,
        required_by: form.requiredBy || null,
        notes: form.notes || null,
        lines: form.lines
          .filter((line) => line.description.trim())
          .map((line) => ({
            description: line.description.trim(),
            quantity: line.quantity,
            specification: line.specification || null,
            product_id: line.productId,
            unit_id: line.unitId,
          })),
      }),
    onSuccess: (created) => {
      toast.show("success", `Request ${created.number} recorded.`);
      autosave.clear();
      onSaved(created);
    },
  });

  const away = (kind: "customer" | "product", slot: string, typed: string) =>
    detour<CaptureState>({
      kind,
      slot,
      from: "New request",
      name: typed,
      state: form,
      origin: CAPTURE_ORIGIN,
      preset: kind === "product" ? { item_class: "stocked" } : undefined,
    });

  const ready =
    Boolean(form.customer) && form.lines.some((line) => line.description.trim());

  return (
    <Dialog
      size="lg"
      title="New request"
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            onClick={() => create.mutate()}
            busy={create.isPending}
            disabled={!ready}
          >
            Save request
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        <ResumeBar autosave={autosave} />
        {create.isError ? (
          <Alert tone="error" title={describe(create.error).message} />
        ) : null}
        <div className="form-grid">
          <div className="form-grid__full">
            <PartyFinder
              label="Customer"
              kind="customer"
              selected={form.customer}
              onSelect={(party) =>
                patch({ customer: party ? { id: party.id, name: party.name } : null })
              }
              onCreate={(typed) => away("customer", "customer", typed)}
              autoFocus={!form.customer}
              error={fieldError(create.error, "customer_id")}
            />
          </div>
          <Field label="Their reference" optional>
            {(id) => (
              <TextInput
                id={id}
                value={form.reference}
                onChange={(event) => patch({ reference: event.target.value })}
              />
            )}
          </Field>
          <Field label="Required by" optional>
            {(id) => (
              <TextInput
                id={id}
                type="date"
                value={form.requiredBy}
                onChange={(event) => patch({ requiredBy: event.target.value })}
              />
            )}
          </Field>
        </div>

        <div className="quote__lines">
          <table className="quote-table">
            <thead>
              <tr>
                <th className="quote-table__index" aria-label="Line" />
                <th>Item</th>
                <th className="numeric quote-table__qty">Qty</th>
                <th style={{ width: "32%" }}>Specification</th>
                <th className="quote-table__menu" aria-label="Line actions" />
              </tr>
            </thead>
            <tbody>
              {form.lines.map((line, index) => (
                <tr key={index}>
                  <td className="quote-table__index">{index + 1}</td>
                  <td>
                    <ItemInput
                      description={line.description}
                      sku={line.sku}
                      productId={line.productId}
                      placeholder="Type the item, or search the catalogue"
                      onType={(description) =>
                        amend(index, { description, productId: null, sku: null })
                      }
                      onTake={(product: Product) =>
                        amend(index, {
                          productId: product.id,
                          sku: product.sku,
                          description: product.name,
                          unitId: product.sales_unit_fk ?? product.stock_unit_fk,
                        })
                      }
                      onAddProduct={(typed) => away("product", `product:${index}`, typed)}
                    />
                  </td>
                  <td>
                    <TextInput
                      aria-label={`Quantity, line ${index + 1}`}
                      className="quote-input"
                      numeric
                      value={line.quantity}
                      onChange={(event) => amend(index, { quantity: event.target.value })}
                    />
                  </td>
                  <td>
                    <TextInput
                      aria-label={`Specification, line ${index + 1}`}
                      className="quote-input"
                      value={line.specification}
                      onChange={(event) => amend(index, { specification: event.target.value })}
                      onKeyDown={(event) => {
                        if (event.key === "Enter" && index === form.lines.length - 1) {
                          event.preventDefault();
                          patch({ lines: [...form.lines, blankLine()] });
                        }
                      }}
                    />
                  </td>
                  <td className="quote-table__menu">
                    {form.lines.length > 1 ? (
                      <button
                        type="button"
                        className="icon-button"
                        aria-label={`Remove line ${index + 1}`}
                        onClick={() =>
                          patch({ lines: form.lines.filter((_, position) => position !== index) })
                        }
                      >
                        <Icons.minus />
                      </button>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="quote__add">
            <Button
              tone="secondary"
              size="compact"
              onClick={() => patch({ lines: [...form.lines, blankLine()] })}
            >
              Add line
            </Button>
          </div>
        </div>

        <Field label="Notes" optional full>
          {(id) => (
            <TextArea
              id={id}
              rows={2}
              value={form.notes}
              onChange={(event) => patch({ notes: event.target.value })}
            />
          )}
        </Field>
      </div>
    </Dialog>
  );
}

/** The customer who asked, and the quotations written in answer, each opening its record. */
function RequestRelated({ request }: { request: QuotationRequest }) {
  const quotations = useQuery({
    queryKey: ["sales", "quotations", "for-customer", request.customer_fk],
    queryFn: () => api.quotations.list({ customer_id: request.customer_fk, limit: 50 }),
  });
  const answers = (quotations.data?.items ?? []).filter((item) => item.request_fk === request.id);
  return (
    <Related
      items={[
        [
          "Customer",
          <RecordLink kind="party" id={request.customer_fk}>
            {request.customer_name ?? "Customer"}
          </RecordLink>,
        ],
        [
          "Quotations",
          <RecordLinks
            kind="quotation"
            items={answers.map((item) => ({ id: item.id, label: item.number }))}
            empty="None yet"
          />,
        ],
      ]}
    />
  );
}
