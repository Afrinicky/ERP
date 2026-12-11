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
 * A line is priced from its cost. Where the operator knows the price they intend to
 * charge rather than the margin they intend to earn, "Price to charge" sets the line's
 * margin to reach it; the figure shown back is still the engine's, so a rate that
 * cannot land exactly on the asking price is visible rather than hidden.
 */

import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { Party, Product, Quotation, QuotationPreview, Unit } from '@/api/types';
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
import { isZero } from '@/lib/decimal';
import { describe, fieldError } from '@/lib/errors';
import { money, percent, quantity as showQuantity } from '@/lib/format';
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
  marginMethod: 'markup_on_cost' | 'target_gross_margin';
  discountValue: string;
  discountMethod: 'percentage' | 'amount';
  lineWeight: string;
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
    marginMethod: 'markup_on_cost',
    discountValue: '0',
    discountMethod: 'percentage',
    lineWeight: '0',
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

/**
 * The margin rate that takes a cost to an asking price.
 *
 * This solves for an input, not for a figure anyone is shown: the price displayed is
 * always the one the engine returns for the rate this produces. A rate that rounds to
 * a price a pesewa away is therefore visible on the screen rather than assumed.
 */
function rateForPrice(
  cost: string,
  price: string,
  method: LineForm['marginMethod'],
): string | null {
  const costValue = Number(cost);
  const priceValue = Number(price);
  if (!Number.isFinite(costValue) || !Number.isFinite(priceValue)) return null;
  if (costValue <= 0 || priceValue <= 0) return null;
  const rate =
    method === 'markup_on_cost' ? priceValue / costValue - 1 : 1 - costValue / priceValue;
  if (!Number.isFinite(rate) || rate < 0 || rate >= 1_000) return null;
  return rate.toFixed(6);
}

export function QuotationBuilder({
  requestId,
  onCancel,
  onSaved,
}: {
  /** Quote on a customer's request, carrying its lines across. */
  requestId?: string | null;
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
          }))
        : [blankLine()],
    );
  }, [request.data]);

  useEffect(() => {
    if (requestCustomer.data) setCustomer(requestCustomer.data);
  }, [requestCustomer.data]);

  const amend = (key: string, patch: Partial<LineForm>) =>
    setLines((rows) => rows.map((row) => (row.key === key ? { ...row, ...patch } : row)));

  /**
   * Put a catalogue item on a line, with what is known about its cost.
   *
   * The preferred supplier's last price is the cost this business would actually pay,
   * so it is offered ahead of the stock valuation; both are labelled with where they
   * came from and when, because a price recorded a year ago is not a price.
   */
  const take = async (key: string, product: Product) => {
    amend(key, {
      productId: product.id,
      sku: product.sku,
      description: product.name,
      unitId: product.sales_unit_fk ?? product.stock_unit_fk,
      lineWeight: product.weight_kg ?? '0',
    });
    try {
      const suppliers = await api.catalogue.suppliersOf(product.id);
      const preferred =
        suppliers.find((item) => item.is_preferred && item.last_price) ??
        suppliers.find((item) => item.last_price);
      if (preferred?.last_price) {
        amend(key, {
          unitCost: preferred.last_price,
          costSource: `${preferred.supplier_name ?? 'Supplier'}, ${
            preferred.price_recorded_on ?? 'date not recorded'
          }`,
        });
        return;
      }
    } catch {
      // No supplier link is an ordinary state, not a failure; fall through to stock.
    }
    try {
      const positions = await api.inventory.positions({ q: product.sku });
      const held = positions.find((item) => item.product_id === product.id && item.unit_cost);
      if (held?.unit_cost) {
        amend(key, { unitCost: held.unit_cost, costSource: `Stock at ${held.warehouse}` });
      }
    } catch {
      // Without the costing permission the stock cost is withheld, which is correct.
    }
  };

  /* ---------------------------------------------------------------- the draft */

  const ready = Boolean(customer) && lines.some(priceable);

  const draft = useMemo(
    () => ({
      customer_id: customer?.id ?? '',
      request_id: requestId ?? null,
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
        ...(line.marginRate.trim()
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
      requestId
        ? api.quotations.fromRequest(requestId, draft)
        : api.quotations.create(draft),
    onSuccess: (quotation) => {
      void client.invalidateQueries({ queryKey: ['sales'] });
      void client.invalidateQueries({ queryKey: ['sourcing'] });
      toast.show('success', `${quotation.number} saved as a draft.`);
      onSaved(quotation);
    },
    onError: (error) => toast.show('error', describe(error).message),
  });

  const priced = preview.data?.quotation;
  const pricedLines = priced?.lines ?? [];
  /* The preview's lines come back in the order they were sent, so position maps across. */
  const pricedAt = (index: number) => pricedLines[index] ?? null;
  const sendable = lines.filter(priceable);

  return (
    <>
      <ContextBar
        trail={['Sales', requestId ? 'Quote a request' : 'New quotation']}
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
              Save as draft
            </Button>
          </>
        }
      />
      <WorkSurface>
        <PageHeading
          title={requestId ? 'Quote a request' : 'New quotation'}
          detail="The figures are the service’s own, recalculated as you type. Nothing is kept until you save."
        />

        {request.data ? (
          <Alert tone="info" title={`Quoting on request ${request.data.number}`}>
            The customer’s own words and quantities are carried across. The quotation will
            be linked to the request.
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
              hint="After this date the quotation expires on its own."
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
        <Card title="Terms" subtitle="What the customer is told about validity and payment.">
          <div className="form-grid">
            <Field
              label="Discount on the whole quotation"
              optional
              hint="A percentage off every line, after each line’s own discount."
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
              title="Not enough to price yet"
              detail="Choose a customer, then give a line a description, a quantity and a cost."
            />
          ) : preview.isError ? (
            <Alert tone="error" title="The quotation cannot be priced as it stands">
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
                <Alert tone="warning" title="This quotation will need approval before it is issued">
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
            Save as draft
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
  priced: Quotation['lines'][number] | null;
  pricing: boolean;
  removable: boolean;
  onChange: (patch: Partial<LineForm>) => void;
  onTake: (product: Product) => void;
  onRemove: () => void;
}) {
  const currency = useCurrency();
  const [asking, setAsking] = useState('');

  /* Setting an asking price sets the margin that reaches it; the engine confirms it. */
  const askFor = (value: string) => {
    setAsking(value);
    if (!value.trim()) {
      onChange({ marginRate: '' });
      return;
    }
    const rate = rateForPrice(line.unitCost, value, line.marginMethod);
    if (rate !== null) onChange({ marginRate: rate });
  };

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
            hint="Or type the description below for something not in the catalogue."
          >
            {() => <ProductFinder onSelect={onTake} sellableOnly />}
          </Field>
        </div>

        <div className="form-grid__full">
          <Field label="Description" required hint="What the customer will read on the quotation.">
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
          hint="Per unit. Sets the margin needed to reach it."
        >
          {(id, describedBy) => (
            <TextInput
              id={id}
              aria-describedby={describedBy}
              numeric
              value={asking}
              placeholder={priced ? priced.unit_net_price : '0.00'}
              onChange={(event) => askFor(event.target.value)}
            />
          )}
        </Field>

        <Field
          label="Margin"
          optional
          hint={
            line.marginRate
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
              onChange={(event) => {
                setAsking('');
                onChange({ marginRate: event.target.value });
              }}
            />
          )}
        </Field>

        <Field label="Margin method">
          {(id) => (
            <Select
              id={id}
              value={line.marginMethod}
              onChange={(event) => {
                const method = event.target.value as LineForm['marginMethod'];
                onChange({ marginMethod: method });
                if (asking) {
                  const rate = rateForPrice(line.unitCost, asking, method);
                  if (rate !== null) onChange({ marginMethod: method, marginRate: rate });
                }
              }}
            >
              <option value="markup_on_cost">Markup on cost</option>
              <option value="target_gross_margin">Target gross margin</option>
            </Select>
          )}
        </Field>

        <Field label="Discount" optional hint="Off this line only.">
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
          title="No charges"
          detail="Add one where a cost of getting the goods here belongs in the price."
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
