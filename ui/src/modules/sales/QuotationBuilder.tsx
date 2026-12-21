/**
 * The quotation builder: one row per item, priced as it is typed.
 *
 * Laid out the way the common sales packages lay out an estimate, because that is
 * what people arriving from them expect and what is quickest in a busy week: the
 * customer at the top, a table of items with quantity, cost, markup and price, the
 * total underneath. What is needed less often (where an item comes from, charges,
 * terms) folds away under the row or the table.
 *
 * Every figure comes from the service. The draft is sent to /quotations/preview a
 * moment after typing stops and the engine's answer is shown, so the price read here
 * is the price that will be issued: the margin policy, the apportioned charges and the
 * tax rules applied by the engine, not approximated in the browser.
 *
 * Pricing is cost plus markup. The supplier's price is the unit cost; a markup for the
 * whole quotation applies to every line without its own; typing a unit price instead
 * asks the engine for the markup that reaches it.
 *
 * Anything missing can be added without losing the quotation: a customer, a product
 * or a supplier is added on its own page and the operator is brought back here, with
 * everything as it was and the new record in place.
 */

import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type {
  Product,
  Quotation,
  QuotationDraft,
  QuotationPreview,
  QuotationTax,
  StockPosition,
  StockWarehouse,
  Unit,
} from '@/api/types';
import { ItemInput, PartyFinder } from '@/components/finders';
import { Icons } from '@/components/icons';
import {
  Alert,
  Button,
  Dialog,
  Disclosure,
  EmptyState,
  Field,
  SearchField,
  Select,
  Skeleton,
  StatusChip,
  Switch,
  TextArea,
  TextInput,
  useToast,
} from '@/components/primitives';
import { ContextBar, WorkSurface } from '@/components/shell';
import { difference, fromPercent, isNegative, isZero, toPercent } from '@/lib/decimal';
import { ResumeBar, useAutosave } from '@/lib/autosave';
import { useDetour, useResume, useResuming } from '@/lib/detour';
import { describe, fieldError } from '@/lib/errors';
import { date as formatDate, editable, money, quantity as showQuantity } from '@/lib/format';
import { useCurrency, useSession } from '@/lib/session';

/* ==================================================================== state */

export type BuilderMode =
  | { kind: 'new'; customerId?: string | null }
  | { kind: 'request'; requestId: string }
  | { kind: 'edit'; quotationId: string }
  | { kind: 'copy'; quotationId: string };

interface Chosen {
  id: string;
  name: string;
}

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
  /** Per cent on cost. Empty means the quotation's markup applies. */
  markup: string;
  /** What to charge per unit; the engine finds the markup that reaches it. */
  price: string;
  /** Per cent off this line. */
  discount: string;
  /**
   * Where the line is supplied from. It decides what happens when the quotation
   * becomes an order: a stock part is reserved, a supplier part goes to purchasing.
   * The customer's document does not show it.
   */
  supply: 'stock' | 'supplier' | 'both';
  stockQuantity: string;
  warehouseId: string | null;
  /** What that warehouse holds free, for the operator to see before committing. */
  held: string | null;
  supplier: Chosen | null;
  /** The recorded supplier offer this line is priced from, where there is one. */
  offerLineId: string | null;
  leadTimeDays: string;
  /** The customer request line this answers, where the quotation is on a request. */
  requestLineId: string | null;
  lineWeight: string;
}

interface ChargeForm {
  key: string;
  category: string;
  amount: string;
  method: string;
  reference: string;
}

/** Everything on the form, so it can be put aside during a detour and restored. */
interface BuilderState {
  customer: Chosen | null;
  reference: string;
  validUntil: string;
  /** Per cent on cost for every line without its own; empty leaves it to the rules. */
  markup: string;
  /** Per cent off the whole quotation. */
  discount: string;
  terms: string;
  notes: string;
  lines: LineForm[];
  charges: ChargeForm[];
  /** Codes of the taxes switched off for this quotation. */
  taxesOff: string[];
  /** The number of the quotation this one was started from. */
  copiedFrom: string | null;
  /** Which line's details are open. */
  open: string | null;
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

const ALLOCATION_METHODS: [string, string][] = [
  ['by_value', 'By value'],
  ['by_weight', 'By weight'],
  ['by_quantity', 'By quantity'],
  ['equal_share', 'Equally'],
];

let sequence = 0;
const nextKey = () => `line-${Date.now().toString(36)}-${(sequence += 1)}`;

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
    markup: '',
    price: '',
    discount: '',
    supply: 'supplier',
    stockQuantity: '0',
    warehouseId: null,
    held: null,
    supplier: null,
    offerLineId: null,
    leadTimeDays: '',
    requestLineId: null,
    lineWeight: '0',
  };
}

function blankState(): BuilderState {
  return {
    customer: null,
    reference: '',
    validUntil: '',
    markup: '',
    discount: '',
    terms: '',
    notes: '',
    lines: [blankLine()],
    charges: [],
    taxesOff: [],
    copiedFrom: null,
    open: null,
  };
}

/** The form as it bears on what is kept: which line is open, and line keys, do not. */
function comparable(state: BuilderState): string {
  return JSON.stringify({
    ...state,
    open: null,
    lines: state.lines.map((line) => ({ ...line, key: '' })),
    charges: state.charges.map((charge) => ({ ...charge, key: '' })),
  });
}

const FIGURE = /^\d*(\.\d*)?$/;

/** A line the service can price: words, a quantity and a cost. */
function priceable(line: LineForm): boolean {
  return (
    line.description.trim().length > 0 &&
    !isZero(line.quantity) &&
    line.unitCost.trim() !== '' &&
    FIGURE.test(line.unitCost.trim())
  );
}

/** A written quotation as the form holds it, to edit it or to start from it. */
function fromDraft(draft: QuotationDraft, copying: boolean): BuilderState {
  const markups = new Set(
    draft.lines.map((line) => (line.margin_method === 'markup_on_cost' ? line.margin_rate : null)),
  );
  /* One markup on every line reads as the quotation's markup, as it was most likely typed. */
  const shared =
    markups.size === 1 && draft.lines.length > 0 ? [...markups][0] ?? null : null;
  return {
    customer: { id: draft.customer_id, name: draft.customer_name ?? '' },
    reference: copying ? '' : (draft.customer_reference ?? ''),
    validUntil: copying ? '' : (draft.valid_until ?? ''),
    markup: shared ? toPercent(shared) : '',
    discount: isZero(draft.document_discount_value) ? '' : toPercent(draft.document_discount_value),
    terms: draft.terms ?? '',
    notes: draft.notes ?? '',
    taxesOff: draft.tax_exclusions ?? [],
    copiedFrom: copying ? draft.number : null,
    open: null,
    charges: draft.expenses.map((expense) => ({
      key: nextKey(),
      category: expense.category,
      amount: editable(expense.amount),
      method: expense.method,
      reference: expense.reference ?? '',
    })),
    lines: draft.lines.map((line) => {
      const stock = line.sources.find((source) => source.kind === 'stock');
      const bought = line.sources.find((source) => source.kind === 'supplier');
      return {
        ...blankLine(),
        productId: line.product_id,
        sku: line.sku,
        description: line.description,
        specification: line.specification ?? '',
        unitId: line.unit_id,
        quantity: editable(line.quantity),
        unitCost: line.unit_cost ? editable(line.unit_cost) : '',
        markup:
          shared === null && line.margin_rate !== null && line.margin_method === 'markup_on_cost'
            ? toPercent(line.margin_rate)
            : '',
        discount:
          line.discount_method === 'percentage' && !isZero(line.discount_value)
            ? toPercent(line.discount_value)
            : '',
        supply: stock && bought ? 'both' : stock ? 'stock' : 'supplier',
        stockQuantity: stock ? editable(stock.quantity) : '0',
        warehouseId: stock?.warehouse_id ?? null,
        supplier:
          bought?.supplier_id ? { id: bought.supplier_id, name: bought.supplier_name ?? '' } : null,
        offerLineId: copying ? null : (bought?.supplier_quotation_line_id ?? null),
        leadTimeDays: bought?.lead_time_days != null ? String(bought.lead_time_days) : '',
        requestLineId: copying ? null : line.request_line_id,
        lineWeight: editable(line.line_weight),
      };
    }),
  };
}

/* ================================================================== builder */

export function QuotationBuilder({
  mode,
  onCancel,
  onSaved,
}: {
  mode: BuilderMode;
  onCancel: () => void;
  onSaved: (quotation: Quotation) => void;
}) {
  const currency = useCurrency();
  const client = useQueryClient();
  const toast = useToast();
  const { can } = useSession();
  const startDetour = useDetour();

  const [form, setForm] = useState<BuilderState>(blankState);
  const [error, setError] = useState<unknown>(null);
  const [copying, setCopying] = useState(false);
  const patch = (changes: Partial<BuilderState>) => setForm((state) => ({ ...state, ...changes }));
  /* Read by work that finishes after a render, such as pricing a product just chosen. */
  const latest = useRef(form);
  latest.current = form;

  /* Coming back from adding a record: the form is restored, so nothing is loaded over it. */
  const resuming = useResuming();
  const loaded = useRef(resuming);
  /* The form as it started, so only changes to it are kept by auto-save. */
  const baseline = useRef(comparable(form));
  const begin = (state: BuilderState) => {
    baseline.current = comparable(state);
    setForm(state);
  };
  const unchanged = useCallback((state: BuilderState) => comparable(state) === baseline.current, []);
  const autosave = useAutosave<BuilderState>({
    name:
      mode.kind === 'new'
        ? 'quotation:new'
        : mode.kind === 'request'
          ? `quotation:request:${mode.requestId}`
          : `quotation:${mode.kind}:${mode.quotationId}`,
    value: form,
    blank: unchanged,
    restore: (state) => {
      loaded.current = true;
      setForm(state);
    },
    skip: resuming,
  });

  const editingId = mode.kind === 'edit' ? mode.quotationId : null;
  const requestId = mode.kind === 'request' ? mode.requestId : null;
  const title =
    mode.kind === 'edit'
      ? 'Edit quotation'
      : mode.kind === 'request'
        ? 'Quote a request'
        : 'New quotation';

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

  /* ----------------------------------------------------- starting points */

  const source = useQuery({
    queryKey: ['quotations', 'draft', mode.kind === 'edit' || mode.kind === 'copy' ? mode.quotationId : null],
    queryFn: () =>
      api.quotations.draft(mode.kind === 'edit' || mode.kind === 'copy' ? mode.quotationId : ''),
    enabled: (mode.kind === 'edit' || mode.kind === 'copy') && !resuming,
  });
  useEffect(() => {
    if (!source.data || loaded.current) return;
    loaded.current = true;
    begin(fromDraft(source.data, mode.kind === 'copy'));
  }, [source.data, mode.kind]);

  const presetCustomer = mode.kind === 'new' ? (mode.customerId ?? null) : null;
  const preset = useQuery({
    queryKey: ['parties', 'one', presetCustomer],
    queryFn: () => api.parties.read(presetCustomer!),
    enabled: Boolean(presetCustomer) && !resuming,
  });
  useEffect(() => {
    if (!preset.data || loaded.current) return;
    loaded.current = true;
    begin({ ...latest.current, customer: { id: preset.data.id, name: preset.data.name } });
  }, [preset.data]);

  const request = useQuery({
    queryKey: ['sourcing', 'request', requestId],
    queryFn: () => api.sourcing.request(requestId!),
    enabled: Boolean(requestId),
  });
  const requestCustomer = useQuery({
    queryKey: ['parties', 'one', request.data?.customer_fk],
    queryFn: () => api.parties.read(request.data!.customer_fk),
    enabled: Boolean(request.data?.customer_fk) && !resuming,
  });
  /* The offers recorded against the request, ranked by the service. */
  const comparison = useQuery({
    queryKey: ['sourcing', 'comparison', requestId],
    queryFn: () => api.sourcing.comparison(requestId!),
    enabled: Boolean(requestId) && !resuming,
  });

  /*
   * A request starts the form with its own lines, each priced from the best offer on
   * it. The ranking is the service's: it converts every offer to base currency and
   * apportions each supplier's own freight, so the cheapest headline is not always the
   * one taken.
   */
  useEffect(() => {
    if (loaded.current || !request.data || !requestCustomer.data || comparison.isLoading) return;
    loaded.current = true;
    const best = new Map(
      (comparison.data ?? []).flatMap((line) => {
        const offer = line.offers.find(
          (item) => item.supplier_quotation_line_id === line.best_offer_id,
        );
        return offer ? [[line.request_line_id, offer] as const] : [];
      }),
    );
    begin({
      ...blankState(),
      customer: { id: requestCustomer.data.id, name: requestCustomer.data.name },
      reference: request.data.customer_reference ?? '',
      lines:
        request.data.lines.length > 0
          ? request.data.lines.map((line) => {
              const offer = best.get(line.id);
              return {
                ...blankLine(),
                productId: line.product_fk,
                description: line.description,
                specification: line.specification ?? '',
                unitId: line.unit_fk,
                quantity: editable(line.quantity),
                requestLineId: line.id,
                ...(offer
                  ? {
                      unitCost: editable(offer.comparable_unit_cost),
                      costSource: `their offer ${offer.reference}`,
                      supplier: { id: offer.supplier_id, name: offer.supplier_name },
                      offerLineId: offer.supplier_quotation_line_id,
                      leadTimeDays:
                        offer.lead_time_days === null ? '' : String(offer.lead_time_days),
                    }
                  : {}),
              };
            })
          : [blankLine()],
    });
  }, [request.data, requestCustomer.data, comparison.data, comparison.isLoading]);

  /* ------------------------------------------------------- the lines */

  const amend = (key: string, changes: Partial<LineForm>) =>
    setForm((state) => ({
      ...state,
      lines: state.lines.map((row) => (row.key === key ? { ...row, ...changes } : row)),
    }));

  const addLine = () => {
    const line = blankLine();
    setForm((state) => ({ ...state, lines: [...state.lines, line] }));
    window.setTimeout(() => {
      document.querySelector<HTMLInputElement>(`[data-line="${line.key}"] .quote-item input`)?.focus();
    }, 0);
  };

  /**
   * Put a catalogue item on a line, with where it comes from and what it costs.
   *
   * Stock is preferred where enough is free, because selling what is held costs
   * nothing to procure and delivers at once; otherwise the line is ordered, from the
   * preferred supplier where one is linked, at the price last recorded from them.
   */
  const take = async (key: string, product: Product) => {
    const wanted = latest.current.lines.find((row) => row.key === key)?.quantity ?? '1';
    amend(key, {
      productId: product.id,
      sku: product.sku,
      description: product.name,
      unitId: product.sales_unit_fk ?? product.stock_unit_fk,
      lineWeight: product.weight_kg ?? '0',
      offerLineId: null,
    });

    let position: StockPosition | undefined;
    if (product.holds_stock) {
      try {
        const positions = await api.inventory.positions({ q: product.sku });
        position = positions
          .filter((item) => item.product_id === product.id)
          .sort((first, second) => Number(second.available) - Number(first.available))[0];
      } catch {
        // Without the stock permission nothing is known of what is held, which is correct.
      }
    }

    if (position && Number(position.available) >= Number(wanted || '0')) {
      amend(key, {
        supply: 'stock',
        warehouseId: position.warehouse_id,
        held: position.available,
        stockQuantity: wanted,
        ...(position.unit_cost
          ? { unitCost: editable(position.unit_cost), costSource: 'stock cost' }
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
        amend(key, {
          supplier: {
            id: preferred.supplier_fk,
            name: preferred.supplier_party_name ?? 'Supplier',
          },
          leadTimeDays: preferred.lead_time_days === null ? '' : String(preferred.lead_time_days),
          ...(preferred.last_price
            ? {
                unitCost: editable(preferred.last_price),
                costSource: preferred.price_recorded_on
                  ? `their price of ${formatDate(preferred.price_recorded_on)}`
                  : 'their last price',
              }
            : {}),
        });
        return;
      }
    } catch {
      // No supplier link is an ordinary state, not a failure.
    }
    if (position?.unit_cost) {
      amend(key, {
        unitCost: editable(position.unit_cost),
        costSource: 'stock cost',
      });
    }
  };

  /* --------------------------------------------------------- detours */

  const detour = (kind: 'customer' | 'supplier' | 'product', slot: string, typed: string) =>
    startDetour<BuilderState>({
      kind,
      slot,
      from: mode.kind === 'edit' && source.data ? `Edit ${source.data.number}` : title,
      name: typed,
      state: form,
      preset: kind === 'product' ? { item_class: 'stocked' } : undefined,
    });

  useResume<BuilderState>((state, slot, created) => {
    loaded.current = true;
    setForm(state);
    if (!created) return;
    if (slot === 'customer') {
      setForm((current) => ({ ...current, customer: created }));
      return;
    }
    const [what, key] = slot.split(':');
    if (!key) return;
    if (what === 'supplier') {
      setForm((current) => ({
        ...current,
        open: key,
        lines: current.lines.map((row) =>
          row.key === key
            ? { ...row, supplier: created, offerLineId: null, supply: row.supply === 'stock' ? 'supplier' : row.supply }
            : row,
        ),
      }));
    } else if (what === 'product') {
      void api.catalogue.read(created.id).then(
        (product) => void take(key, product),
        () => undefined,
      );
    }
  });

  /* -------------------------------------------------------- the draft */

  const sourcesOf = (line: LineForm): Record<string, unknown>[] => {
    if (line.supply !== 'supplier' && !line.warehouseId) return [];
    if (line.supply !== 'stock' && !line.supplier) return [];
    const fromStock =
      line.supply === 'stock' ? line.quantity : line.supply === 'both' ? line.stockQuantity : '0';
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

  const ready = Boolean(form.customer) && form.lines.some(priceable);

  const draft = useMemo(() => {
    const shared = form.markup.trim() ? fromPercent(form.markup) : null;
    return {
      customer_id: form.customer?.id ?? '',
      request_id: requestId ?? null,
      customer_reference: form.reference || null,
      valid_until: form.validUntil || null,
      currency_code: currency.code,
      document_discount_method: 'percentage',
      document_discount_value: (form.discount.trim() && fromPercent(form.discount)) || '0',
      terms: form.terms || null,
      notes: form.notes || null,
      tax_exclusions: form.taxesOff,
      lines: form.lines.filter(priceable).map((line) => {
        const own = line.markup.trim() ? fromPercent(line.markup) : null;
        const sources = sourcesOf(line);
        return {
          description: line.description.trim(),
          quantity: line.quantity,
          product_id: line.productId,
          request_line_id: line.requestLineId,
          specification: line.specification || null,
          unit_id: line.unitId,
          unit_cost: line.unitCost,
          line_weight: line.lineWeight || '0',
          ...(sources.length > 0 ? { sources } : {}),
          ...(line.price.trim() && FIGURE.test(line.price.trim())
            ? { margin_method: 'markup_on_cost', target_unit_price: line.price.trim() }
            : (own ?? shared)
              ? { margin_method: 'markup_on_cost', margin_rate: own ?? shared }
              : {}),
          discount_method: 'percentage',
          discount_value: (line.discount.trim() && fromPercent(line.discount)) || '0',
        };
      }),
      expenses: form.charges
        .filter((charge) => charge.category && !isZero(charge.amount))
        .map((charge, index) => ({
          category: charge.category,
          amount: charge.amount,
          reference: charge.reference || `CHG-${index + 1}`,
          method: charge.method,
        })),
    };
  }, [form, requestId, currency.code]);

  /*
   * Price the draft a moment after the typing stops. A round trip per keystroke would
   * cost more than it tells and make the figures flicker while they are read.
   */
  const [settled, setSettled] = useState(draft);
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(draft), 350);
    return () => window.clearTimeout(timer);
  }, [draft]);
  const previewable = Boolean(settled.customer_id) && settled.lines.length > 0;

  const preview = useQuery<QuotationPreview>({
    queryKey: ['quotations', 'preview', settled],
    queryFn: () => api.quotations.preview(settled),
    enabled: previewable,
    retry: false,
    staleTime: 60_000,
    placeholderData: (previous) => previous,
  });

  const priced = preview.data?.quotation;
  const sendable = form.lines.filter(priceable);
  /* The preview's lines come back in the order they were sent. */
  const pricedFor = (line: LineForm) => {
    const index = sendable.indexOf(line);
    return index >= 0 ? (priced?.lines[index] ?? null) : null;
  };
  const costingFor = (line: LineForm) => {
    const index = sendable.indexOf(line);
    return index >= 0 ? (preview.data?.costing?.lines[index] ?? null) : null;
  };
  const needsApproval = Boolean(priced?.requires_approval);
  const mayIssue = can('quotation.issue') && !needsApproval;

  /* ------------------------------------------------------------ saving */

  const save = useMutation({
    mutationFn: async (issue: boolean) => {
      const saved = editingId
        ? await api.quotations.replace(editingId, draft)
        : requestId
          ? await api.quotations.fromRequest(requestId, draft)
          : await api.quotations.create(draft);
      if (!issue) return saved;
      if (saved.requires_approval) return api.quotations.submit(saved.id);
      return api.quotations.issue(saved.id, form.validUntil || null);
    },
    onSuccess: (quotation) => {
      void client.invalidateQueries({ queryKey: ['sales'] });
      void client.invalidateQueries({ queryKey: ['sourcing'] });
      void client.invalidateQueries({ queryKey: ['quotations'] });
      toast.show(
        'success',
        quotation.state === 'issued'
          ? `${quotation.number} issued.`
          : quotation.state === 'pending_approval'
            ? `${quotation.number} sent for approval.`
            : `${quotation.number} saved.`,
      );
      autosave.clear();
      onSaved(quotation);
    },
    onError: (failure) => {
      setError(failure);
      toast.show('error', describe(failure).message);
    },
  });

  const loading =
    !resuming &&
    !loaded.current &&
    (mode.kind === 'edit' || mode.kind === 'copy'
      ? source.isLoading
      : mode.kind === 'request'
        ? request.isLoading || requestCustomer.isLoading || comparison.isLoading
        : Boolean(presetCustomer) && preset.isLoading);

  return (
    <>
      <ContextBar
        trail={['Sales', mode.kind === 'edit' && source.data ? `Edit ${source.data.number}` : title]}
        actions={
          <>
            <Button tone="plain" size="compact" onClick={onCancel}>
              Cancel
            </Button>
            {mode.kind !== 'edit' ? (
              <Button tone="plain" size="compact" onClick={() => setCopying(true)}>
                Clone from…
              </Button>
            ) : null}
            <Button
              tone={mayIssue || needsApproval ? 'secondary' : 'primary'}
              size="compact"
              busy={save.isPending && save.variables === false}
              disabled={!ready || save.isPending}
              onClick={() => save.mutate(false)}
            >
              Save draft
            </Button>
            {can('quotation.issue') || needsApproval ? (
              <Button
                tone="primary"
                size="compact"
                busy={save.isPending && save.variables === true}
                disabled={!ready || save.isPending}
                onClick={() => save.mutate(true)}
              >
                {needsApproval ? 'Save and send for approval' : 'Save and issue'}
              </Button>
            ) : null}
          </>
        }
      />
      <WorkSurface>
        <div className="quote">
          <ResumeBar autosave={autosave} />
          <header className="quote__head">
            <h1 className="quote__title">
              {mode.kind === 'edit' && source.data ? source.data.number : title}
            </h1>
            {form.copiedFrom ? (
              <StatusChip tone="neutral">{`Cloned from ${form.copiedFrom}`}</StatusChip>
            ) : null}
            {request.data ? (
              <StatusChip tone="info">{`Request ${request.data.number}`}</StatusChip>
            ) : null}
          </header>

          {loading ? (
            <Skeleton rows={6} height={28} />
          ) : (
            <>
              <section className="quote__party">
                <div className="quote__customer">
                  <PartyFinder
                    label="Customer"
                    kind="customer"
                    selected={form.customer}
                    onSelect={(party) =>
                      patch({ customer: party ? { id: party.id, name: party.name } : null })
                    }
                    onCreate={(typed) => detour('customer', 'customer', typed)}
                    autoFocus={!form.customer && mode.kind === 'new'}
                    error={fieldError(error, 'customer_id')}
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
                <Field label="Valid until" optional error={fieldError(error, 'valid_until')}>
                  {(id) => (
                    <TextInput
                      id={id}
                      type="date"
                      value={form.validUntil}
                      onChange={(event) => patch({ validUntil: event.target.value })}
                    />
                  )}
                </Field>
                <Field label="Markup (%)" optional>
                  {(id) => (
                    <TextInput
                      id={id}
                      numeric
                      value={form.markup}
                      onChange={(event) => patch({ markup: event.target.value })}
                    />
                  )}
                </Field>
              </section>

              <div className="quote__lines">
                <table className="quote-table">
                  <thead>
                    <tr>
                      <th className="quote-table__index" aria-label="Line" />
                      <th>Item</th>
                      <th className="numeric quote-table__qty">Qty</th>
                      <th className="numeric quote-table__money">Unit cost</th>
                      <th className="numeric quote-table__rate">Markup %</th>
                      <th className="numeric quote-table__money">Unit price</th>
                      <th className="numeric quote-table__amount">Amount</th>
                      <th className="quote-table__menu" aria-label="Line actions" />
                    </tr>
                  </thead>
                  <tbody>
                    {form.lines.map((line, index) => (
                      <LineRow
                        key={line.key}
                        line={line}
                        index={index}
                        last={index === form.lines.length - 1}
                        open={form.open === line.key}
                        shared={form.markup}
                        units={units.data ?? []}
                        warehouses={warehouses.data ?? []}
                        priced={pricedFor(line)}
                        costing={costingFor(line)}
                        repricing={preview.isFetching}
                        removable={form.lines.length > 1}
                        onChange={(changes) => amend(line.key, changes)}
                        onTake={(product) => void take(line.key, product)}
                        onToggle={() =>
                          patch({ open: form.open === line.key ? null : line.key })
                        }
                        onRemove={() =>
                          setForm((state) => ({
                            ...state,
                            lines: state.lines.filter((row) => row.key !== line.key),
                          }))
                        }
                        onNext={addLine}
                        onAddProduct={(typed) => detour('product', `product:${line.key}`, typed)}
                        onAddSupplier={(typed) =>
                          detour('supplier', `supplier:${line.key}`, typed)
                        }
                      />
                    ))}
                  </tbody>
                </table>
                <div className="quote__add">
                  <Button tone="secondary" size="compact" onClick={addLine}>
                    Add line
                  </Button>
                </div>
              </div>

              <div className="quote__foot">
                <div className="quote__extras">
                  <Disclosure
                    summary={
                      form.charges.length > 0
                        ? `Delivery and other charges (${form.charges.length})`
                        : 'Delivery and other charges'
                    }
                  >
                    <Charges
                      charges={form.charges}
                      onChange={(charges) => patch({ charges })}
                    />
                  </Disclosure>
                  <Disclosure summary="Discount, terms and note">
                    <div className="form-grid">
                      <Field label="Discount on everything (%)" optional>
                        {(id) => (
                          <TextInput
                            id={id}
                            numeric
                            value={form.discount}
                            placeholder="0"
                            onChange={(event) => patch({ discount: event.target.value })}
                          />
                        )}
                      </Field>
                      <Field label="Terms" optional full>
                        {(id) => (
                          <TextArea
                            id={id}
                            rows={2}
                            value={form.terms}
                            onChange={(event) => patch({ terms: event.target.value })}
                          />
                        )}
                      </Field>
                      <Field label="Note to the customer" optional full>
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
                  </Disclosure>
                  <Disclosure
                    summary={
                      form.taxesOff.length > 0
                        ? `Tax (${form.taxesOff.length} off)`
                        : 'Tax'
                    }
                  >
                    <Taxes
                      taxes={preview.data?.taxes ?? []}
                      off={form.taxesOff}
                      onChange={(taxesOff) => patch({ taxesOff })}
                    />
                  </Disclosure>
                </div>

                <div className="quote__totals" aria-live="polite">
                  {!ready ? (
                    <dl className="summary-list">
                      <div>
                        <dt>Subtotal</dt>
                        <dd className="muted">—</dd>
                      </div>
                      <div className="summary-list__total">
                        <dt>Total</dt>
                        <dd className="muted">—</dd>
                      </div>
                    </dl>
                  ) : preview.isError ? (
                    <Alert tone="error">{describe(preview.error).message}</Alert>
                  ) : !priced ? (
                    <Skeleton rows={3} height={20} />
                  ) : (
                    <>
                      <dl className="summary-list">
                        <div>
                          <dt>Subtotal</dt>
                          <dd>{money(priced.net_total, currency)}</dd>
                        </div>
                        {!isZero(priced.discount_total) ? (
                          <div>
                            <dt>Discount</dt>
                            <dd>{money(priced.discount_total, currency)}</dd>
                          </div>
                        ) : null}
                        <div>
                          <dt>Tax</dt>
                          <dd>{money(priced.tax_total, currency)}</dd>
                        </div>
                        <div className="summary-list__total">
                          <dt>Total</dt>
                          <dd>{money(priced.total_payable, currency)}</dd>
                        </div>
                        {!isZero(priced.withholding_total) ? (
                          <>
                            <div>
                              <dt>Less withholding tax</dt>
                              <dd>{money(`-${priced.withholding_total}`, currency)}</dd>
                            </div>
                            <div className="summary-list__total">
                              <dt>Net payable</dt>
                              <dd>
                                {money(
                                  difference(priced.total_payable, priced.withholding_total),
                                  currency,
                                )}
                              </dd>
                            </div>
                          </>
                        ) : null}
                      </dl>
                      {preview.data?.costing ? (
                        <dl className="summary-list summary-list--internal">
                          <div>
                            <dt>Your cost</dt>
                            <dd>{money(preview.data.costing.landed_cost_total, currency)}</dd>
                          </div>
                          <div>
                            <dt>Profit</dt>
                            <dd>
                              {money(
                                preview.data.costing.contribution_after_commission,
                                currency,
                              )}
                            </dd>
                          </div>
                        </dl>
                      ) : null}
                      {needsApproval ? (
                        <Alert tone="warning" title="Needs approval">
                          {priced.approval_reason ?? 'The discount exceeds your limit.'}
                        </Alert>
                      ) : null}
                    </>
                  )}
                </div>
              </div>
            </>
          )}
        </div>

        {copying ? (
          <CopyFrom
            onClose={() => setCopying(false)}
            onChoose={(chosen) => {
              setCopying(false);
              loaded.current = true;
              setForm((state) => {
                const copied = fromDraft(chosen, true);
                return {
                  ...copied,
                  customer: state.customer ?? copied.customer,
                  reference: state.reference,
                  validUntil: state.validUntil,
                };
              });
            }}
          />
        ) : null}
      </WorkSurface>
    </>
  );
}

/* ====================================================================== line */

function LineRow({
  line,
  index,
  last,
  open,
  shared,
  units,
  warehouses,
  priced,
  costing,
  repricing,
  removable,
  onChange,
  onTake,
  onToggle,
  onRemove,
  onNext,
  onAddProduct,
  onAddSupplier,
}: {
  line: LineForm;
  index: number;
  last: boolean;
  open: boolean;
  shared: string;
  units: Unit[];
  warehouses: StockWarehouse[];
  priced: Quotation['lines'][number] | null;
  costing: NonNullable<QuotationPreview['costing']>['lines'][number] | null;
  repricing: boolean;
  removable: boolean;
  onChange: (changes: Partial<LineForm>) => void;
  onTake: (product: Product) => void;
  onToggle: () => void;
  onRemove: () => void;
  onNext: () => void;
  onAddProduct: (typed: string) => void;
  onAddSupplier: (typed: string) => void;
}) {
  const currency = useCurrency();
  const warehouse = warehouses.find((item) => item.id === line.warehouseId)?.name;
  /* A stock line with no warehouse cannot be priced, so its details open themselves. */
  const attention = line.supply !== 'supplier' && !line.warehouseId;
  const showing = open || attention;
  const pricedByHand = line.price.trim() !== '';

  /* Enter on the last line's last figure starts the next line, as in a spreadsheet. */
  const onEnter = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Enter' && last) {
      event.preventDefault();
      onNext();
    }
  };

  const supplyText =
    line.supply === 'stock'
      ? `From stock${warehouse ? ` · ${warehouse}` : ''}${
          line.held !== null ? ` · ${showQuantity(line.held)} free` : ''
        }`
      : line.supplier
        ? `${line.supply === 'both' ? 'Part stock, rest from' : 'From'} ${line.supplier.name}${
            line.leadTimeDays ? ` · ${line.leadTimeDays} days` : ''
          }`
        : 'No supplier chosen';

  return (
    <Fragment>
      <tr className={`quote-row${showing ? ' quote-row--open' : ''}`} data-line={line.key}>
        <td className="quote-table__index">{index + 1}</td>
        <td className="quote-table__item">
          <ItemInput
            description={line.description}
            sku={line.sku}
            productId={line.productId}
            onType={(description) =>
              onChange(
                description.trim() === ''
                  ? { description, productId: null, sku: null }
                  : { description },
              )
            }
            onTake={onTake}
            onAddProduct={onAddProduct}
          />
          {line.description.trim() || line.productId ? (
          <button type="button" className="quote-row__supply" onClick={onToggle}>
            <span className={line.supplier || line.supply === 'stock' ? undefined : 'quote-row__missing'}>
              {supplyText}
            </span>
            {line.costSource ? <span className="muted"> · {line.costSource}</span> : null}
          </button>
          ) : null}
        </td>
        <td className="numeric">
          <TextInput
            aria-label={`Quantity, line ${index + 1}`}
            className="quote-input"
            numeric
            value={line.quantity}
            onChange={(event) => onChange({ quantity: event.target.value })}
          />
        </td>
        <td className="numeric">
          <TextInput
            aria-label={`Unit cost, line ${index + 1}`}
            className="quote-input"
            numeric
            value={line.unitCost}
            placeholder="0.00"
            onChange={(event) => onChange({ unitCost: event.target.value, costSource: null })}
          />
        </td>
        <td className="numeric">
          <TextInput
            aria-label={`Markup per cent, line ${index + 1}`}
            className="quote-input"
            numeric
            value={pricedByHand ? '' : line.markup}
            placeholder={
              costing && costing.margin_method === 'markup_on_cost'
                ? toPercent(costing.margin_rate).replace(/(\.\d{1,2})\d*$/, '$1')
                : shared
            }
            disabled={pricedByHand}
            onChange={(event) => onChange({ markup: event.target.value })}
          />
        </td>
        <td className="numeric">
          <TextInput
            aria-label={`Unit price, line ${index + 1}`}
            className="quote-input"
            numeric
            value={line.price}
            placeholder={priced ? Number(priced.unit_net_price).toFixed(2) : '0.00'}
            onChange={(event) => onChange({ price: event.target.value })}
            onKeyDown={onEnter}
          />
        </td>
        <td className="numeric quote-table__amount">
          {priced ? (
            <span className={repricing ? 'quote-row__stale' : undefined}>
              {money(priced.net_price, currency)}
            </span>
          ) : (
            <span className="muted">—</span>
          )}
        </td>
        <td className="quote-table__menu">
          <button
            type="button"
            className="icon-button"
            aria-expanded={showing}
            aria-label={`Details, line ${index + 1}`}
            onClick={onToggle}
          >
            <span className={showing ? 'icon-flip' : undefined}>
              <Icons.chevronDown />
            </span>
          </button>
          {removable ? (
            <button
              type="button"
              className="icon-button"
              aria-label={`Remove line ${index + 1}`}
              onClick={onRemove}
            >
              <Icons.minus />
            </button>
          ) : null}
        </td>
      </tr>
      {showing ? (
        <tr className="quote-detail">
          <td />
          <td colSpan={7}>
            <div className="quote-detail__grid">
              <Field label="Supplied from">
                {(id) => (
                  <Select
                    id={id}
                    value={line.supply}
                    onChange={(event) =>
                      onChange({ supply: event.target.value as LineForm['supply'] })
                    }
                  >
                    <option value="supplier">Ordered from a supplier</option>
                    <option value="stock">Stock held</option>
                    <option value="both">Part stock, rest ordered</option>
                  </Select>
                )}
              </Field>
              {line.supply !== 'stock' ? (
                <div className="quote-detail__wide">
                  <PartyFinder
                    label="Supplier"
                    kind="supplier"
                    required={false}
                    selected={line.supplier}
                    onSelect={(party) =>
                      onChange({
                        supplier: party ? { id: party.id, name: party.name } : null,
                        offerLineId: null,
                      })
                    }
                    onCreate={onAddSupplier}
                  />
                </div>
              ) : null}
              {line.supply !== 'stock' ? (
                <Field label="Lead time (days)" optional>
                  {(id) => (
                    <TextInput
                      id={id}
                      numeric
                      value={line.leadTimeDays}
                      onChange={(event) =>
                        onChange({ leadTimeDays: event.target.value.replace(/\D/g, '') })
                      }
                    />
                  )}
                </Field>
              ) : null}
              {line.supply !== 'supplier' ? (
                <Field label="Warehouse" required>
                  {(id) => (
                    <Select
                      id={id}
                      value={line.warehouseId ?? ''}
                      onChange={(event) => onChange({ warehouseId: event.target.value || null })}
                    >
                      <option value="">Choose</option>
                      {warehouses.map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.name}
                        </option>
                      ))}
                    </Select>
                  )}
                </Field>
              ) : null}
              {line.supply === 'both' ? (
                <Field label="From stock" required>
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
                        {unit.name}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>
              <Field label="Discount (%)" optional>
                {(id) => (
                  <TextInput
                    id={id}
                    numeric
                    value={line.discount}
                    placeholder="0"
                    onChange={(event) => onChange({ discount: event.target.value })}
                  />
                )}
              </Field>
              <div className="quote-detail__wide">
                <Field label="Specification" optional>
                  {(id) => (
                    <TextInput
                      id={id}
                      value={line.specification}
                      onChange={(event) => onChange({ specification: event.target.value })}
                    />
                  )}
                </Field>
              </div>
            </div>
          </td>
        </tr>
      ) : null}
    </Fragment>
  );
}

/* =================================================================== charges */

/** Every tax that applies to this quotation, each switched on or off for it alone. */
function Taxes({
  taxes,
  off,
  onChange,
}: {
  taxes: QuotationTax[];
  off: string[];
  onChange: (next: string[]) => void;
}) {
  const currency = useCurrency();
  if (taxes.length === 0) {
    return <p className="muted">No taxes apply.</p>;
  }
  return (
    <ul className="quote-taxes">
      {taxes.map((tax) => {
        const on = !off.includes(tax.code);
        const rate = `${toPercent(tax.rate)}%`;
        return (
          <li key={tax.code} className="quote-taxes__row">
            <Switch
              label={`${tax.name} ${rate}`}
              checked={on}
              onChange={(next) =>
                onChange(next ? off.filter((code) => code !== tax.code) : [...off, tax.code])
              }
            />
            <span className="quote-taxes__amount">
              {tax.withheld ? 'Withheld ' : ''}
              {on ? money(tax.amount, currency) : '—'}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

function Charges({
  charges,
  onChange,
}: {
  charges: ChargeForm[];
  onChange: (next: ChargeForm[]) => void;
}) {
  const currency = useCurrency();
  const change = (key: string, changes: Partial<ChargeForm>) =>
    onChange(charges.map((item) => (item.key === key ? { ...item, ...changes } : item)));

  return (
    <div className="stack gap-3">
      {charges.map((charge) => (
        <div key={charge.key} className="quote-charge">
          <Field label="Charge">
            {(id) => (
              <Select
                id={id}
                value={charge.category}
                onChange={(event) => change(charge.key, { category: event.target.value })}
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
                onChange={(event) => change(charge.key, { amount: event.target.value })}
              />
            )}
          </Field>
          <Field label="Spread over items">
            {(id) => (
              <Select
                id={id}
                value={charge.method}
                onChange={(event) => change(charge.key, { method: event.target.value })}
              >
                {ALLOCATION_METHODS.map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <button
            type="button"
            className="text-button quote-charge__remove"
            onClick={() => onChange(charges.filter((item) => item.key !== charge.key))}
          >
            Remove
          </button>
        </div>
      ))}
      <div>
        <Button
          tone="secondary"
          size="compact"
          onClick={() =>
            onChange([
              ...charges,
              { key: nextKey(), category: 'Freight', amount: '', method: 'by_value', reference: '' },
            ])
          }
        >
          Add a charge
        </Button>
      </div>
    </div>
  );
}

/* ================================================================= copy from */

/** Start from an earlier quotation or pro forma: its items, costs and markups. */
function CopyFrom({
  onClose,
  onChoose,
}: {
  onClose: () => void;
  onChoose: (draft: QuotationDraft) => void;
}) {
  const currency = useCurrency();
  const toast = useToast();
  const [term, setTerm] = useState('');
  const [taking, setTaking] = useState<string | null>(null);
  const recent = useQuery({
    queryKey: ['sales', 'quotations', 'copy-from'],
    queryFn: () => api.quotations.list({ limit: 100 }),
  });
  const needle = term.trim().toLowerCase();
  const shown = (recent.data?.items ?? []).filter(
    (item) =>
      !needle ||
      item.number.toLowerCase().includes(needle) ||
      (item.customer_name ?? '').toLowerCase().includes(needle) ||
      item.lines.some((line) => line.description.toLowerCase().includes(needle)),
  );

  const take = async (id: string) => {
    setTaking(id);
    try {
      onChoose(await api.quotations.draft(id));
    } catch (failure) {
      toast.show('error', describe(failure).message);
      setTaking(null);
    }
  };

  return (
    <Dialog title="Clone a quotation" size="lg" onClose={onClose}>
      <div className="stack gap-3">
        <SearchField
          label="Search quotations"
          value={term}
          autoFocus
          placeholder="Number, customer or item"
          onChange={setTerm}
        />
        {recent.isPending ? (
          <Skeleton rows={4} height={18} />
        ) : shown.length === 0 ? (
          <EmptyState title="No quotation found" />
        ) : (
          <div className="table-frame" style={{ maxHeight: '22rem', overflowY: 'auto' }}>
            <table className="table table--compact">
              <thead>
                <tr>
                  <th>Number</th>
                  <th>Customer</th>
                  <th>Items</th>
                  <th className="numeric">Total</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {shown.map((item) => (
                  <tr key={item.id}>
                    <td>{item.number}</td>
                    <td className="table__cell--wrap">{item.customer_name ?? '—'}</td>
                    <td className="table__cell--wrap muted">
                      {item.lines
                        .slice(0, 3)
                        .map((line) => line.description)
                        .join(', ')}
                      {item.lines.length > 3 ? ` +${item.lines.length - 3}` : ''}
                    </td>
                    <td className="numeric">{money(item.total_payable, currency)}</td>
                    <td className="table__actions">
                      <Button
                        tone="secondary"
                        size="compact"
                        busy={taking === item.id}
                        onClick={() => void take(item.id)}
                      >
                        Clone
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </Dialog>
  );
}
