/**
 * One product's record: what it is, what is held of it, who supplies it, how it scans.
 *
 * The catalogue entry and the stock balance are two different things, and confusing
 * them is the commonest way to lose an afternoon: adding a product does not put any
 * of it on a shelf. This panel says so plainly and offers the way to do the second
 * from the record of the first, so the two steps read as one job.
 */

import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { Attribute, Category, Product, SupplierProduct, Unit } from '@/api/types';
import { PartyFinder } from '@/components/finders';
import { RecordLink } from '@/components/links';
import {
  Alert,
  Button,
  Checkbox,
  ConfirmDialog,
  Dialog,
  EmptyState,
  Field,
  RowMenu,
  SectionHeader,
  Select,
  Skeleton,
  StatusChip,
  Tabs,
  TextArea,
  TextInput,
  type Tone,
  useToast,
} from '@/components/primitives';
import { usePurge } from "@/components/purge";
import { describe, fieldError } from '@/lib/errors';
import { useDetour } from '@/lib/detour';
import { editable, money, quantity } from '@/lib/format';
import { useCurrency, useSession } from '@/lib/session';

export const CLASS_LABEL: Record<Product['item_class'], string> = {
  stocked: 'Stocked',
  non_stock: 'Procured on demand',
  service: 'Service',
  bundle: 'Bundle',
};

export const CLASS_TONE: Record<Product['item_class'], Tone> = {
  stocked: 'ok',
  non_stock: 'info',
  service: 'neutral',
  bundle: 'accent',
};

export const CLASS_HINT: Record<Product['item_class'], string> = {
  stocked: 'Held in inventory. Carries a stock balance and a valuation.',
  non_stock: 'Bought against a customer order. Never carries a stock balance.',
  service: 'Labour or another intangible. Never carries a stock balance.',
  bundle: 'A kit. Its components carry the balances, not the kit itself.',
};

export const TRACKING_LABEL: Record<string, string> = {
  none: 'None',
  batch: 'Batch or lot',
  serial: 'Serial',
};

const SYMBOLOGIES: [string, string][] = [
  ['ean_13', 'EAN-13'],
  ['ean_8', 'EAN-8'],
  ['upc_a', 'UPC-A'],
  ['itf_14', 'ITF-14'],
  ['code_128', 'CODE-128'],
  ['code_39', 'CODE-39'],
  ['internal', 'Internal'],
];

type View = 'details' | 'stock' | 'suppliers' | 'barcodes';
export type RecordView = View;

/** A supplier link being written, kept while the operator steps out to add the supplier. */
export interface LinkDraft {
  productId: string;
  /** The link being changed, where it is an existing one. */
  linkId: string | null;
  supplier: { id: string; name: string } | null;
  supplierSku: string;
  price: string;
  leadTime: string;
  preferred: boolean;
}

export function ProductRecord({
  product: initial,
  units,
  categories,
  initialView,
  linking,
  onLinked,
  onClose,
  onAddStock,
}: {
  product: Product;
  units: Unit[];
  categories: Category[];
  initialView?: View;
  /** A link to reopen, on coming back from adding its supplier. */
  linking?: LinkDraft | null;
  onLinked?: () => void;
  onClose: () => void;
  /** Take the operator to where a balance is actually recorded. */
  onAddStock?: (product: Product) => void;
}) {
  const { can } = useSession();
  const [view, setView] = useState<View>(initialView ?? 'details');
  useEffect(() => {
    if (initialView) setView(initialView);
  }, [initialView]);

  /* Re-read, because the list's copy is a summary and may be a search result old. */
  const fresh = useQuery({
    queryKey: ['products', 'one', initial.id],
    queryFn: () => api.catalogue.read(initial.id),
    initialData: initial,
  });
  const product = fresh.data ?? initial;
  const manage = can('product.manage');

  const tabs: { id: View; label: string }[] = [
    { id: 'details', label: 'Details' },
    ...(product.holds_stock ? [{ id: 'stock' as View, label: 'Stock on hand' }] : []),
    { id: 'suppliers', label: 'Suppliers' },
    { id: 'barcodes', label: 'Barcodes' },
  ];

  return (
    <Dialog title={`${product.sku} — ${product.name}`} size="lg" onClose={onClose}>
      <div className="stack gap-5">
        <div className="row gap-2 row--wrap">
          <StatusChip tone={CLASS_TONE[product.item_class]}>
            {CLASS_LABEL[product.item_class]}
          </StatusChip>
          {product.holds_stock ? (
            <StatusChip tone="neutral">Carries a stock balance</StatusChip>
          ) : (
            <StatusChip tone="info">No stock balance</StatusChip>
          )}
          {product.is_variant_parent ? <StatusChip tone="accent">Variant parent</StatusChip> : null}
          {!product.is_active ? <StatusChip tone="warning">Withdrawn</StatusChip> : null}
          {!product.is_sellable ? <StatusChip tone="neutral">Not for sale</StatusChip> : null}
        </div>

        <Tabs items={tabs} active={view} onChange={setView} />

        {view === 'details' ? (
          <Details
            product={product}
            units={units}
            categories={categories}
            canManage={manage}
            onClose={onClose}
          />
        ) : null}
        {view === 'stock' ? <Stock product={product} onAddStock={onAddStock} /> : null}
        {view === 'suppliers' ? (
          <Suppliers
            product={product}
            canManage={can('supplier.manage')}
            resumed={linking && linking.productId === product.id ? linking : null}
            onResumed={onLinked}
          />
        ) : null}
        {view === 'barcodes' ? <Barcodes product={product} canManage={manage} /> : null}
      </div>
    </Dialog>
  );
}

/* ================================================================== details */

function Details({
  product,
  units,
  categories,
  canManage,
  onClose,
}: {
  product: Product;
  units: Unit[];
  categories: Category[];
  canManage: boolean;
  onClose: () => void;
}) {
  const currency = useCurrency();
  const client = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const [withdrawing, setWithdrawing] = useState(false);
  const purge = usePurge();

  const attributes = useQuery({ queryKey: ['attributes'], queryFn: api.catalogue.attributes });
  const unitName = (id: string | null) =>
    id ? (units.find((unit) => unit.id === id)?.name ?? '—') : '—';
  const attributeName = (id: string) =>
    (attributes.data ?? []).find((item: Attribute) => item.id === id)?.name ?? id;
  const categoryName = (id: string | null) =>
    id ? (categories.find((item) => item.id === id)?.name ?? '—') : 'Uncategorised';

  const standing = useMutation({
    mutationFn: (active: boolean) => api.catalogue.amend(product.id, { is_active: active }),
    onSuccess: (next) => {
      void client.invalidateQueries({ queryKey: ['products'] });
      toast.show('success', next.is_active ? 'Product restored.' : 'Product withdrawn.');
      setWithdrawing(false);
    },
    onError: (error) => toast.show('error', describe(error).message),
  });

  if (editing) {
    return (
      <AmendForm
        product={product}
        units={units}
        categories={categories}
        onDone={() => setEditing(false)}
      />
    );
  }

  return (
    <div className="stack gap-5">
      {canManage || purge.item('product', product.id) ? (
        <div className="row gap-2 row--end">
          {canManage ? (
            <Button tone="secondary" size="compact" onClick={() => setEditing(true)}>
              Edit this product
            </Button>
          ) : null}
          <RowMenu
            label={`More for ${product.sku}`}
            items={[
              canManage
                ? product.is_active
                  ? { label: 'Withdraw', onSelect: () => setWithdrawing(true) }
                  : { label: 'Restore', onSelect: () => standing.mutate(true) }
                : null,
              purge.item('product', product.id, onClose),
            ]}
          />
        </div>
      ) : null}

      <dl className="details">
        <dt>Description</dt>
        <dd>{product.description ?? <span className="muted">Not recorded</span>}</dd>
        <dt>Category</dt>
        <dd>{categoryName(product.category_fk)}</dd>
        <dt>Manufacturer</dt>
        <dd>{product.manufacturer ?? <span className="muted">Not recorded</span>}</dd>
        <dt>Model</dt>
        <dd>{product.model_code ?? <span className="muted">Not recorded</span>}</dd>
        <dt>Stock unit</dt>
        <dd>{unitName(product.stock_unit_fk)}</dd>
        <dt>Sales unit</dt>
        <dd>{unitName(product.sales_unit_fk)}</dd>
        <dt>Purchase unit</dt>
        <dd>{unitName(product.purchase_unit_fk)}</dd>
        <dt>Tracking</dt>
        <dd>
          {TRACKING_LABEL[product.tracking_policy]}
          {product.requires_expiry ? ' · expiry date required' : ''}
        </dd>
        <dt>Indicative price</dt>
        <dd className="numeric" style={{ textAlign: 'left' }}>
          {money(product.list_price, currency)}
        </dd>
        <dt>Reorder level</dt>
        <dd className="numeric" style={{ textAlign: 'left' }}>
          {product.reorder_level ? quantity(product.reorder_level) : '—'}
        </dd>
        <dt>Weight</dt>
        <dd className="numeric" style={{ textAlign: 'left' }}>
          {product.weight_kg ? `${quantity(product.weight_kg)} kg` : '—'}
        </dd>
      </dl>

      {product.attribute_values.length > 0 ? (
        <div className="stack gap-2">
          <SectionHeader title="Attributes" />
          <dl className="details">
            {product.attribute_values.map((value) => (
              <div key={value.attribute_fk} style={{ display: 'contents' }}>
                <dt>{attributeName(value.attribute_fk)}</dt>
                <dd>{value.value}</dd>
              </div>
            ))}
          </dl>
        </div>
      ) : null}

      {purge.dialog}

      {withdrawing ? (
        <ConfirmDialog
          title="Withdraw this product?"
          record={`${product.sku} — ${product.name}`}
          consequence="It stops being offered on a quotation, order or counter sale. Everything already recorded against it is untouched, and it can be restored here."
          confirmLabel="Withdraw"
          busy={standing.isPending}
          onClose={() => setWithdrawing(false)}
          onConfirm={() => standing.mutate(false)}
        />
      ) : null}

      <div className="row row--end">
        <Button tone="plain" onClick={onClose}>
          Close
        </Button>
      </div>
    </div>
  );
}

/**
 * Amend a product.
 *
 * Only what changed is sent. The SKU is amendable but set apart, because it is the
 * key an imported catalogue is matched on and changing it silently breaks the next
 * import.
 */
function AmendForm({
  product,
  units,
  categories,
  onDone,
}: {
  product: Product;
  units: Unit[];
  categories: Category[];
  onDone: () => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState({
    sku: product.sku,
    name: product.name,
    description: product.description ?? '',
    item_class: product.item_class,
    category_id: product.category_fk ?? '',
    sales_unit_id: product.sales_unit_fk ?? '',
    purchase_unit_id: product.purchase_unit_fk ?? '',
    manufacturer: product.manufacturer ?? '',
    model_code: product.model_code ?? '',
    country_of_origin: product.country_of_origin ?? '',
    list_price: product.list_price ?? '',
    tracking_policy: product.tracking_policy,
    requires_expiry: product.requires_expiry,
    weight_kg: product.weight_kg ?? '',
    reorder_level: product.reorder_level ?? '',
    reorder_quantity: product.reorder_quantity ?? '',
    lead_time_days: product.lead_time_days?.toString() ?? '',
    is_sellable: product.is_sellable,
    is_purchasable: product.is_purchasable,
  });
  const set = (patch: Partial<typeof form>) => setForm((current) => ({ ...current, ...patch }));
  const holdsStock = form.item_class === 'stocked';

  const amend = useMutation({
    mutationFn: () => {
      const changes: Record<string, unknown> = {};
      const text = (key: keyof typeof form, was: string | null) => {
        const value = String(form[key]).trim();
        if (value !== (was ?? '')) changes[key] = value || null;
      };
      if (form.sku.trim() !== product.sku) changes.sku = form.sku.trim();
      if (form.name.trim() !== product.name) changes.name = form.name.trim();
      text('description', product.description);
      text('manufacturer', product.manufacturer);
      text('model_code', product.model_code);
      text('country_of_origin', product.country_of_origin);
      text('list_price', product.list_price);
      text('weight_kg', product.weight_kg);
      text('reorder_level', product.reorder_level);
      text('reorder_quantity', product.reorder_quantity);
      if (form.item_class !== product.item_class) changes.item_class = form.item_class;
      if (form.category_id !== (product.category_fk ?? ''))
        changes.category_id = form.category_id || null;
      if (form.sales_unit_id !== (product.sales_unit_fk ?? ''))
        changes.sales_unit_id = form.sales_unit_id || null;
      if (form.purchase_unit_id !== (product.purchase_unit_fk ?? ''))
        changes.purchase_unit_id = form.purchase_unit_id || null;
      if (form.tracking_policy !== product.tracking_policy)
        changes.tracking_policy = holdsStock ? form.tracking_policy : 'none';
      if (form.requires_expiry !== product.requires_expiry)
        changes.requires_expiry = holdsStock && form.requires_expiry;
      const lead = form.lead_time_days.trim();
      if (lead !== (product.lead_time_days?.toString() ?? ''))
        changes.lead_time_days = lead ? Number(lead) : null;
      if (form.is_sellable !== product.is_sellable) changes.is_sellable = form.is_sellable;
      if (form.is_purchasable !== product.is_purchasable)
        changes.is_purchasable = form.is_purchasable;
      return api.catalogue.amend(product.id, changes);
    },
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['products'] });
      toast.show('success', 'Product amended.');
      onDone();
    },
  });

  return (
    <div className="stack gap-4">
      {amend.isError ? <Alert tone="error">{describe(amend.error).message}</Alert> : null}

      <div className="form-grid form-grid--two">
        <Field label="SKU" required error={fieldError(amend.error, 'sku')} hint="Changing it changes what an import matches on.">
          {(id, describedBy) => (
            <TextInput
              id={id}
              aria-describedby={describedBy}
              value={form.sku}
              spellCheck={false}
              onChange={(event) => set({ sku: event.target.value.toUpperCase() })}
            />
          )}
        </Field>
        <Field label="Name" required error={fieldError(amend.error, 'name')}>
          {(id) => (
            <TextInput id={id} value={form.name} onChange={(event) => set({ name: event.target.value })} />
          )}
        </Field>

        <Field label="Classification" required hint={CLASS_HINT[form.item_class]}>
          {(id, describedBy) => (
            <Select
              id={id}
              aria-describedby={describedBy}
              value={form.item_class}
              onChange={(event) =>
                set({ item_class: event.target.value as Product['item_class'] })
              }
            >
              {Object.entries(CLASS_LABEL).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </Select>
          )}
        </Field>

        <Field label="Category" optional>
          {(id) => (
            <Select
              id={id}
              value={form.category_id}
              onChange={(event) => set({ category_id: event.target.value })}
            >
              <option value="">Uncategorised</option>
              {categories.map((category) => (
                <option key={category.id} value={category.id}>
                  {'— '.repeat(category.depth)}
                  {category.name}
                </option>
              ))}
            </Select>
          )}
        </Field>

        <Field label="Sales unit" optional hint="How it is sold, where that differs from how it is held.">
          {(id, describedBy) => (
            <Select
              id={id}
              aria-describedby={describedBy}
              value={form.sales_unit_id}
              onChange={(event) => set({ sales_unit_id: event.target.value })}
            >
              <option value="">Same as the stock unit</option>
              {units.map((unit) => (
                <option key={unit.id} value={unit.id}>
                  {unit.name} ({unit.code})
                </option>
              ))}
            </Select>
          )}
        </Field>

        <Field label="Purchase unit" optional>
          {(id) => (
            <Select
              id={id}
              value={form.purchase_unit_id}
              onChange={(event) => set({ purchase_unit_id: event.target.value })}
            >
              <option value="">Same as the stock unit</option>
              {units.map((unit) => (
                <option key={unit.id} value={unit.id}>
                  {unit.name} ({unit.code})
                </option>
              ))}
            </Select>
          )}
        </Field>

        <Field label="Indicative price" optional error={fieldError(amend.error, 'list_price')}>
          {(id) => (
            <TextInput
              id={id}
              numeric
              value={form.list_price}
              placeholder="0.00"
              onChange={(event) => set({ list_price: event.target.value })}
            />
          )}
        </Field>

        <Field label="Manufacturer" optional>
          {(id) => (
            <TextInput
              id={id}
              value={form.manufacturer}
              onChange={(event) => set({ manufacturer: event.target.value })}
            />
          )}
        </Field>

        <Field label="Model" optional>
          {(id) => (
            <TextInput
              id={id}
              value={form.model_code}
              onChange={(event) => set({ model_code: event.target.value })}
            />
          )}
        </Field>

        <Field label="Country of origin" optional>
          {(id) => (
            <TextInput
              id={id}
              value={form.country_of_origin}
              onChange={(event) => set({ country_of_origin: event.target.value })}
            />
          )}
        </Field>

        <Field label="Weight (kg)" optional hint="Used to apportion freight across quotation lines.">
          {(id, describedBy) => (
            <TextInput
              id={id}
              aria-describedby={describedBy}
              numeric
              value={form.weight_kg}
              onChange={(event) => set({ weight_kg: event.target.value })}
            />
          )}
        </Field>

        <Field label="Description" optional full>
          {(id) => (
            <TextArea
              id={id}
              rows={2}
              value={form.description}
              onChange={(event) => set({ description: event.target.value })}
            />
          )}
        </Field>
      </div>

      {holdsStock ? (
        <fieldset className="fieldset">
          <legend className="fieldset__legend">Stock handling</legend>
          <div className="form-grid form-grid--two">
            <Field label="Tracking">
              {(id) => (
                <Select
                  id={id}
                  value={form.tracking_policy}
                  onChange={(event) =>
                    set({ tracking_policy: event.target.value as Product['tracking_policy'] })
                  }
                >
                  {Object.entries(TRACKING_LABEL).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field
              label="Reorder level"
              optional
              hint="At or below this, the item is reported for replenishment."
            >
              {(id, describedBy) => (
                <TextInput
                  id={id}
                  aria-describedby={describedBy}
                  numeric
                  value={form.reorder_level}
                  onChange={(event) => set({ reorder_level: event.target.value })}
                />
              )}
            </Field>
            <Field label="Reorder quantity" optional hint="Quantity to order on replenishment.">
              {(id, describedBy) => (
                <TextInput
                  id={id}
                  aria-describedby={describedBy}
                  numeric
                  value={form.reorder_quantity}
                  onChange={(event) => set({ reorder_quantity: event.target.value })}
                />
              )}
            </Field>
            <Field label="Lead time (days)" optional>
              {(id) => (
                <TextInput
                  id={id}
                  numeric
                  value={form.lead_time_days}
                  onChange={(event) => set({ lead_time_days: event.target.value })}
                />
              )}
            </Field>
            <Checkbox
              label="Requires an expiry date"
              checked={form.requires_expiry}
              onChange={(value) => set({ requires_expiry: value })}
            />
          </div>
        </fieldset>
      ) : (
        <Alert tone="info" title={`${CLASS_LABEL[form.item_class]} items hold no stock`}>
          {CLASS_HINT[form.item_class]} Tracking, expiry and reorder levels do not apply.
        </Alert>
      )}

      <fieldset className="fieldset">
        <legend className="fieldset__legend">Where it may be used</legend>
        <div className="form-grid form-grid--two">
          <Checkbox
            label="May be sold"
            hint="Cleared, the item is no longer offered on a quotation, order or counter sale."
            checked={form.is_sellable}
            onChange={(value) => set({ is_sellable: value })}
          />
          <Checkbox
            label="May be purchased"
            hint="Cleared, the item is no longer offered on a purchase order."
            checked={form.is_purchasable}
            onChange={(value) => set({ is_purchasable: value })}
          />
        </div>
      </fieldset>

      <div className="row row--end gap-3">
        <Button tone="plain" onClick={onDone}>
          Cancel
        </Button>
        <Button tone="primary" busy={amend.isPending} onClick={() => amend.mutate()}>
          Save changes
        </Button>
      </div>
    </div>
  );
}

/* ==================================================================== stock */

/** What is actually held, by warehouse. The catalogue entry alone holds nothing. */
function Stock({
  product,
  onAddStock,
}: {
  product: Product;
  onAddStock?: (product: Product) => void;
}) {
  const currency = useCurrency();
  const { can } = useSession();
  const positions = useQuery({
    queryKey: ['inventory', 'positions', 'product', product.sku],
    queryFn: () => api.inventory.positions({ q: product.sku }),
  });
  const held = (positions.data ?? []).filter((item) => item.product_id === product.id);

  return (
    <div className="stack gap-4">
      {positions.isPending ? (
        <Skeleton rows={3} />
      ) : held.length === 0 ? (
        <EmptyState
          title="No stock held"
          action={
            onAddStock && can('stock.adjust') ? (
              <Button tone="primary" onClick={() => onAddStock(product)}>
                Record stock for this item
              </Button>
            ) : undefined
          }
        />
      ) : (
        <>
          <div className="table-frame" style={{ border: '1px solid var(--colour-border-default)' }}>
            <table className="table table--compact">
              <thead>
                <tr>
                  <th>Warehouse</th>
                  <th className="numeric">Usable</th>
                  <th className="numeric">Reserved</th>
                  <th className="numeric">Available</th>
                  <th className="numeric">Incoming</th>
                  <th className="numeric">Value</th>
                </tr>
              </thead>
              <tbody>
                {held.map((row) => (
                  <tr key={`${row.warehouse_id}-${row.product_id}`}>
                    <td>{row.warehouse}</td>
                    <td className="numeric">{quantity(row.usable)}</td>
                    <td className="numeric">{quantity(row.reserved)}</td>
                    <td className="numeric cell-strong">{quantity(row.available)}</td>
                    <td className="numeric">{quantity(row.incoming)}</td>
                    <td className="numeric">
                      {row.value === null ? '—' : money(row.value, currency)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {onAddStock && can('stock.adjust') ? (
            <div className="row row--end">
              <Button tone="secondary" size="compact" onClick={() => onAddStock(product)}>
                Adjust or add stock
              </Button>
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}

/* ================================================================ suppliers */

function Suppliers({
  product,
  canManage,
  resumed,
  onResumed,
}: {
  product: Product;
  canManage: boolean;
  resumed: LinkDraft | null;
  onResumed?: () => void;
}) {
  const currency = useCurrency();
  const client = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState<LinkDraft | null>(resumed);
  const [removing, setRemoving] = useState<SupplierProduct | null>(null);
  useEffect(() => {
    if (resumed) setEditing(resumed);
  }, [resumed]);

  const suppliers = useQuery({
    queryKey: ['product-suppliers', product.id],
    queryFn: () => api.catalogue.suppliersOf(product.id),
  });

  const unlink = useMutation({
    mutationFn: (link: SupplierProduct) => api.parties.unlinkSupplierProduct(link.id),
    onSuccess: (_, link) => {
      void client.invalidateQueries({ queryKey: ['product-suppliers', product.id] });
      toast.show('success', `${link.supplier_party_name ?? 'Supplier'} unlinked.`);
      setRemoving(null);
    },
    onError: (error) => toast.show('error', describe(error).message),
  });

  const blank: LinkDraft = {
    productId: product.id,
    linkId: null,
    supplier: null,
    supplierSku: '',
    price: '',
    leadTime: '',
    preferred: (suppliers.data ?? []).length === 0,
  };

  const close = () => {
    setEditing(null);
    onResumed?.();
  };

  if (suppliers.isPending) return <Skeleton rows={2} height={16} />;
  const links = suppliers.data ?? [];

  return (
    <div className="stack gap-3">
      {canManage ? (
        <div className="row">
          <div className="grow" />
          <Button tone="secondary" size="compact" onClick={() => setEditing(blank)}>
            Link supplier
          </Button>
        </div>
      ) : null}

      {links.length === 0 ? (
        <EmptyState
          title="No supplier linked"
          action={
            canManage ? (
              <Button tone="primary" onClick={() => setEditing(blank)}>
                Link supplier
              </Button>
            ) : undefined
          }
        />
      ) : (
        <div className="table-frame" style={{ border: '1px solid var(--colour-border-default)' }}>
          <table className="table table--compact">
            <thead>
              <tr>
                <th>Supplier</th>
                <th>Their code</th>
                <th className="numeric">Price</th>
                <th>Recorded</th>
                <th className="numeric">Lead time</th>
                {canManage ? <th /> : null}
              </tr>
            </thead>
            <tbody>
              {links.map((link) => (
                <tr key={link.id}>
                  <td>
                    {link.supplier_party_name ? (
                      <RecordLink kind="party" id={link.supplier_fk}>
                        {link.supplier_party_name}
                      </RecordLink>
                    ) : (
                      <span className="muted">Not named</span>
                    )}
                    {link.is_preferred ? <span className="cell-note">Preferred</span> : null}
                  </td>
                  <td>{link.supplier_sku ?? <span className="muted">—</span>}</td>
                  <td className="numeric">
                    {link.last_price ? money(link.last_price, currency) : '—'}
                  </td>
                  <td className="muted">{link.price_recorded_on ?? '—'}</td>
                  <td className="numeric">
                    {link.lead_time_days !== null ? `${link.lead_time_days} days` : '—'}
                  </td>
                  {canManage ? (
                    <td className="table__actions">
                      <Button
                        tone="plain"
                        size="compact"
                        onClick={() =>
                          setEditing({
                            productId: product.id,
                            linkId: link.id,
                            supplier: {
                              id: link.supplier_fk,
                              name: link.supplier_party_name ?? '',
                            },
                            supplierSku: link.supplier_sku ?? '',
                            price: link.last_price ? editable(link.last_price) : '',
                            leadTime:
                              link.lead_time_days !== null ? String(link.lead_time_days) : '',
                            preferred: link.is_preferred,
                          })
                        }
                      >
                        Edit
                      </Button>
                      <Button tone="plain" size="compact" onClick={() => setRemoving(link)}>
                        Unlink
                      </Button>
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {editing ? (
        <LinkSupplierDialog product={product} draft={editing} onClose={close} />
      ) : null}
      {removing ? (
        <ConfirmDialog
          title="Unlink supplier"
          record={`${removing.supplier_party_name ?? 'Supplier'} — ${product.name}`}
          consequence="Their past prices stay on record."
          confirmLabel="Unlink"
          busy={unlink.isPending}
          onConfirm={() => unlink.mutate(removing)}
          onClose={() => setRemoving(null)}
        />
      ) : null}
    </div>
  );
}

function LinkSupplierDialog({
  product,
  draft,
  onClose,
}: {
  product: Product;
  draft: LinkDraft;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const startDetour = useDetour();
  const [supplierId, setSupplierId] = useState<string | null>(draft.supplier?.id ?? null);
  const [supplierSku, setSupplierSku] = useState(draft.supplierSku);
  const [price, setPrice] = useState(draft.price);
  const [leadTime, setLeadTime] = useState(draft.leadTime);
  const [preferred, setPreferred] = useState(draft.preferred);
  const [error, setError] = useState<unknown>(null);

  /* The finder shows a whole record; a supplier carried back from a detour is only an id. */
  const supplier = useQuery({
    queryKey: ['parties', 'one', supplierId],
    queryFn: () => api.parties.read(supplierId!),
    enabled: Boolean(supplierId),
  });

  const save = useMutation({
    mutationFn: () =>
      api.parties.linkSupplierProduct({
        supplier_id: supplierId,
        product_id: product.id,
        supplier_sku: supplierSku || null,
        last_price: price || null,
        lead_time_days: leadTime ? Number(leadTime) : null,
        is_preferred: preferred,
      }),
    onSuccess: (link) => {
      void client.invalidateQueries({ queryKey: ['product-suppliers', product.id] });
      toast.show(
        'success',
        `${link.supplier_party_name ?? 'Supplier'} ${draft.linkId ? 'updated' : 'linked'}.`,
      );
      onClose();
    },
    onError: setError,
  });

  const addSupplier = (typed: string) =>
    startDetour<LinkDraft>({
      kind: 'supplier',
      slot: 'product-supplier',
      from: product.name,
      name: typed,
      origin: `/products?open=${product.id}&view=suppliers`,
      state: {
        productId: product.id,
        linkId: draft.linkId,
        supplier: null,
        supplierSku,
        price,
        leadTime,
        preferred,
      },
    });

  return (
    <Dialog
      title={draft.linkId ? 'Edit supplier link' : 'Link supplier'}
      size="md"
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            busy={save.isPending}
            disabled={!supplierId}
            onClick={() => save.mutate()}
          >
            {draft.linkId ? 'Save' : 'Link supplier'}
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {error ? <Alert tone="error">{describe(error).message}</Alert> : null}
        {draft.linkId ? (
          <Field label="Supplier">
            {() => <div className="finder__chosen">{draft.supplier?.name}</div>}
          </Field>
        ) : supplierId && supplier.isPending ? (
          <Skeleton rows={1} height={36} />
        ) : (
          <PartyFinder
            label="Supplier"
            kind="supplier"
            selected={supplierId ? (supplier.data ?? null) : null}
            onSelect={(party) => setSupplierId(party?.id ?? null)}
            onCreate={addSupplier}
            autoFocus={!supplierId}
            error={fieldError(error, 'supplier_id')}
          />
        )}
        <div className="form-grid form-grid--two">
          <Field label="Their price" optional error={fieldError(error, 'last_price')}>
            {(id) => (
              <TextInput
                id={id}
                numeric
                value={price}
                placeholder="0.00"
                onChange={(event) => setPrice(event.target.value)}
              />
            )}
          </Field>
          <Field label="Lead time (days)" optional>
            {(id) => (
              <TextInput
                id={id}
                numeric
                value={leadTime}
                onChange={(event) => setLeadTime(event.target.value.replace(/\D/g, ''))}
              />
            )}
          </Field>
          <Field label="Their item code" optional>
            {(id) => (
              <TextInput
                id={id}
                value={supplierSku}
                onChange={(event) => setSupplierSku(event.target.value)}
              />
            )}
          </Field>
          <div style={{ alignSelf: 'end', paddingBottom: 'var(--space-2)' }}>
            <Checkbox label="Preferred supplier" checked={preferred} onChange={setPreferred} />
          </div>
        </div>
      </div>
    </Dialog>
  );
}

/* ================================================================= barcodes */

function Barcodes({ product, canManage }: { product: Product; canManage: boolean }) {
  const client = useQueryClient();
  const toast = useToast();
  const [value, setValue] = useState('');
  const [kind, setKind] = useState('ean_13');

  const refresh = () => {
    void client.invalidateQueries({ queryKey: ['products'] });
  };

  const add = useMutation({
    mutationFn: () => api.catalogue.addBarcode(product.id, { value: value.trim(), kind }),
    onSuccess: () => {
      setValue('');
      refresh();
      toast.show('success', 'Barcode added.');
    },
  });

  const remove = useMutation({
    mutationFn: (barcodeId: string) => api.catalogue.removeBarcode(barcodeId),
    onSuccess: () => {
      refresh();
      toast.show('success', 'Barcode removed.');
    },
    onError: (error) => toast.show('error', describe(error).message),
  });

  return (
    <div className="stack gap-4">
      {add.isError ? <Alert tone="error">{describe(add.error).message}</Alert> : null}

      {product.barcodes.length === 0 ? (
        <EmptyState
          title="No barcode recorded"
        />
      ) : (
        <div className="table-frame" style={{ border: '1px solid var(--colour-border-default)' }}>
          <table className="table table--compact">
            <thead>
              <tr>
                <th>Value</th>
                <th style={{ width: '22%' }}>Symbology</th>
                <th style={{ width: '16%' }}>Standing</th>
                {canManage ? <th style={{ width: '14%' }} /> : null}
              </tr>
            </thead>
            <tbody>
              {product.barcodes.map((code) => (
                <tr key={code.id}>
                  <td className="numeric" style={{ textAlign: 'left' }}>
                    {code.value}
                  </td>
                  <td className="muted">{code.kind.replace('_', '-').toUpperCase()}</td>
                  <td>
                    {code.is_primary ? (
                      <StatusChip tone="accent">Primary</StatusChip>
                    ) : (
                      <span className="muted">Additional</span>
                    )}
                  </td>
                  {canManage ? (
                    <td className="table__actions">
                      <Button
                        tone="plain"
                        size="compact"
                        busy={remove.isPending && remove.variables === code.id}
                        onClick={() => remove.mutate(code.id)}
                      >
                        Remove
                      </Button>
                    </td>
                  ) : null}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {canManage ? (
        <fieldset className="fieldset">
          <legend className="fieldset__legend">Add a barcode</legend>
          <div className="form-grid form-grid--two">
            <Field
              label="Barcode"
              hint="Checked against its symbology before it is accepted."
              error={fieldError(add.error, 'value')}
            >
              {(id, describedBy) => (
                <TextInput
                  id={id}
                  aria-describedby={describedBy}
                  numeric
                  value={value}
                  spellCheck={false}
                  onChange={(event) => setValue(event.target.value)}
                />
              )}
            </Field>
            <Field label="Symbology">
              {(id) => (
                <Select id={id} value={kind} onChange={(event) => setKind(event.target.value)}>
                  {SYMBOLOGIES.map(([code, label]) => (
                    <option key={code} value={code}>
                      {label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          </div>
          <div className="row row--end">
            <Button
              tone="secondary"
              size="compact"
              busy={add.isPending}
              disabled={!value.trim()}
              onClick={() => add.mutate()}
            >
              Add barcode
            </Button>
          </div>
        </fieldset>
      ) : null}
    </div>
  );
}
