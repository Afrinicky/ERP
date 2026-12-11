/**
 * Categories and units: the two lists every product is described against.
 *
 * Both were creatable through the service and through an import, and nowhere in the
 * interface, so a catalogue built by hand was stuck with whatever the installation
 * was seeded with. A category governs margin policy and tax defaults, and a unit
 * governs how stock is counted, so neither is cosmetic.
 */

import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { Category, Unit } from '@/api/types';
import {
  Alert,
  Button,
  Dialog,
  EmptyState,
  Field,
  Select,
  Skeleton,
  StatusChip,
  Tabs,
  TextInput,
  useToast,
} from '@/components/primitives';
import { describe, fieldError } from '@/lib/errors';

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

export function Classification({ onClose }: { onClose: () => void }) {
  const [view, setView] = useState<'categories' | 'units'>('categories');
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
        {view === 'categories' ? <Categories /> : <Units />}
      </div>
    </Dialog>
  );
}

function Categories() {
  const client = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState('');
  const [code, setCode] = useState('');
  const [parentId, setParentId] = useState('');

  const categories = useQuery({
    queryKey: ['categories'],
    queryFn: () => api.catalogue.categories(),
  });

  const create = useMutation({
    mutationFn: () =>
      api.catalogue.createCategory({
        code: (code.trim() || codeFrom(name, 40)).toUpperCase(),
        name: name.trim(),
        parent_id: parentId || null,
      }),
    onSuccess: (created: Category) => {
      void client.invalidateQueries({ queryKey: ['categories'] });
      toast.show('success', `${created.name} added.`);
      setName('');
      setCode('');
    },
  });

  return (
    <div className="stack gap-4">
      {create.isError ? <Alert tone="error">{describe(create.error).message}</Alert> : null}

      {categories.isPending ? (
        <Skeleton rows={4} />
      ) : (categories.data ?? []).length === 0 ? (
        <EmptyState
          title="No category recorded"
          detail="Categories group the catalogue, and a margin policy or a tax default can be set against one."
        />
      ) : (
        <div className="table-frame" style={{ border: '1px solid var(--colour-border-default)' }}>
          <table className="table table--compact">
            <thead>
              <tr>
                <th>Category</th>
                <th style={{ width: '24%' }}>Code</th>
                <th style={{ width: '18%' }}>Standing</th>
              </tr>
            </thead>
            <tbody>
              {(categories.data ?? []).map((category) => (
                <tr key={category.id}>
                  <td>
                    {'— '.repeat(category.depth)}
                    {category.name}
                  </td>
                  <td className="numeric" style={{ textAlign: 'left' }}>
                    {category.code}
                  </td>
                  <td>
                    {category.is_active ? (
                      <StatusChip tone="ok">In use</StatusChip>
                    ) : (
                      <StatusChip tone="neutral">Withdrawn</StatusChip>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <fieldset className="fieldset">
        <legend className="fieldset__legend">Add a category</legend>
        <div className="form-grid">
          <Field label="Name" required error={fieldError(create.error, 'name')}>
            {(id) => (
              <TextInput id={id} value={name} onChange={(event) => setName(event.target.value)} />
            )}
          </Field>
          <Field
            label="Code"
            optional
            hint="Three characters or more. Taken from the name if left blank."
            error={fieldError(create.error, 'code')}
          >
            {(id, describedBy) => (
              <TextInput
                id={id}
                aria-describedby={describedBy}
                value={code}
                spellCheck={false}
                placeholder={codeFrom(name, 40) || 'REAGENTS'}
                onChange={(event) => setCode(event.target.value.toUpperCase())}
              />
            )}
          </Field>
          <Field label="Within" optional hint="Leave blank for a top-level category.">
            {(id) => (
              <Select
                id={id}
                value={parentId}
                onChange={(event) => setParentId(event.target.value)}
              >
                <option value="">Top level</option>
                {(categories.data ?? []).map((category) => (
                  <option key={category.id} value={category.id}>
                    {'— '.repeat(category.depth)}
                    {category.name}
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
            busy={create.isPending}
            disabled={name.trim().length === 0}
            onClick={() => create.mutate()}
          >
            Add category
          </Button>
        </div>
      </fieldset>
    </div>
  );
}

function Units() {
  const client = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState('');
  const [code, setCode] = useState('');
  const [kind, setKind] = useState('count');
  const [baseCode, setBaseCode] = useState('');
  const [factor, setFactor] = useState('1');
  const [places, setPlaces] = useState('0');

  const units = useQuery({ queryKey: ['units'], queryFn: () => api.catalogue.units() });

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

  const sameKind = (units.data ?? []).filter((unit) => unit.kind === kind && unit.factor === '1');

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
              </tr>
            </thead>
            <tbody>
              {(units.data ?? []).map((unit) => (
                <tr key={unit.id}>
                  <td>
                    {unit.name}
                    {unit.is_system ? <span className="cell-note">Built in</span> : null}
                  </td>
                  <td className="numeric" style={{ textAlign: 'left' }}>
                    {unit.code}
                  </td>
                  <td className="muted">{unit.kind}</td>
                  <td className="numeric">{unit.factor}</td>
                  <td className="numeric">{unit.decimal_places}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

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
    </div>
  );
}
