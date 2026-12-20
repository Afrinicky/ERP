/**
 * Categories and units: the two lists every product is described against.
 *
 * Both were creatable through the service and through an import, and nowhere in the
 * interface, so a catalogue built by hand was stuck with whatever the installation
 * was seeded with. A category governs margin policy and tax defaults, and a unit
 * governs how stock is counted, so neither is cosmetic.
 */

import { forwardRef, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { Category, Unit } from '@/api/types';
import {
  Alert,
  Button,
  Dialog,
  EmptyState,
  Field,
  RowMenu,
  Select,
  Skeleton,
  StatusChip,
  Tabs,
  TextInput,
  useToast,
} from '@/components/primitives';
import { useSettled } from '@/components/finders';
import { usePurge } from '@/components/purge';
import { describe, fieldError } from '@/lib/errors';
import { useSession } from '@/lib/session';

const UNIT_KINDS: [string, string][] = [
  ['count', 'Count'],
  ['mass', 'Mass'],
  ['volume', 'Volume'],
  ['length', 'Length'],
  ['area', 'Area'],
  ['time', 'Time'],
];

/** A code suggested from a name, so the operator need not invent one. */
function codeFrom(name: string, length: number): string {
  return name
    .toUpperCase()
    .replace(/[^A-Z0-9]+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, length);
}

type Purge = ReturnType<typeof usePurge>;

export function Classification({ onClose }: { onClose: () => void }) {
  const [view, setView] = useState<'categories' | 'units'>('categories');
  const purge = usePurge();
  // One modal at a time: the confirmation takes this one's place, and gives it back.
  if (purge.dialog) return <>{purge.dialog}</>;
  return (
    <Dialog title="Categories and units" size="lg" onClose={onClose}>
      <div className="stack gap-5">
        <Tabs
          items={[
            { id: 'categories' as const, label: 'Categories' },
            { id: 'units' as const, label: 'Units of measure' },
          ]}
          active={view}
          onChange={setView}
        />
        {view === 'categories' ? <Categories purge={purge} /> : <Units purge={purge} />}
      </div>
    </Dialog>
  );
}

function Categories({ purge }: { purge: Purge }) {
  const client = useQueryClient();
  const toast = useToast();
  const { can } = useSession();
  const canManage = can('product.manage');
  const [editing, setEditing] = useState<Category | null>(null);
  const form = useRef<HTMLFieldSetElement>(null);

  const categories = useQuery({
    queryKey: ['categories', 'all'],
    queryFn: () => api.catalogue.categories(true),
  });
  const list = categories.data ?? [];

  const standing = useMutation({
    mutationFn: ({ category, active }: { category: Category; active: boolean }) =>
      api.catalogue.amendCategory(category.id, { is_active: active }),
    onSuccess: (next: Category) => {
      void client.invalidateQueries({ queryKey: ['categories'] });
      toast.show('success', next.is_active ? `${next.name} restored.` : `${next.name} withdrawn.`);
    },
    onError: (error) => toast.show('error', describe(error).message),
  });

  const edit = (category: Category) => {
    setEditing(category);
    window.setTimeout(() => form.current?.scrollIntoView({ block: 'nearest' }), 0);
  };

  return (
    <div className="stack gap-4">
      {categories.isPending ? (
        <Skeleton rows={4} />
      ) : list.length === 0 ? (
        <EmptyState title="No categories yet" />
      ) : (
        <div className="table-frame" style={{ border: '1px solid var(--colour-border-default)' }}>
          <table className="table table--compact">
            <thead>
              <tr>
                <th>Category</th>
                <th style={{ width: '24%' }}>Code</th>
                <th style={{ width: '18%' }}>Standing</th>
                <th style={{ width: '6%' }} />
              </tr>
            </thead>
            <tbody>
              {list.map((category) => (
                <tr
                  key={category.id}
                  className={editing?.id === category.id ? 'table__row--on' : undefined}
                >
                  <td>
                    {'— '.repeat(category.depth)}
                    {category.name}
                  </td>
                  <td className="numeric" style={{ textAlign: 'left' }}>
                    {category.code.toUpperCase()}
                  </td>
                  <td>
                    {category.is_active ? (
                      <StatusChip tone="ok">In use</StatusChip>
                    ) : (
                      <StatusChip tone="neutral">Withdrawn</StatusChip>
                    )}
                  </td>
                  <td className="table__actions">
                    <RowMenu
                      label={`More for ${category.name}`}
                      items={[
                        canManage && { label: 'Edit', onSelect: () => edit(category) },
                        canManage &&
                          (category.is_active
                            ? {
                                label: 'Withdraw',
                                onSelect: () => standing.mutate({ category, active: false }),
                              }
                            : {
                                label: 'Restore',
                                onSelect: () => standing.mutate({ category, active: true }),
                              }),
                        purge.item('category', category.id),
                      ]}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {canManage ? (
        <CategoryForm
          key={editing?.id ?? 'new'}
          ref={form}
          category={editing}
          categories={list}
          onDone={() => setEditing(null)}
        />
      ) : null}
    </div>
  );
}

/**
 * Adding a category, or amending one. The code is made from the name, as a product's SKU
 * is, until it is typed over; nothing is taken until the category is saved.
 */
const CategoryForm = forwardRef<
  HTMLFieldSetElement,
  { category: Category | null; categories: Category[]; onDone: () => void }
>(function CategoryForm({ category, categories, onDone }, ref) {
  const client = useQueryClient();
  const toast = useToast();
  const editing = category !== null;
  const [name, setName] = useState(category?.name ?? '');
  const [typedCode, setTypedCode] = useState<string | null>(
    category ? category.code.toUpperCase() : null,
  );
  const automatic = typedCode === null;
  const settledName = useSettled(name.trim());
  const next = useQuery({
    queryKey: ['categories', 'next-code', settledName, category?.id ?? null],
    queryFn: () => api.catalogue.nextCategoryCode(settledName, category?.id),
    enabled: automatic && settledName.length > 0,
    placeholderData: (previous) => previous,
  });
  const code = automatic
    ? name.trim()
      ? (next.data?.code ?? '').toUpperCase()
      : ''
    : typedCode;
  const [parentId, setParentId] = useState(category?.parent_fk ?? '');

  /* A category cannot be placed within itself or anything beneath it. */
  const parents = categories.filter(
    (item) =>
      !category || (item.id !== category.id && !item.path.startsWith(`${category.path}/`)),
  );

  const save = useMutation({
    mutationFn: () => {
      const fields = {
        name: name.trim(),
        code: automatic ? '' : typedCode.trim(),
        parent_id: parentId || null,
      };
      return category
        ? api.catalogue.amendCategory(category.id, fields)
        : api.catalogue.createCategory(fields);
    },
    onSuccess: (saved: Category) => {
      void client.invalidateQueries({ queryKey: ['categories'] });
      void client.invalidateQueries({ queryKey: ['products'] });
      toast.show('success', editing ? `${saved.name} updated.` : `${saved.name} added.`);
      if (editing) {
        onDone();
      } else {
        setName('');
        setTypedCode(null);
      }
    },
  });

  return (
    <fieldset className="fieldset" ref={ref}>
      <legend className="fieldset__legend">
        {category ? `Edit ${category.name}` : 'Add a category'}
      </legend>
      {save.isError ? <Alert tone="error">{describe(save.error).message}</Alert> : null}
      <div className="form-grid">
        <Field label="Name" required error={fieldError(save.error, 'name')}>
          {(id) => (
            <TextInput id={id} value={name} onChange={(event) => setName(event.target.value)} />
          )}
        </Field>
        <Field
          label="Code"
          required
          hint="3 to 40 characters"
          error={fieldError(save.error, 'code')}
        >
          {(id, describedBy) => (
            <div className="input-group">
              <TextInput
                id={id}
                aria-describedby={describedBy}
                value={code}
                spellCheck={false}
                autoComplete="off"
                onChange={(event) => setTypedCode(event.target.value.toUpperCase())}
              />
              {automatic ? (
                <span className="input-group__affix input-group__affix--trailing">
                  Automatic
                </span>
              ) : (
                <button
                  type="button"
                  className="input-group__affix input-group__affix--trailing input-group__affix--action"
                  onClick={() => setTypedCode(null)}
                >
                  Use automatic
                </button>
              )}
            </div>
          )}
        </Field>
        <Field label="Within" optional error={fieldError(save.error, 'parent_id')}>
          {(id) => (
            <Select id={id} value={parentId} onChange={(event) => setParentId(event.target.value)}>
              <option value="">Top level</option>
              {parents.map((item) => (
                <option key={item.id} value={item.id}>
                  {'— '.repeat(item.depth)}
                  {item.name}
                </option>
              ))}
            </Select>
          )}
        </Field>
      </div>
      <div className="row gap-2 row--end">
        {editing ? (
          <Button tone="plain" size="compact" onClick={onDone}>
            Cancel
          </Button>
        ) : null}
        <Button
          tone={editing ? 'primary' : 'secondary'}
          size="compact"
          busy={save.isPending}
          disabled={name.trim().length === 0 || (!automatic && typedCode.trim().length === 0)}
          onClick={() => save.mutate()}
        >
          {editing ? 'Save changes' : 'Add category'}
        </Button>
      </div>
    </fieldset>
  );
});

function Units({ purge }: { purge: Purge }) {
  const client = useQueryClient();
  const toast = useToast();
  const { can } = useSession();
  const canManage = can('product.manage');
  const [editing, setEditing] = useState<Unit | null>(null);
  const [name, setName] = useState('');
  const [code, setCode] = useState('');
  const [kind, setKind] = useState('count');
  const [baseCode, setBaseCode] = useState('');
  const [factor, setFactor] = useState('1');
  const [places, setPlaces] = useState('0');

  const units = useQuery({ queryKey: ['units', 'all'], queryFn: () => api.catalogue.units(true) });

  const standing = useMutation({
    mutationFn: ({ unit, active }: { unit: Unit; active: boolean }) =>
      api.catalogue.amendUnit(unit.id, { is_active: active }),
    onSuccess: (next: Unit) => {
      void client.invalidateQueries({ queryKey: ['units'] });
      toast.show('success', next.is_active ? `${next.name} restored.` : `${next.name} withdrawn.`);
    },
    onError: (error) => toast.show('error', describe(error).message),
  });

  const create = useMutation({
    mutationFn: () =>
      api.catalogue.createUnit({
        code: (code.trim() || codeFrom(name, 16)).toLowerCase(),
        name: name.trim(),
        kind,
        base_code: baseCode || null,
        factor: factor || '1',
        decimal_places: Number(places || '0'),
      }),
    onSuccess: (created: Unit) => {
      void client.invalidateQueries({ queryKey: ['units'] });
      toast.show('success', `${created.name} added.`);
      setName('');
      setCode('');
      setBaseCode('');
      setFactor('1');
    },
  });

  const sameKind = (units.data ?? []).filter(
    (unit) => unit.is_active && unit.kind === kind && unit.factor === '1',
  );

  return (
    <div className="stack gap-4">
      {create.isError ? <Alert tone="error">{describe(create.error).message}</Alert> : null}

      {units.isPending ? (
        <Skeleton rows={4} />
      ) : (
        <div className="table-frame" style={{ border: '1px solid var(--colour-border-default)' }}>
          <table className="table table--compact">
            <thead>
              <tr>
                <th>Unit</th>
                <th style={{ width: '14%' }}>Code</th>
                <th style={{ width: '16%' }}>Measures</th>
                <th className="numeric" style={{ width: '16%' }}>
                  Per base unit
                </th>
                <th className="numeric" style={{ width: '14%' }}>
                  Decimals
                </th>
                <th style={{ width: '6%' }} />
              </tr>
            </thead>
            <tbody>
              {(units.data ?? []).map((unit) => (
                <tr
                  key={unit.id}
                  className={editing?.id === unit.id ? 'table__row--on' : undefined}
                >
                  <td>
                    {unit.name}
                    {unit.is_system || !unit.is_active ? (
                      <span className="cell-note">
                        {[unit.is_system ? 'Built in' : null, unit.is_active ? null : 'Withdrawn']
                          .filter(Boolean)
                          .join(' · ')}
                      </span>
                    ) : null}
                  </td>
                  <td className="numeric" style={{ textAlign: 'left' }}>
                    {unit.code}
                  </td>
                  <td className="muted">{unit.kind}</td>
                  <td className="numeric">{unit.factor}</td>
                  <td className="numeric">{unit.decimal_places}</td>
                  <td className="table__actions">
                    <RowMenu
                      label={`More for ${unit.name}`}
                      items={[
                        canManage && { label: 'Edit', onSelect: () => setEditing(unit) },
                        canManage &&
                          (unit.is_active
                            ? {
                                label: 'Withdraw',
                                onSelect: () => standing.mutate({ unit, active: false }),
                              }
                            : {
                                label: 'Restore',
                                onSelect: () => standing.mutate({ unit, active: true }),
                              }),
                        unit.is_system ? null : purge.item('unit', unit.id),
                      ]}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {editing ? (
        <UnitForm key={editing.id} unit={editing} onDone={() => setEditing(null)} />
      ) : canManage ? (
        <fieldset className="fieldset">
          <legend className="fieldset__legend">Add a unit</legend>
          <div className="form-grid">
            <Field label="Name" required error={fieldError(create.error, 'name')}>
              {(id) => (
                <TextInput
                  id={id}
                  value={name}
                  placeholder="Carton"
                  onChange={(event) => setName(event.target.value)}
                />
              )}
            </Field>
            <Field
              label="Code"
              optional
              hint="Two characters or more. Taken from the name if left blank."
              error={fieldError(create.error, 'code')}
            >
              {(id, describedBy) => (
                <TextInput
                  id={id}
                  aria-describedby={describedBy}
                  value={code}
                  spellCheck={false}
                  placeholder={codeFrom(name, 16).toLowerCase() || 'ctn'}
                  onChange={(event) => setCode(event.target.value)}
                />
              )}
            </Field>
            <Field label="Measures">
              {(id) => (
                <Select id={id} value={kind} onChange={(event) => setKind(event.target.value)}>
                  {UNIT_KINDS.map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field
              label="Base unit"
              optional
              hint="Leave blank where this is itself a base unit."
            >
              {(id, describedBy) => (
                <Select
                  id={id}
                  aria-describedby={describedBy}
                  value={baseCode}
                  onChange={(event) => setBaseCode(event.target.value)}
                >
                  <option value="">This is a base unit</option>
                  {sameKind.map((unit) => (
                    <option key={unit.id} value={unit.code}>
                      {unit.name} ({unit.code})
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field
              label="How many base units"
              hint="A carton of twenty-four boxes is 24."
              error={fieldError(create.error, 'factor')}
            >
              {(id, describedBy) => (
                <TextInput
                  id={id}
                  aria-describedby={describedBy}
                  numeric
                  value={factor}
                  disabled={!baseCode}
                  onChange={(event) => setFactor(event.target.value)}
                />
              )}
            </Field>
            <Field label="Decimal places" hint="Zero where a fractional quantity is not meaningful.">
              {(id, describedBy) => (
                <TextInput
                  id={id}
                  aria-describedby={describedBy}
                  numeric
                  value={places}
                  onChange={(event) => setPlaces(event.target.value)}
                />
              )}
            </Field>
          </div>
          <div className="row row--end">
            <Button
              tone="secondary"
              size="compact"
              busy={create.isPending}
              disabled={name.trim().length === 0}
              onClick={() => create.mutate()}
            >
              Add unit
            </Button>
          </div>
        </fieldset>
      ) : null}
    </div>
  );
}

/** Amending a unit: its name and decimal places. What it measures stays as it is. */
function UnitForm({ unit, onDone }: { unit: Unit; onDone: () => void }) {
  const client = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState(unit.name);
  const [plural, setPlural] = useState(unit.plural_name ?? '');
  const [places, setPlaces] = useState(String(unit.decimal_places));
  const save = useMutation({
    mutationFn: () =>
      api.catalogue.amendUnit(unit.id, {
        name: name.trim(),
        plural_name: plural.trim() || null,
        decimal_places: Number(places || '0'),
      }),
    onSuccess: (saved: Unit) => {
      void client.invalidateQueries({ queryKey: ['units'] });
      toast.show('success', `${saved.name} updated.`);
      onDone();
    },
  });
  return (
    <fieldset className="fieldset">
      <legend className="fieldset__legend">{`Edit ${unit.name}`}</legend>
      {save.isError ? <Alert tone="error">{describe(save.error).message}</Alert> : null}
      <div className="form-grid">
        <Field label="Name" required error={fieldError(save.error, 'name')}>
          {(id) => (
            <TextInput id={id} value={name} onChange={(event) => setName(event.target.value)} />
          )}
        </Field>
        <Field label="Plural" optional error={fieldError(save.error, 'plural_name')}>
          {(id) => (
            <TextInput
              id={id}
              value={plural}
              onChange={(event) => setPlural(event.target.value)}
            />
          )}
        </Field>
        <Field label="Decimal places" error={fieldError(save.error, 'decimal_places')}>
          {(id) => (
            <TextInput
              id={id}
              numeric
              value={places}
              onChange={(event) => setPlaces(event.target.value)}
            />
          )}
        </Field>
      </div>
      <div className="row gap-2 row--end">
        <Button tone="plain" size="compact" onClick={onDone}>
          Cancel
        </Button>
        <Button
          tone="primary"
          size="compact"
          busy={save.isPending}
          disabled={name.trim().length === 0}
          onClick={() => save.mutate()}
        >
          Save changes
        </Button>
      </div>
    </fieldset>
  );
}
