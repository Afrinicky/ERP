/**
 * The product catalogue.
 *
 * Classification governs what a product may do: only a stocked item carries a balance,
 * and only a stocked item may be tracked by batch or serial, per PRD 6.1.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { Category, Product, Unit } from '@/api/types';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Dialog,
  Disclosure,
  EmptyState,
  Field,
  SearchField,
  Select,
  Skeleton,
  StatusChip,
  TextArea,
  TextInput,
  useToast,
} from '@/components/primitives';
import { useSettled } from '@/components/finders';
import { ContextBar, PageHeading, WorkSurface } from '@/components/shell';
import { describe, fieldError } from '@/lib/errors';
import { money } from '@/lib/format';
import { useCurrency, useSession } from '@/lib/session';
import { ResumeBar, useAutosave } from '@/lib/autosave';
import { useDetourTarget, useResume } from '@/lib/detour';
import { useInstruction } from '@/lib/view';

import { Classification } from './Classification';
import {
  CLASS_HINT,
  CLASS_LABEL,
  CLASS_TONE,
  ProductRecord,
  type LinkDraft,
  type RecordView,
  TRACKING_LABEL,
} from './ProductRecord';

export function Products() {
  const { can } = useSession();
  const navigate = useNavigate();
  const currency = useCurrency();

  const [term, setTerm] = useState('');
  const [categoryId, setCategoryId] = useState('');
  const [itemClass, setItemClass] = useState('');
  const [includeInactive, setIncludeInactive] = useState(false);
  const [offset, setOffset] = useState(0);
  const [creating, setCreating] = useState(false);
  const [classifying, setClassifying] = useState(false);
  const [selected, setSelected] = useState<Product | null>(null);
  /* ?new=product arrives from the workbench: open the form straight away. */
  const [asked, forget] = useInstruction('new');
  const mayManage = can('product.manage');
  useEffect(() => {
    if (asked !== 'product') return;
    forget();
    if (mayManage) setCreating(true);
  }, [asked, forget, mayManage]);
  const [opening, forgetOpening] = useInstruction('open');
  const [openView, forgetOpenView] = useInstruction('view');
  const [recordView, setRecordView] = useState<RecordView | undefined>(undefined);
  useEffect(() => {
    if (!opening) return;
    forgetOpening();
    setRecordView((openView as RecordView | null) ?? undefined);
    if (openView) forgetOpenView();
    void api.catalogue.read(opening).then(setSelected, () => undefined);
  }, [opening, forgetOpening, openView, forgetOpenView]);

  /* Sent here from another form to add a product; saving goes back to it. */
  const detour = useDetourTarget('product');

  /* Back from adding a supplier while linking one: reopen the link as it was left. */
  const [linking, setLinking] = useState<LinkDraft | null>(null);
  useResume<LinkDraft>((state, slot, created) => {
    if (slot !== 'product-supplier') return;
    setLinking({
      ...state,
      supplier: created ? { id: created.id, name: created.name } : state.supplier,
    });
    setRecordView('suppliers');
  });
  const limit = 50;

  const units = useQuery({ queryKey: ['units'], queryFn: () => api.catalogue.units() });
  const categories = useQuery({
    queryKey: ['categories'],
    queryFn: () => api.catalogue.categories(),
  });

  const products = useQuery({
    queryKey: ['products', term, categoryId, itemClass, includeInactive, offset],
    queryFn: () =>
      api.catalogue.search({
        term: term || undefined,
        category_id: categoryId || undefined,
        item_class: itemClass || undefined,
        include_inactive: includeInactive,
        offset,
        limit,
      }),
  });

  const unitName = useMemo(() => {
    const index = new Map((units.data ?? []).map((unit) => [unit.id, unit.code]));
    return (id: string | null) => (id ? (index.get(id) ?? '—') : '—');
  }, [units.data]);

  const categoryName = useMemo(() => {
    const index = new Map((categories.data ?? []).map((item) => [item.id, item.name]));
    return (id: string | null) => (id ? (index.get(id) ?? '—') : '—');
  }, [categories.data]);

  const total = products.data?.total ?? 0;
  const shown = products.data?.items.length ?? 0;

  return (
    <>
      <ContextBar
        trail={['Products']}
        actions={
          can('product.manage') ? (
            <>
              <Button tone="plain" size="compact" onClick={() => setClassifying(true)}>
                Categories and units
              </Button>
              <Button tone="primary" size="compact" onClick={() => setCreating(true)}>
                Add product
              </Button>
            </>
          ) : null
        }
      />
      <WorkSurface>
        <PageHeading title="Products" />

        <Card>
          <div className="form-grid">
            <Field label="Search">
              {() => (
                <SearchField
                  label="Search the catalogue"
                  value={term}
                  placeholder="Enter name, SKU or barcode"
                  onChange={(value) => {
                    setTerm(value);
                    setOffset(0);
                  }}
                />
              )}
            </Field>
            <Field label="Category" optional>
              {(id) => (
                <Select
                  id={id}
                  value={categoryId}
                  onChange={(event) => {
                    setCategoryId(event.target.value);
                    setOffset(0);
                  }}
                >
                  <option value="">Every category</option>
                  {(categories.data ?? []).map((category) => (
                    <option key={category.id} value={category.id}>
                      {'— '.repeat(category.depth)}
                      {category.name}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field label="Type" optional>
              {(id) => (
                <Select
                  id={id}
                  value={itemClass}
                  onChange={(event) => {
                    setItemClass(event.target.value);
                    setOffset(0);
                  }}
                >
                  <option value="">All types</option>
                  {Object.entries(CLASS_LABEL).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <div style={{ alignSelf: 'end', paddingBottom: 'var(--space-2)' }}>
              <Checkbox
                label="Show withdrawn"
                checked={includeInactive}
                onChange={(value) => {
                  setIncludeInactive(value);
                  setOffset(0);
                }}
              />
            </div>
          </div>
        </Card>

        <Card
          title={`${total.toLocaleString('en-GB')} ${total === 1 ? 'product' : 'products'}`}
          subtitle={shown > 0 ? `Showing ${offset + 1} to ${offset + shown}` : undefined}
          flush
          actions={
            <>
              <Button
                tone="plain"
                size="compact"
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - limit))}
              >
                Previous
              </Button>
              <Button
                tone="plain"
                size="compact"
                disabled={offset + limit >= total}
                onClick={() => setOffset(offset + limit)}
              >
                Next
              </Button>
            </>
          }
        >
          {products.isLoading ? (
            <div style={{ padding: 'var(--space-5)' }}>
              <Skeleton rows={6} height={16} />
            </div>
          ) : shown > 0 ? (
            <div className="table-frame">
              <table className="table">
                <thead>
                  <tr>
                    <th style={{ width: '14%' }}>SKU</th>
                    <th>Name</th>
                    <th style={{ width: '14%' }}>Type</th>
                    <th style={{ width: '12%' }}>Category</th>
                    <th style={{ width: '8%' }}>Unit</th>
                    <th style={{ width: '10%' }}>Tracking</th>
                    <th style={{ width: '12%' }} className="numeric">
                      List price
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {products.data!.items.map((product) => (
                    <tr
                      key={product.id}
                      onClick={() => setSelected(product)}
                      style={{ cursor: 'pointer' }}
                    >
                      <td className="numeric" style={{ textAlign: 'left' }}>
                        {product.sku}
                      </td>
                      <td className="table__cell--wrap">
                        {product.name}
                        {product.is_variant_parent ? (
                          <span className="caption"> · variant parent</span>
                        ) : null}
                        {!product.is_active ? (
                          <span className="caption"> · withdrawn</span>
                        ) : null}
                      </td>
                      <td>
                        <StatusChip tone={CLASS_TONE[product.item_class]}>
                          {CLASS_LABEL[product.item_class]}
                        </StatusChip>
                      </td>
                      <td className="muted">{categoryName(product.category_fk)}</td>
                      <td className="muted">{unitName(product.stock_unit_fk)}</td>
                      <td className="muted">
                        {TRACKING_LABEL[product.tracking_policy]}
                        {product.requires_expiry ? ' · expiry' : ''}
                      </td>
                      <td className="numeric">{money(product.list_price, currency)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState
              title={term ? 'No matches' : 'No products yet'}
              action={
                can('product.manage') && !term ? (
                  <Button tone="primary" onClick={() => setCreating(true)}>
                    Add product
                  </Button>
                ) : undefined
              }
            />
          )}
        </Card>

        {creating ? (
          <ProductDialog
            units={units.data ?? []}
            categories={categories.data ?? []}
            initialName={detour?.record.name}
            initialClass={detour?.record.preset.item_class as Product['item_class'] | undefined}
            onClose={() => {
              setCreating(false);
              detour?.back();
            }}
            onSaved={(product) => {
              setCreating(false);
              if (detour) detour.finish({ id: product.id, name: product.name });
            }}
          />
        ) : null}

        {selected ? (
          <ProductRecord
            product={selected}
            units={units.data ?? []}
            categories={categories.data ?? []}
            initialView={recordView}
            linking={linking}
            onLinked={() => setLinking(null)}
            onClose={() => {
              setSelected(null);
              setLinking(null);
              setRecordView(undefined);
            }}
            onAddStock={(product) => {
              setSelected(null);
              navigate(`/inventory?record=${encodeURIComponent(product.sku)}`);
            }}
          />
        ) : null}

        {classifying ? <Classification onClose={() => setClassifying(false)} /> : null}
      </WorkSurface>
    </>
  );
}

function ProductDialog({
  units,
  categories,
  initialName,
  initialClass,
  onClose,
  onSaved,
}: {
  units: Unit[];
  categories: Category[];
  initialName?: string;
  initialClass?: Product['item_class'];
  onClose: () => void;
  onSaved?: (product: Product) => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const each = units.find((unit) => unit.code === 'ea') ?? units[0];

  const [name, setName] = useState(initialName ?? '');
  const [categoryId, setCategoryId] = useState('');
  /*
   * The SKU is the next one from the business's series, built from the name, until it
   * is typed over. Nothing is taken until the product is saved, so the service hands
   * out the SKU itself and the one shown here is only what it would be now.
   */
  const [typedSku, setTypedSku] = useState<string | null>(null);
  const automatic = typedSku === null;
  const settledName = useSettled(name.trim());
  const nextSku = useQuery({
    queryKey: ['products', 'next-sku', settledName, categoryId],
    queryFn: () => api.catalogue.nextSku(settledName, categoryId),
    enabled: automatic && settledName.length > 0,
    placeholderData: (previous) => previous,
  });
  const sku = automatic ? (name.trim() ? (nextSku.data?.sku ?? '') : '') : typedSku;
  const [itemClass, setItemClass] = useState<Product['item_class']>(initialClass ?? 'stocked');
  /* The units may still be loading when the form opens: fall back to the default once they arrive. */
  const [chosenUnit, setStockUnit] = useState('');
  const stockUnit = chosenUnit || each?.id || '';
  const [manufacturer, setManufacturer] = useState('');
  const [modelCode, setModelCode] = useState('');
  const [description, setDescription] = useState('');
  const [listPrice, setListPrice] = useState('');
  const [tracking, setTracking] = useState('none');
  const [requiresExpiry, setRequiresExpiry] = useState(false);
  const [barcode, setBarcode] = useState('');
  const [barcodeKind, setBarcodeKind] = useState('ean_13');
  const [error, setError] = useState<unknown>(null);

  /* Everything typed, kept by auto-save and put back on continuing. */
  const typed = {
    name, categoryId, typedSku, itemClass, chosenUnit, manufacturer, modelCode, description,
    listPrice, tracking, requiresExpiry, barcode, barcodeKind,
  };
  type Typed = typeof typed;
  const baseline = useRef(JSON.stringify(typed));
  const unchanged = useCallback((state: Typed) => JSON.stringify(state) === baseline.current, []);
  const autosave = useAutosave<Typed>({
    name: 'product:new',
    value: typed,
    blank: unchanged,
    restore: (state) => {
      setName(state.name);
      setCategoryId(state.categoryId);
      setTypedSku(state.typedSku);
      setItemClass(state.itemClass);
      setStockUnit(state.chosenUnit);
      setManufacturer(state.manufacturer);
      setModelCode(state.modelCode);
      setDescription(state.description);
      setListPrice(state.listPrice);
      setTracking(state.tracking);
      setRequiresExpiry(state.requiresExpiry);
      setBarcode(state.barcode);
      setBarcodeKind(state.barcodeKind);
    },
    skip: Boolean(initialName),
  });

  const holdsStock = itemClass === 'stocked';

  const create = useMutation({
    mutationFn: () =>
      api.catalogue.create({
        sku: automatic ? null : typedSku,
        name,
        item_class: itemClass,
        stock_unit_id: stockUnit,
        category_id: categoryId || null,
        manufacturer: manufacturer || null,
        model_code: modelCode || null,
        description: description || null,
        list_price: listPrice || null,
        tracking_policy: holdsStock ? tracking : 'none',
        requires_expiry: holdsStock && requiresExpiry,
        barcodes: barcode ? [{ value: barcode, kind: barcodeKind }] : [],
      }),
    onSuccess: (product) => {
      void client.invalidateQueries({ queryKey: ['products'] });
      toast.show('success', `${product.name} added as ${product.sku}.`);
      autosave.clear();
      if (onSaved) onSaved(product);
      else onClose();
    },
    onError: setError,
  });

  const folded = Boolean(fieldError(error, 'barcode'));
  const ready =
    (automatic || sku.trim().length >= 3) && name.trim().length > 0 && Boolean(stockUnit);

  return (
    <Dialog
      title="New product"
      size="lg"
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            busy={create.isPending}
            disabled={!ready}
            onClick={() => create.mutate()}
          >
            Add product
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        <ResumeBar autosave={autosave} />
        {error ? <Alert tone="error">{describe(error).message}</Alert> : null}

        <div className="form-grid form-grid--two">
          <Field label="Name" required full error={fieldError(error, 'name')}>
            {(id) => (
              <TextInput
                id={id}
                value={name}
                onChange={(event) => setName(event.target.value)}
                autoFocus
              />
            )}
          </Field>
          <Field
            label="SKU"
            required
            hint="3 to 40 characters"
            error={fieldError(error, 'sku')}
          >
            {(id, describedBy) => (
              <div className="input-group">
                <TextInput
                  id={id}
                  aria-describedby={describedBy}
                  value={sku}
                  onChange={(event) => setTypedSku(event.target.value.toUpperCase())}
                  spellCheck={false}
                  autoComplete="off"
                />
                {automatic ? (
                  <span className="input-group__affix input-group__affix--trailing">
                    Automatic
                  </span>
                ) : (
                  <button
                    type="button"
                    className="input-group__affix input-group__affix--trailing input-group__affix--action"
                    onClick={() => setTypedSku(null)}
                  >
                    Use automatic
                  </button>
                )}
              </div>
            )}
          </Field>
          <Field label="List price" optional>
            {(id) => (
              <TextInput
                id={id}
                numeric
                value={listPrice}
                onChange={(event) => setListPrice(event.target.value)}
                placeholder="0.00"
              />
            )}
          </Field>
          <Field
            label="Type"
            required
            hint={CLASS_HINT[itemClass]}
            error={fieldError(error, 'item_class')}
          >
            {(id, describedBy) => (
              <Select
                id={id}
                aria-describedby={describedBy}
                value={itemClass}
                onChange={(event) =>
                  setItemClass(event.target.value as Product['item_class'])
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
          <Field label="Unit" required>
            {(id) => (
              <Select
                id={id}
                value={stockUnit}
                onChange={(event) => setStockUnit(event.target.value)}
              >
                {units.map((unit) => (
                  <option key={unit.id} value={unit.id}>
                    {unit.name} ({unit.code})
                  </option>
                ))}
              </Select>
            )}
          </Field>
        </div>

        <Disclosure summary="More details" open={folded || undefined}>
          <div className="stack gap-4">
            <div className="form-grid form-grid--two">
              <Field label="Category" optional>
                {(id) => (
                  <Select
                    id={id}
                    value={categoryId}
                    onChange={(event) => setCategoryId(event.target.value)}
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
              <Field label="Manufacturer" optional>
                {(id) => (
                  <TextInput
                    id={id}
                    value={manufacturer}
                    onChange={(event) => setManufacturer(event.target.value)}
                  />
                )}
              </Field>
              <Field label="Model" optional>
                {(id) => (
                  <TextInput
                    id={id}
                    value={modelCode}
                    onChange={(event) => setModelCode(event.target.value)}
                  />
                )}
              </Field>
              <Field
                label="Barcode"
                optional
                error={fieldError(error, 'barcode')}
              >
                {(id) => (
                  <TextInput
                    id={id}
                    numeric
                    value={barcode}
                    onChange={(event) => setBarcode(event.target.value)}
                    spellCheck={false}
                  />
                )}
              </Field>
              <Field label="Barcode type">
                {(id) => (
                  <Select
                    id={id}
                    value={barcodeKind}
                    onChange={(event) => setBarcodeKind(event.target.value)}
                  >
                    {[
                      ['ean_13', 'EAN-13'],
                      ['ean_8', 'EAN-8'],
                      ['upc_a', 'UPC-A'],
                      ['itf_14', 'ITF-14'],
                      ['code_128', 'CODE-128'],
                      ['code_39', 'CODE-39'],
                      ['internal', 'Internal'],
                    ].map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </Select>
                )}
              </Field>
              <Field label="Description" optional full>
                {(id) => (
                  <TextArea
                    id={id}
                    rows={2}
                    value={description}
                    onChange={(event) => setDescription(event.target.value)}
                  />
                )}
              </Field>
            </div>
            {holdsStock ? (
              <fieldset className="fieldset">
                <legend className="fieldset__legend">Stock handling</legend>
                <div className="form-grid form-grid--two">
                  <Field label="Tracking" hint="Batch or serial numbers">
                    {(id, describedBy) => (
                      <Select
                        id={id}
                        aria-describedby={describedBy}
                        value={tracking}
                        onChange={(event) => setTracking(event.target.value)}
                      >
                        {Object.entries(TRACKING_LABEL).map(([value, label]) => (
                          <option key={value} value={value}>
                            {label}
                          </option>
                        ))}
                      </Select>
                    )}
                  </Field>
                  <div style={{ alignSelf: 'end', paddingBottom: 'var(--space-2)' }}>
                    <Checkbox
                      label="Has an expiry date"
                      checked={requiresExpiry}
                      onChange={setRequiresExpiry}
                    />
                  </div>
                </div>
              </fieldset>
            ) : null}
          </div>
        </Disclosure>
      </div>
    </Dialog>
  );
}
