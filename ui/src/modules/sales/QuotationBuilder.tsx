/**
 * The quotation builder: the form a quotation is written on.
 *
 * Every figure on this screen comes from the service. The form sends the draft to
 * /quotations/preview as it is filled in and shows what comes back, so the price the
 * operator reads while typing is the price the customer will be sent — the margin
 * policy, the apportioned charges and the tax rules all applied by the engine, not
 * approximated here. The preview keeps nothing, so a quotation exists only once it is
 * saved; that matters because a quotation cannot afterwards be deleted.
 *
 * A line is priced from its cost. Where the operator states the price to charge
 * instead of the margin to earn, that price is sent to the service, which solves for
 * the margin reaching it against the landed cost. The price shown back is the
 * engine's, so a rate that cannot land exactly on the stated price remains visible.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type {
  Party,
  Product,
  Quotation,
  QuotationPreview,
  StockPosition,
  StockWarehouse,
  Unit,
} from '@/api/types';
import { ProductFinder, PartyFinder } from '@/components/finders';
import {
  Alert,
  Button,
  Card,
  EmptyState,
  Field,
  SectionHeader,
  Select,
  Skeleton,
  TextArea,
  TextInput,
  TotalDisplay,
  useToast,
} from '@/components/primitives';
import { ContextBar, PageHeading, WorkSurface } from '@/components/shell';
import { difference, isNegative, isZero } from '@/lib/decimal';
import { describe, fieldError } from '@/lib/errors';
import { editable, money, percent, quantity as showQuantity } from '@/lib/format';
import { useCurrency, useSession } from '@/lib/session';

/** A line as the form holds it: text, because every amount crosses as a string. */
interface LineForm {
  key: string;
  productId: string | null;
  sku: string | null;
  description: string;
  specification: string;
  unitId: string | null;
  quantity: string;
  unitCost: string;
  /** Where the prefilled cost came from, so a stale figure is recognisable. */
  costSource: string | null;
  /** Empty means the margin policy decides. */
  marginRate: string;
  /** What to charge per unit; the service solves for the margin that reaches it. */
  askingPrice: string;
  marginMethod: 'markup_on_cost' | 'target_gross_margin';
  discountValue: string;
  discountMethod: 'percentage' | 'amount';
  lineWeight: string;
  /**
   * Where the line is to be supplied from.
   *
   * It decides what happens when the quotation becomes an order: a stock part is
   * reserved against a warehouse, a supplier part goes to procurement. The customer's
   * document does not show it.
   */
  supply: 'stock' | 'supplier' | 'both';
  /** How much of the line comes off the shelf, when the line is split. */
  stockQuantity: string;
  warehouseId: string | null;
  /** What that warehouse holds free, for the operator to see before committing. */
  held: string | null;
  supplier: Party | null;
  /** The recorded supplier offer this line is priced from, where there is one. */
  offerLineId: string | null;
  leadTimeDays: string;
  /** The customer request line this line answers, where the quotation is on a request. */
  requestLineId: string | null;
}

interface ChargeForm {
  key: string;
  category: string;
  amount: string;
  method: string;
  reference: string;
}

const CHARGE_CATEGORIES = [
  'Freight',
  'Clearing',
  'Duty',
  'Insurance',
  'Handling',
  'Installation',
  'Other',
];

const ALLOCATION_METHODS: [string, string, string][] = [
  ['by_value', 'By value', 'Apportioned in proportion to each line’s cost.'],
  ['by_weight', 'By weight', 'Apportioned by the weight recorded on each line.'],
  ['by_quantity', 'By quantity', 'Apportioned by the number of units on each line.'],
  ['equal_share', 'Equal share', 'Divided equally between the lines.'],
  ['nominated_line', 'One line', 'Charged wholly to the line you nominate.'],
];

let sequence = 0;
const nextKey = () => `line-${(sequence += 1)}`;

function blankLine(): LineForm {
  return {
    key: nextKey(),
    productId: null,
    sku: null,
    description: '',
    specification: '',
    unitId: null,
    quantity: '1',
    unitCost: '',
    costSource: null,
    marginRate: '',
    askingPrice: '',
    marginMethod: 'markup_on_cost',
    discountValue: '0',
    discountMethod: 'percentage',
    lineWeight: '0',
    supply: 'supplier',
    stockQuantity: '0',
    warehouseId: null,
    held: null,
    supplier: null,
    offerLineId: null,
    leadTimeDays: '',
    requestLineId: null,
  };
}

/** A line the service can price: it needs words, a quantity and a cost. */
function priceable(line: LineForm): boolean {
  return (
    line.description.trim().length > 0 &&
    !isZero(line.quantity) &&
    line.unitCost.trim() !== '' &&
    /^\d*(\.\d*)?$/.test(line.unitCost.trim())
  );
}

export function QuotationBuilder({
  requestId,
  quotationId,
  onCancel,
  onSaved,
}: {
  /** Quote on a customer's request, carrying its lines across. */
  requestId?: string | null;
  /** Edit a quotation that has not been issued: its own draft, or a revision's. */
  quotationId?: string | null;
  onCancel: () => void;
  onSaved: (quotation: Quotation) => void;
}) {
  const currency = useCurrency();
  const client = useQueryClient();
  const toast = useToast();
  const { can } = useSession();

  const [customer, setCustomer] = useState<Party | null>(null);
  const [reference, setReference] = useState('');
  const [validUntil, setValidUntil] = useState('');
  const [documentDiscount, setDocumentDiscount] = useState('0');
  const [terms, setTerms] = useState('');
  const [notes, setNotes] = useState('');
  const [lines, setLines] = useState<LineForm[]>([blankLine()]);
  const [charges, setCharges] = useState<ChargeForm[]>([]);

  const units = useQuery({
    queryKey: ['units'],
    queryFn: () => api.catalogue.units(),
    staleTime: 300_000,
  });

  const warehouses = useQuery({
    queryKey: ['inventory', 'warehouses'],
    queryFn: () => api.inventory.warehouses(),
    staleTime: 300_000,
  });

  /* The request being quoted on, so its lines start the form off. */
  const request = useQuery({
    queryKey: ['sourcing', 'request', requestId],
    queryFn: () => api.sourcing.request(requestId!),
    enabled: Boolean(requestId),
  });

  const requestCustomer = useQuery({
    queryKey: ['parties', 'one', request.data?.customer_fk],
    queryFn: () => api.parties.read(request.data!.customer_fk),
    enabled: Boolean(request.data?.customer_fk),
  });

  useEffect(() => {
    if (!request.data) return;
    setReference(request.data.customer_reference ?? '');
    setLines(
      request.data.lines.length > 0
        ? request.data.lines.map((line) => ({
            ...blankLine(),
            productId: line.product_fk,
            description: line.description,
            specification: line.specification ?? '',
            unitId: line.unit_fk,
            quantity: line.quantity,
            requestLineId: line.id,
          }))
        : [blankLine()],
    );
  }, [request.data]);

  useEffect(() => {
    if (requestCustomer.data) setCustomer(requestCustomer.data);
  }, [requestCustomer.data]);

  /* The offers already recorded against the request, ranked by the service. */
  const comparison = useQuery({
    queryKey: ['sourcing', 'comparison', requestId],
    queryFn: () => api.sourcing.comparison(requestId!),
    enabled: Boolean(requestId),
  });

  /*
   * Price each line from the best offer on it.
   *
   * The ranking is the service's: it converts every offer to base currency and
   * apportions each supplier's own freight, so the cheapest headline is not always the
   * one taken. Only the lines a supplier answered are touched, and the operator can
   * change any of it afterwards.
   */
  const prefilled = useRef(false);
  useEffect(() => {
    if (prefilled.current) return;
    if (!request.data || !comparison.data) return;
    const best = new Map(
      comparison.data
        .map((line) => {
          const offer = line.offers.find(
            (item) => item.supplier_quotation_line_id === line.best_offer_id,
          );
          return offer ? ([line.request_line_id, offer] as const) : null;
        })
        .filter((entry): entry is readonly [string, (typeof comparison.data)[number]['offers'][number]] =>
          entry !== null,
        ),
    );
    if (best.size === 0) return;
    prefilled.current = true;

    void (async () => {
      const parties = new Map<string, Party | null>();
      for (const offer of best.values()) {
        if (parties.has(offer.supplier_id)) continue;
        parties.set(offer.supplier_id, await api.parties.read(offer.supplier_id).catch(() => null));
      }
      setLines((rows) =>
        rows.map((row) => {
          const offer = row.requestLineId ? best.get(row.requestLineId) : undefined;
          if (!offer) return row;
          return {
            ...row,
            supply: 'supplier',
            unitCost: offer.comparable_unit_cost,
            costSource: `${offer.supplier_name}, offer ${offer.reference}`,
            supplier: parties.get(offer.supplier_id) ?? null,
            offerLineId: offer.supplier_quotation_line_id,
            leadTimeDays: offer.lead_time_days === null ? '' : String(offer.lead_time_days),
          };
        }),
      );
    })();
  }, [request.data, comparison.data]);

  /* ------------------------------------------------------------ editing one */

  const existing = useQuery({
    queryKey: ['quotations', 'draft', quotationId],
    queryFn: () => api.quotations.draft(quotationId!),
    enabled: Boolean(quotationId),
    staleTime: 0,
  });

  const existingCustomer = useQuery({
    queryKey: ['parties', 'one', existing.data?.customer_id],
    queryFn: () => api.parties.read(existing.data!.customer_id),
    enabled: Boolean(existing.data?.customer_id),
  });

  const loaded = useRef(false);
  useEffect(() => {
    const quotation = existing.data;
    if (!quotation || loaded.current) return;
    loaded.current = true;
    setReference(quotation.customer_reference ?? '');
    setValidUntil(quotation.valid_until ?? '');
    setDocumentDiscount(editable(quotation.document_discount_value));
    setTerms(quotation.terms ?? '');
    setNotes(quotation.notes ?? '');
    setCharges(
      quotation.expenses.map((expense) => ({
        key: nextKey(),
        category: expense.category,
        amount: editable(expense.amount),
        method: expense.method,
        reference: expense.reference,
      })),
    );

    void (async () => {
      const parties = new Map<string, Party | null>();
      for (const line of quotation.lines) {
        for (const source of line.sources) {
          if (!source.supplier_id || parties.has(source.supplier_id)) continue;
          parties.set(
            source.supplier_id,
            await api.parties.read(source.supplier_id).catch(() => null),
          );
        }
      }
      setLines(
        quotation.lines.map((line) => {
          const held = line.sources.find((source) => source.kind === 'stock');
          const ordered = line.sources.find((source) => source.kind === 'supplier');
          return {
            ...blankLine(),
            productId: line.product_id,
            description: line.description,
            specification: line.specification ?? '',
            unitId: line.unit_id,
            quantity: editable(line.quantity),
            unitCost: editable(line.unit_cost),
            lineWeight: editable(line.line_weight),
            marginMethod: line.margin_method,
            /* A policy margin is left blank, so the policy keeps deciding it. */
            marginRate: line.margin_source === 'line' ? editable(line.margin_rate) : '',
            discountMethod: line.discount_method === 'amount' ? 'amount' : 'percentage',
            discountValue: editable(line.discount_value),
            supply: held && ordered ? 'both' : held ? 'stock' : 'supplier',
            stockQuantity: held ? editable(held.quantity) : '0',
            warehouseId: held?.warehouse_id ?? null,
            supplier: ordered?.supplier_id ? (parties.get(ordered.supplier_id) ?? null) : null,
            offerLineId: ordered?.supplier_quotation_line_id ?? null,
            leadTimeDays:
              ordered?.lead_time_days === null || ordered?.lead_time_days === undefined
                ? ''
                : String(ordered.lead_time_days),
          };
        }),
      );
    })();
  }, [existing.data]);

  useEffect(() => {
    if (existingCustomer.data) setCustomer(existingCustomer.data);
  }, [existingCustomer.data]);

  const amend = (key: string, patch: Partial<LineForm>) =>
    setLines((rows) =>
      rows.map((row) => {
        if (row.key !== key) return row;
        const next = { ...row, ...patch };
        /*
         * Never hold back more off the shelf than the line now asks for. Lowering a
         * split line's quantity below the part coming from stock would send sources
         * that do not add up, and the service would rightly refuse the quotation.
         */
        if (isNegative(difference(next.quantity, next.stockQuantity))) {
          next.stockQuantity = next.quantity;
        }
        return next;
      }),
    );

  /**
   * Put a catalogue item on a line, with where it will come from and what it costs.
   *
   * Stock is preferred where enough of the item is free, because selling what is
   * already held costs nothing to procure and delivers at once; otherwise the line is
   * to be ordered, from the preferred supplier where one is recorded. Either way the
   * operator can change it, and the customer's document does not show which it is.
   */
  const take = async (key: string, product: Product) => {
    const wanted = lines.find((row) => row.key === key)?.quantity ?? '1';
    amend(key, {
      productId: product.id,
      sku: product.sku,
      description: product.name,
      unitId: product.sales_unit_fk ?? product.stock_unit_fk,
      lineWeight: product.weight_kg ?? '0',
      offerLineId: null,
    });

    let position: StockPosition | undefined;
    try {
      const positions = await api.inventory.positions({ q: product.sku });
      position = positions
        .filter((item) => item.product_id === product.id)
        .sort((first, second) => Number(second.available) - Number(first.available))[0];
    } catch {
      // Without the stock permission nothing is known of what is held, which is correct.
    }

    const enough = position !== undefined && Number(position.available) >= Number(wanted || '0');
    if (enough && position) {
      amend(key, {
        supply: 'stock',
        warehouseId: position.warehouse_id,
        held: position.available,
        stockQuantity: wanted,
        ...(position.unit_cost
          ? { unitCost: position.unit_cost, costSource: `Stock at ${position.warehouse}` }
          : {}),
      });
      return;
    }

    amend(key, {
      supply: 'supplier',
      warehouseId: position?.warehouse_id ?? null,
      held: position?.available ?? null,
      stockQuantity: position?.available ?? '0',
    });
    try {
      const suppliers = await api.catalogue.suppliersOf(product.id);
      const preferred =
        suppliers.find((item) => item.is_preferred && item.last_price) ??
        suppliers.find((item) => item.last_price) ??
        suppliers[0];
      if (preferred) {
        const party = await api.parties.read(preferred.supplier_fk).catch(() => null);
        amend(key, {
          supplier: party,
          leadTimeDays: preferred.lead_time_days === null ? '' : String(preferred.lead_time_days),
          ...(preferred.last_price
            ? {
                unitCost: preferred.last_price,
                costSource: `${preferred.supplier_name ?? 'Supplier'}, ${
                  preferred.price_recorded_on ?? 'date not recorded'
                }`,
              }
            : {}),
        });
        return;
      }
    } catch {
      // No supplier link is an ordinary state, not a failure.
    }
    if (position?.unit_cost) {
      amend(key, { unitCost: position.unit_cost, costSource: `Stock at ${position.warehouse}` });
    }
  };

  /**
   * The line's supply, as the service records it.
   *
   * A split line sends two sources whose quantities add up to the line's, which the
   * service requires: a line whose sources do not add up is an offer that cannot be
   * fulfilled as written. Where the supply is not yet fully stated — an ordered part
   * with no supplier named, or a stock part with no warehouse — nothing is sent and
   * the service applies its own default, so the line still prices while it is typed.
   */
  const sourcesOf = (line: LineForm): Record<string, unknown>[] => {
    if (line.supply !== 'supplier' && !line.warehouseId) return [];
    if (line.supply !== 'stock' && !line.supplier) return [];
    const fromStock =
      line.supply === 'stock'
        ? line.quantity
        : line.supply === 'both'
          ? line.stockQuantity
          : '0';
    const stockPart =
      line.warehouseId && !isZero(fromStock)
        ? [
            {
              kind: 'stock',
              quantity: fromStock,
              unit_cost: line.unitCost,
              warehouse_id: line.warehouseId,
            },
          ]
        : [];
    const remainder = difference(line.quantity, fromStock);
    const supplierPart =
      line.supply !== 'stock' && !isZero(remainder) && !isNegative(remainder)
        ? [
            {
              kind: 'supplier',
              quantity: remainder,
              unit_cost: line.unitCost,
              supplier_id: line.supplier?.id ?? null,
              supplier_quotation_line_id: line.offerLineId,
              lead_time_days: line.leadTimeDays ? Number(line.leadTimeDays) : null,
            },
          ]
        : [];
    return [...stockPart, ...supplierPart];
  };

  /* ---------------------------------------------------------------- the draft */

  const ready = Boolean(customer) && lines.some(priceable);

  const draft = useMemo(
    () => ({
      customer_id: customer?.id ?? '',
      request_id: requestId ?? existing.data?.request_id ?? null,
      customer_reference: reference || null,
      valid_until: validUntil || null,
      currency_code: currency.code,
      document_discount_method: 'percentage',
      document_discount_value: documentDiscount || '0',
      terms: terms || null,
      notes: notes || null,
      lines: lines.filter(priceable).map((line) => ({
        description: line.description.trim(),
        quantity: line.quantity,
        product_id: line.productId,
        specification: line.specification || null,
        unit_id: line.unitId,
        unit_cost: line.unitCost,
        line_weight: line.lineWeight || '0',
        ...(sourcesOf(line).length > 0 ? { sources: sourcesOf(line) } : {}),
        ...(line.askingPrice.trim()
          ? { margin_method: line.marginMethod, target_unit_price: line.askingPrice }
          : line.marginRate.trim()
            ? { margin_method: line.marginMethod, margin_rate: line.marginRate }
            : {}),
        discount_method: line.discountMethod,
        discount_value: line.discountValue || '0',
      })),
      expenses: charges
        .filter((charge) => charge.category && !isZero(charge.amount))
        .map((charge, index) => ({
          category: charge.category,
          amount: charge.amount,
          reference: charge.reference || `CHG-${index + 1}`,
          method: charge.method,
        })),
    }),
    [
      customer,
      requestId,
      existing.data?.request_id,
      reference,
      validUntil,
      currency.code,
      documentDiscount,
      terms,
      notes,
      lines,
      charges,
    ],
  );

  /*
   * Price the draft a moment after the typing stops. Each keystroke is not a request:
   * the engine runs the whole build-up, and a round trip per character would both
   * cost more than it tells and make the figure flicker while it is being read.
   */
  const [settled, setSettled] = useState(draft);
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(draft), 350);
    return () => window.clearTimeout(timer);
  }, [draft]);

  /*
   * Ask only once the settled draft is itself worth pricing. Gating on the live form
   * instead sent the previous, still-empty draft the moment the first cost was typed,
   * and the service rightly refused a quotation with no lines.
   */
  const previewable = Boolean(settled.customer_id) && settled.lines.length > 0;

  const preview = useQuery<QuotationPreview>({
    queryKey: ['quotations', 'preview', settled],
    queryFn: () => api.quotations.preview(settled),
    enabled: previewable,
    retry: false,
    staleTime: 60_000,
  });

  const save = useMutation({
    mutationFn: () =>
      quotationId
        ? api.quotations.amend(quotationId, draft)
        : requestId
          ? api.quotations.fromRequest(requestId, draft)
          : api.quotations.create(draft),
    onSuccess: (quotation) => {
      void client.invalidateQueries({ queryKey: ['sales'] });
      void client.invalidateQueries({ queryKey: ['sourcing'] });
      void client.invalidateQueries({ queryKey: ['quotations'] });
      toast.show(
        'success',
        quotationId
          ? `${quotation.number} revision ${quotation.revision} amended.`
          : `${quotation.number} saved as a draft.`,
      );
      onSaved(quotation);
    },
    onError: (error) => toast.show('error', describe(error).message),
  });

  const heading = quotationId
    ? `Edit ${existing.data ? `${existing.data.number} revision ${existing.data.revision}` : 'a quotation'}`
    : requestId
      ? 'Quote a request'
      : 'New quotation';
  const priced = preview.data?.quotation;
  const pricedLines = priced?.lines ?? [];
  /* The preview's lines come back in the order they were sent, so position maps across. */
  const pricedAt = (index: number) => pricedLines[index] ?? null;
  const sendable = lines.filter(priceable);

  return (
    <>
      <ContextBar
        trail={['Sales', heading]}
        actions={
          <>
            <Button tone="plain" size="compact" onClick={onCancel}>
              Cancel
            </Button>
            <Button
              tone="primary"
              size="compact"
              busy={save.isPending}
              disabled={!ready}
              onClick={() => save.mutate()}
            >
              {quotationId ? 'Save changes' : 'Save as draft'}
            </Button>
          </>
        }
      />
      <WorkSurface>
        <PageHeading
          title={heading}
          detail={
            quotationId
              ? 'Every figure is the service’s, recalculated as the form is changed. The quotation keeps its number; the amendment replaces what it says.'
              : 'Every figure is the service’s, recalculated as the form is filled in. Nothing is recorded until the quotation is saved.'
          }
        />

        {request.data ? (
          <Alert tone="info" title={`Quoting on request ${request.data.number}`}>
            The customer’s own words and quantities are carried across, and any line a
            supplier has quoted on is costed from the best offer on file. The quotation
            will be linked to the request.
          </Alert>
        ) : null}

        {save.isError ? <Alert tone="error">{describe(save.error).message}</Alert> : null}

        {/* ----------------------------------------------------------- customer */}
        <Card title="Customer">
          <div className="form-grid">
            <PartyFinder
              label="Customer"
              kind="customer"
              selected={customer}
              onSelect={setCustomer}
              autoFocus={!requestId}
              error={fieldError(save.error, 'customer_id')}
            />
            <Field label="Their reference" optional hint="The customer’s own enquiry number.">
              {(id) => (
                <TextInput
                  id={id}
                  value={reference}
                  onChange={(event) => setReference(event.target.value)}
                />
              )}
            </Field>
            <Field
              label="Valid until"
              optional
              hint="The quotation expires after this date."
              error={fieldError(save.error, 'valid_until')}
            >
              {(id) => (
                <TextInput
                  id={id}
                  type="date"
                  value={validUntil}
                  onChange={(event) => setValidUntil(event.target.value)}
                />
              )}
            </Field>
          </div>
          {customer?.credit_on_hold ? (
            <Alert tone="warning" title={`${customer.name} is on credit hold`}>
              {customer.credit_hold_reason ??
                'Quoting is allowed; an order against it will be refused until the hold is lifted.'}
            </Alert>
          ) : null}
        </Card>

        {/* -------------------------------------------------------------- lines */}
        <Card
          title="Items"
          subtitle="Each line is priced from its cost. Leave the margin blank to use the pricing policy."
          actions={
            <Button
              tone="secondary"
              size="compact"
              onClick={() => setLines((rows) => [...rows, blankLine()])}
            >
              Add a line
            </Button>
          }
        >
          <div className="stack gap-4">
            {lines.map((line, index) => (
              <LineEditor
                key={line.key}
                line={line}
                index={index}
                units={units.data ?? []}
                warehouses={warehouses.data ?? []}
                priced={pricedAt(sendable.indexOf(line))}
                pricing={preview.isFetching}
                removable={lines.length > 1}
                onChange={(patch) => amend(line.key, patch)}
                onTake={(product) => void take(line.key, product)}
                onRemove={() =>
                  setLines((rows) => rows.filter((row) => row.key !== line.key))
                }
              />
            ))}
          </div>
        </Card>

        {/* ------------------------------------------------------------ charges */}
        <Charges charges={charges} onChange={setCharges} />

        {/* -------------------------------------------------------------- terms */}
        <Card title="Terms" subtitle="Validity and payment, as stated to the customer.">
          <div className="form-grid">
            <Field
              label="Discount on the whole quotation"
              optional
              hint="A percentage off every line, applied after each line’s own discount."
            >
              {(id) => (
                <TextInput
                  id={id}
                  numeric
                  value={documentDiscount}
                  onChange={(event) => setDocumentDiscount(event.target.value)}
                  placeholder="0"
                />
              )}
            </Field>
            <Field label="Terms" optional full>
              {(id) => (
                <TextArea
                  id={id}
                  rows={2}
                  value={terms}
                  onChange={(event) => setTerms(event.target.value)}
                  placeholder="Delivery, payment and validity terms as the customer should read them."
                />
              )}
            </Field>
            <Field label="Note to the customer" optional full>
              {(id) => (
                <TextArea
                  id={id}
                  rows={2}
                  value={notes}
                  onChange={(event) => setNotes(event.target.value)}
                />
              )}
            </Field>
          </div>
        </Card>

        {/* ------------------------------------------------------------- totals */}
        <Card title="What the customer pays">
          {!ready ? (
            <EmptyState
              title="Not yet priceable"
              detail="Select a customer, then give a line a description, a quantity and a cost."
            />
          ) : preview.isError ? (
            <Alert tone="error" title="The quotation cannot be priced as entered">
              {describe(preview.error).message}
            </Alert>
          ) : !priced ? (
            <Skeleton rows={3} height={24} />
          ) : (
            <div className="stack gap-4">
              <div className="measure-row">
                <TotalDisplay
                  label="Net of discount"
                  value={money(priced.net_total, currency)}
                  compact
                />
                <TotalDisplay
                  label="Tax"
                  value={money(priced.tax_total, currency)}
                  compact
                />
                <TotalDisplay
                  label="Total payable"
                  value={money(priced.total_payable, currency)}
                  tone="due"
                />
              </div>
              {!isZero(priced.discount_total) ? (
                <p className="caption">
                  Discount allowed: {money(priced.discount_total, currency)}.
                </p>
              ) : null}
              {priced.requires_approval ? (
                <Alert tone="warning" title="Approval is required before this quotation may be issued">
                  {priced.approval_reason ?? 'The discount exceeds your limit.'}
                </Alert>
              ) : null}
              {can('costing.view') && preview.data?.costing ? (
                <Margin preview={preview.data} />
              ) : null}
            </div>
          )}
        </Card>

        <div className="row row--end gap-3">
          <Button tone="plain" onClick={onCancel}>
            Cancel
          </Button>
          <Button
            tone="primary"
            size="transactional"
            busy={save.isPending}
            disabled={!ready}
            onClick={() => save.mutate()}
          >
            {quotationId ? 'Save changes' : 'Save as draft'}
          </Button>
        </div>
      </WorkSurface>
    </>
  );
}

/* ====================================================================== line */

function LineEditor({
  line,
  index,
  units,
  warehouses,
  priced,
  pricing,
  removable,
  onChange,
  onTake,
  onRemove,
}: {
  line: LineForm;
  index: number;
  units: Unit[];
  warehouses: StockWarehouse[];
  priced: Quotation['lines'][number] | null;
  pricing: boolean;
  removable: boolean;
  onChange: (patch: Partial<LineForm>) => void;
  onTake: (product: Product) => void;
  onRemove: () => void;
}) {
  const currency = useCurrency();

  return (
    <div className="builder-line">
      <div className="builder-line__head">
        <span className="builder-line__index">{index + 1}</span>
        {line.sku ? <span className="builder-line__sku">{line.sku}</span> : null}
        <div className="grow" />
        {priced ? (
          <span className="builder-line__total">
            {money(priced.total_payable, currency)}
            {pricing ? <span className="caption"> · repricing</span> : null}
          </span>
        ) : (
          <span className="caption">Not priced yet</span>
        )}
        {removable ? (
          <button type="button" className="text-button" onClick={onRemove}>
            Remove
          </button>
        ) : null}
      </div>

      <div className="form-grid">
        <div className="form-grid__full">
          <Field
            label="Find a catalogue item"
            optional
            hint="Leave blank and enter a description below for an item not in the catalogue."
          >
            {() => <ProductFinder onSelect={onTake} sellableOnly />}
          </Field>
        </div>

        <div className="form-grid__full">
          <Field label="Description" required hint="As it will appear on the quotation.">
            {(id) => (
              <TextInput
                id={id}
                value={line.description}
                onChange={(event) => onChange({ description: event.target.value })}
              />
            )}
          </Field>
        </div>

        <Field label="Quantity" required>
          {(id) => (
            <TextInput
              id={id}
              numeric
              value={line.quantity}
              onChange={(event) => onChange({ quantity: event.target.value })}
            />
          )}
        </Field>

        <Field label="Unit">
          {(id) => (
            <Select
              id={id}
              value={line.unitId ?? ''}
              onChange={(event) => onChange({ unitId: event.target.value || null })}
            >
              <option value="">Not stated</option>
              {units.map((unit) => (
                <option key={unit.id} value={unit.id}>
                  {unit.name} ({unit.code})
                </option>
              ))}
            </Select>
          )}
        </Field>

        <Field
          label="Supplied from"
          hint={
            line.held === null
              ? 'Stock is reserved on conversion; an ordered line goes to procurement.'
              : `${showQuantity(line.held)} free at ${
                  warehouses.find((item) => item.id === line.warehouseId)?.name ?? 'the warehouse'
                }.`
          }
        >
          {(id, describedBy) => (
            <Select
              id={id}
              aria-describedby={describedBy}
              value={line.supply}
              onChange={(event) =>
                onChange({ supply: event.target.value as LineForm['supply'] })
              }
            >
              <option value="stock">Stock held</option>
              <option value="supplier">Ordered from a supplier</option>
              <option value="both">Part stock, rest ordered</option>
            </Select>
          )}
        </Field>

        {line.supply === 'stock' || line.supply === 'both' ? (
          <Field label="Warehouse" required>
            {(id) => (
              <Select
                id={id}
                value={line.warehouseId ?? ''}
                onChange={(event) => onChange({ warehouseId: event.target.value || null })}
              >
                <option value="">Choose a warehouse</option>
                {warehouses.map((warehouse) => (
                  <option key={warehouse.id} value={warehouse.id}>
                    {warehouse.name}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        ) : null}

        {line.supply === 'both' ? (
          <Field label="From stock" required hint="The remainder is ordered.">
            {(id) => (
              <TextInput
                id={id}
                numeric
                value={line.stockQuantity}
                onChange={(event) => onChange({ stockQuantity: event.target.value })}
              />
            )}
          </Field>
        ) : null}

        {line.supply !== 'stock' ? (
          <>
            <div className="form-grid__full">
              <PartyFinder
                label="Supplier"
                kind="supplier"
                required={false}
                selected={line.supplier}
                hint={
                  line.offerLineId
                    ? 'Priced from a recorded offer against this request.'
                    : 'Name them to have the order routed to procurement on conversion.'
                }
                onSelect={(party) => onChange({ supplier: party, offerLineId: null })}
              />
            </div>

            <Field label="Lead time (days)" optional hint="What the supplier quoted.">
              {(id) => (
                <TextInput
                  id={id}
                  numeric
                  value={line.leadTimeDays}
                  placeholder="—"
                  onChange={(event) => onChange({ leadTimeDays: event.target.value })}
                />
              )}
            </Field>
          </>
        ) : null}

        <Field
          label="Unit cost"
          required
          hint={line.costSource ? `From ${line.costSource}` : 'What this costs you, per unit.'}
        >
          {(id, describedBy) => (
            <TextInput
              id={id}
              aria-describedby={describedBy}
              numeric
              value={line.unitCost}
              placeholder="0.00"
              onChange={(event) => onChange({ unitCost: event.target.value, costSource: null })}
            />
          )}
        </Field>

        <Field
          label="Price to charge"
          optional
          hint={
            line.askingPrice.trim() && priced
              ? `Priced at ${money(priced.unit_net_price, currency)} a unit.`
              : 'Per unit. The service finds the margin that reaches it.'
          }
        >
          {(id, describedBy) => (
            <TextInput
              id={id}
              aria-describedby={describedBy}
              numeric
              value={line.askingPrice}
              placeholder={priced ? priced.unit_net_price : '0.00'}
              onChange={(event) => onChange({ askingPrice: event.target.value })}
            />
          )}
        </Field>

        <Field
          label="Margin"
          optional
          hint={
            line.askingPrice.trim()
              ? 'A price to charge is set, so the service works the margin out.'
              : line.marginRate
                ? `${percent(Number(line.marginRate), 2)} ${
                    line.marginMethod === 'markup_on_cost' ? 'on cost' : 'of the price'
                  }`
                : 'Blank uses the pricing policy.'
          }
        >
          {(id, describedBy) => (
            <TextInput
              id={id}
              aria-describedby={describedBy}
              numeric
              value={line.marginRate}
              placeholder="policy"
              disabled={Boolean(line.askingPrice.trim())}
              onChange={(event) => onChange({ marginRate: event.target.value })}
            />
          )}
        </Field>

        <Field label="Margin method">
          {(id) => (
            <Select
              id={id}
              value={line.marginMethod}
              onChange={(event) =>
                onChange({ marginMethod: event.target.value as LineForm['marginMethod'] })
              }
            >
              <option value="markup_on_cost">Markup on cost</option>
              <option value="target_gross_margin">Target gross margin</option>
            </Select>
          )}
        </Field>

        <Field label="Discount" optional hint="Applied to this line only.">
          {(id) => (
            <TextInput
              id={id}
              numeric
              value={line.discountValue}
              onChange={(event) => onChange({ discountValue: event.target.value })}
            />
          )}
        </Field>

        <Field label="Discount kind">
          {(id) => (
            <Select
              id={id}
              value={line.discountMethod}
              onChange={(event) =>
                onChange({ discountMethod: event.target.value as LineForm['discountMethod'] })
              }
            >
              <option value="percentage">Percentage</option>
              <option value="amount">Amount per unit</option>
            </Select>
          )}
        </Field>

        <Field label="Specification" optional full>
          {(id) => (
            <TextInput
              id={id}
              value={line.specification}
              onChange={(event) => onChange({ specification: event.target.value })}
              placeholder="Model, pack size or anything the customer stipulated."
            />
          )}
        </Field>
      </div>

      {priced ? (
        <dl className="builder-line__figures">
          <div>
            <dt>Unit price</dt>
            <dd className="numeric">{money(priced.unit_net_price, currency)}</dd>
          </div>
          <div>
            <dt>Quantity</dt>
            <dd className="numeric">{showQuantity(priced.quantity)}</dd>
          </div>
          <div>
            <dt>Net</dt>
            <dd className="numeric">{money(priced.net_price, currency)}</dd>
          </div>
          <div>
            <dt>Tax</dt>
            <dd className="numeric">{money(priced.tax_amount, currency)}</dd>
          </div>
          <div>
            <dt>Line total</dt>
            <dd className="numeric cell-strong">{money(priced.total_payable, currency)}</dd>
          </div>
        </dl>
      ) : null}
    </div>
  );
}

/* =================================================================== charges */

function Charges({
  charges,
  onChange,
}: {
  charges: ChargeForm[];
  onChange: (next: ChargeForm[]) => void;
}) {
  const currency = useCurrency();
  const add = () =>
    onChange([
      ...charges,
      {
        key: nextKey(),
        category: 'Freight',
        amount: '',
        method: 'by_value',
        reference: '',
      },
    ]);

  return (
    <Card
      title="Charges to recover"
      subtitle="Freight, clearing, duty and the like, apportioned across the lines before margin."
      actions={
        <Button tone="secondary" size="compact" onClick={add}>
          Add a charge
        </Button>
      }
    >
      {charges.length === 0 ? (
        <EmptyState
          title="No charges recorded"
          detail="Add a charge where a cost of delivery belongs in the price."
        />
      ) : (
        <div className="stack gap-4">
          {charges.map((charge) => (
            <div key={charge.key} className="form-grid">
              <Field label="Charge">
                {(id) => (
                  <Select
                    id={id}
                    value={charge.category}
                    onChange={(event) =>
                      onChange(
                        charges.map((item) =>
                          item.key === charge.key
                            ? { ...item, category: event.target.value }
                            : item,
                        ),
                      )
                    }
                  >
                    {CHARGE_CATEGORIES.map((category) => (
                      <option key={category} value={category}>
                        {category}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>
              <Field label={`Amount (${currency.code})`} required>
                {(id) => (
                  <TextInput
                    id={id}
                    numeric
                    value={charge.amount}
                    placeholder="0.00"
                    onChange={(event) =>
                      onChange(
                        charges.map((item) =>
                          item.key === charge.key
                            ? { ...item, amount: event.target.value }
                            : item,
                        ),
                      )
                    }
                  />
                )}
              </Field>
              <Field
                label="Apportion"
                hint={
                  ALLOCATION_METHODS.find(([value]) => value === charge.method)?.[2] ?? undefined
                }
              >
                {(id, describedBy) => (
                  <Select
                    id={id}
                    aria-describedby={describedBy}
                    value={charge.method}
                    onChange={(event) =>
                      onChange(
                        charges.map((item) =>
                          item.key === charge.key
                            ? { ...item, method: event.target.value }
                            : item,
                        ),
                      )
                    }
                  >
                    {ALLOCATION_METHODS.map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>
              <Field label="Reference" optional>
                {(id) => (
                  <TextInput
                    id={id}
                    value={charge.reference}
                    placeholder="Invoice or waybill number"
                    onChange={(event) =>
                      onChange(
                        charges.map((item) =>
                          item.key === charge.key
                            ? { ...item, reference: event.target.value }
                            : item,
                        ),
                      )
                    }
                  />
                )}
              </Field>
              <div style={{ alignSelf: 'end', paddingBottom: 'var(--space-2)' }}>
                <button
                  type="button"
                  className="text-button"
                  onClick={() => onChange(charges.filter((item) => item.key !== charge.key))}
                >
                  Remove this charge
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

/* ==================================================================== margin */

/** The internal view of the preview. Behind ``costing.view``, per PRD 14. */
function Margin({ preview }: { preview: QuotationPreview }) {
  const currency = useCurrency();
  const costing = preview.costing!;
  return (
    <div className="stack gap-3">
      <SectionHeader
        title="Your side of it"
        detail="Not shown on anything the customer receives."
      />
      <div className="measure-row">
        <TotalDisplay
          label="Landed cost"
          value={money(costing.landed_cost_total, currency)}
          compact
        />
        <TotalDisplay label="Margin" value={money(costing.margin_total, currency)} compact />
        <TotalDisplay
          label="Contribution"
          value={money(costing.contribution_after_commission, currency)}
          caption="After commission"
          compact
        />
      </div>
    </div>
  );
}
