/** Business particulars, branches and stock-holding locations. */

import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { Branch, Business, BusinessLocation, BusinessPreferences } from '@/api/types';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Dialog,
  EmptyState,
  Field,
  SectionHeader,
  Select,
  Skeleton,
  StatusChip,
  Switch,
  TextInput,
  useToast,
} from '@/components/primitives';
import { PaymentAccountsCard } from '@/components/payment';
import { useBusinesses } from '@/lib/businesses';
import { describe, fieldError } from '@/lib/errors';
import { dateTime } from '@/lib/format';
import { useSession } from '@/lib/session';

const MONTHS = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
];

export function BusinessSettings() {
  const { can, refresh } = useSession();
  const { canAdd } = useBusinesses();
  const client = useQueryClient();
  const toast = useToast();

  const business = useQuery({ queryKey: ['business'], queryFn: api.business.get });
  const [form, setForm] = useState<Partial<Business>>({});
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    if (business.data) setForm({});
  }, [business.data]);

  const amend = useMutation({
    mutationFn: (changes: Partial<Business>) => api.business.amend(changes),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ['business'] });
      await refresh();
      setForm({});
      setError(null);
      toast.show('success', 'Saved.');
    },
    onError: (caught) => {
      setError(caught);
      toast.show('error', describe(caught).message);
    },
  });

  if (business.isLoading) return <Skeleton rows={8} height={36} />;
  if (!business.data) return <EmptyState title="The business could not be read" />;

  const current = business.data;
  const value = <K extends keyof Business>(key: K): Business[K] =>
    (key in form ? form[key] : current[key]) as Business[K];
  const set = <K extends keyof Business>(key: K, next: Business[K]) =>
    setForm((state) => ({ ...state, [key]: next }));
  const dirty = Object.keys(form).length > 0;
  const editable = can('business.manage');

  return (
    <div className="settings__panel">
      <SectionHeader
        title="Business details"
        actions={
          editable ? (
            <>
              <Button tone="plain" disabled={!dirty} onClick={() => setForm({})}>
                Discard changes
              </Button>
              <Button
                tone="primary"
                disabled={!dirty}
                busy={amend.isPending}
                onClick={() => amend.mutate(form)}
              >
                Save changes
              </Button>
            </>
          ) : null
        }
      />

      {!editable ? (
        <Alert tone="info">
          You hold read access to these particulars. Amendment requires the business
          administration permission.
        </Alert>
      ) : null}

      <Card title="Identity">
        <div className="form-grid">
          <Field label="Business name" required error={fieldError(error, 'name')}>
            {(id) => (
              <TextInput
                id={id}
                value={value('name') ?? ''}
                disabled={!editable}
                onChange={(event) => set('name', event.target.value)}
              />
            )}
          </Field>
          <Field label="Legal name" optional>
            {(id) => (
              <TextInput
                id={id}
                value={value('legal_name') ?? ''}
                disabled={!editable}
                onChange={(event) => set('legal_name', event.target.value)}
              />
            )}
          </Field>
          <Field label="Trading name" optional>
            {(id) => (
              <TextInput
                id={id}
                value={value('trading_name') ?? ''}
                disabled={!editable}
                onChange={(event) => set('trading_name', event.target.value)}
              />
            )}
          </Field>
          <Field label="Tax identification number" optional>
            {(id) => (
              <TextInput
                id={id}
                value={value('tax_identifier') ?? ''}
                disabled={!editable}
                onChange={(event) => set('tax_identifier', event.target.value)}
              />
            )}
          </Field>
          <Field label="Registration number" optional>
            {(id) => (
              <TextInput
                id={id}
                value={value('registration_number') ?? ''}
                disabled={!editable}
                onChange={(event) => set('registration_number', event.target.value)}
              />
            )}
          </Field>
        </div>
      </Card>

      <Card title="Correspondence">
        <div className="form-grid">
          <Field label="Email" optional>
            {(id) => (
              <TextInput
                id={id}
                type="email"
                value={value('email') ?? ''}
                disabled={!editable}
                onChange={(event) => set('email', event.target.value)}
              />
            )}
          </Field>
          <Field label="Telephone" optional>
            {(id) => (
              <TextInput
                id={id}
                value={value('telephone') ?? ''}
                disabled={!editable}
                onChange={(event) => set('telephone', event.target.value)}
              />
            )}
          </Field>
          <Field label="Website" optional>
            {(id) => (
              <TextInput
                id={id}
                value={value('website') ?? ''}
                disabled={!editable}
                onChange={(event) => set('website', event.target.value)}
              />
            )}
          </Field>
        </div>
      </Card>

      <LocationCard editable={editable} />

      <Card title="Currency and reporting">
        <div className="form-grid">
          <Field
            label="Base currency"
            hint="All accounting is conducted in this currency and it cannot be changed."
          >
            {(id, describedBy) => (
              <TextInput id={id} aria-describedby={describedBy} value={current.base_currency} disabled />
            )}
          </Field>
          <Field label="Currency symbol">
            {(id) => (
              <TextInput
                id={id}
                value={value('currency_symbol') ?? ''}
                disabled={!editable}
                onChange={(event) => set('currency_symbol', event.target.value)}
              />
            )}
          </Field>
          <Field label="Decimal places" hint="Applied when amounts are presented.">
            {(id, describedBy) => (
              <Select
                id={id}
                aria-describedby={describedBy}
                value={String(value('currency_precision'))}
                disabled={!editable}
                onChange={(event) => set('currency_precision', Number(event.target.value))}
              >
                {[0, 2, 3, 4].map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Time zone">
            {(id) => (
              <TextInput
                id={id}
                value={value('timezone') ?? ''}
                disabled={!editable}
                onChange={(event) => set('timezone', event.target.value)}
              />
            )}
          </Field>
          <Field label="Financial year commences">
            {(id) => (
              <Select
                id={id}
                value={String(value('financial_year_start_month'))}
                disabled={!editable}
                onChange={(event) =>
                  set('financial_year_start_month', Number(event.target.value))
                }
              >
                {MONTHS.map((month, index) => (
                  <option key={month} value={index + 1}>
                    {month}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Configured">
            {(id) => (
              <TextInput id={id} value={dateTime(current.setup_completed_at)} disabled />
            )}
          </Field>
        </div>
      </Card>

      <Preferences editable={editable} />

      <PaymentAccountsCard editable={editable} />

      <Locations />

      {editable && canAdd ? <DeleteBusiness name={current.trading_name || current.name} /> : null}
    </div>
  );
}

const PLACE = [
  ['line_one', 'Address', 200],
  ['line_two', 'Address, second line', 200],
  ['city', 'Town or city', 120],
  ['region', 'Region', 120],
  ['digital_address', 'Digital address', 32],
  ['country', 'Country', 80],
] as const;

/** Where the business is, and which of its documents print it. */
function LocationCard({ editable }: { editable: boolean }) {
  const client = useQueryClient();
  const toast = useToast();
  const saved = useQuery({ queryKey: ['business', 'location'], queryFn: api.business.location });
  const types = useQuery({
    queryKey: ['documents', 'types', 'all'],
    queryFn: () => api.documents.types(true),
  });
  const [changes, setChanges] = useState<Partial<BusinessLocation>>({});
  const save = useMutation({
    mutationFn: () => api.business.setLocation({ ...saved.data!, ...changes }),
    onSuccess: (next) => {
      client.setQueryData(['business', 'location'], next);
      setChanges({});
      toast.show('success', 'Saved.');
    },
    onError: (error) => toast.show('error', describe(error).message),
  });
  if (!saved.data) {
    return (
      <Card title="Location">
        <Skeleton rows={3} />
      </Card>
    );
  }
  const place = { ...saved.data, ...changes };
  const kinds = [...new Map((types.data ?? []).map((type) => [type.kind, type.name]))];
  const set = (patch: Partial<BusinessLocation>) => setChanges((all) => ({ ...all, ...patch }));

  return (
    <Card
      title="Location"
      actions={
        editable ? (
          <Button
            tone="secondary"
            size="compact"
            disabled={Object.keys(changes).length === 0}
            busy={save.isPending}
            onClick={() => save.mutate()}
          >
            Save location
          </Button>
        ) : undefined
      }
    >
      <div className="stack gap-5">
        <div className="form-grid">
          {PLACE.map(([name, label, longest]) => (
            <Field key={name} label={label} optional>
              {(id) => (
                <TextInput
                  id={id}
                  maxLength={longest}
                  value={place[name] ?? ''}
                  disabled={!editable}
                  onChange={(event) => set({ [name]: event.target.value })}
                />
              )}
            </Field>
          ))}
        </div>
        <Switch
          label="Show on documents"
          checked={place.show}
          disabled={!editable}
          onChange={(show) => set({ show })}
        />
        {place.show && kinds.length > 0 ? (
          <div className="choice-grid" role="group" aria-label="Documents that show the location">
            {kinds.map(([kind, name]) => (
              <Checkbox
                key={kind}
                label={name}
                checked={!place.hidden_on.includes(kind)}
                disabled={!editable}
                onChange={(shown) =>
                  set({
                    hidden_on: shown
                      ? place.hidden_on.filter((item) => item !== kind)
                      : [...place.hidden_on, kind],
                  })
                }
              />
            ))}
          </div>
        ) : null}
      </div>
    </Card>
  );
}

function Preferences({ editable }: { editable: boolean }) {
  const client = useQueryClient();
  const toast = useToast();
  const preferences = useQuery({ queryKey: ['preferences'], queryFn: api.business.preferences });
  const save = useMutation({
    mutationFn: (changes: Partial<BusinessPreferences>) => api.business.setPreferences(changes),
    onSuccess: (saved) => client.setQueryData(['preferences'], saved),
    onError: (error) => toast.show('error', describe(error).message),
  });
  const current = preferences.data;

  return (
    <Card title="Preferences">
      {current ? (
        <div className="stack gap-3">
          <Switch
            label="Auto-save work in progress"
            checked={current.autosave}
            disabled={!editable || save.isPending}
            onChange={(checked) => save.mutate({ autosave: checked })}
          />
        </div>
      ) : (
        <Skeleton rows={2} />
      )}
    </Card>
  );
}

/*
 * Deleting the business: its administrator types its name and their password. The service
 * keeps a verified final backup before anything is deleted, and the business can be
 * brought back from it on the list of businesses (ADR-0011).
 */
function DeleteBusiness({ name }: { name: string }) {
  const [open, setOpen] = useState(false);
  return (
    <Card title="Delete business">
      <div className="row row--between gap-4">
        <p className="muted">Its users and records are deleted. A final backup is kept.</p>
        <Button tone="destructive" onClick={() => setOpen(true)}>
          Delete business
        </Button>
      </div>
      {open ? <DeleteBusinessDialog name={name} onClose={() => setOpen(false)} /> : null}
    </Card>
  );
}

function DeleteBusinessDialog({ name, onClose }: { name: string; onClose: () => void }) {
  const { leaveDeleted } = useBusinesses();
  const toast = useToast();
  const [typed, setTyped] = useState('');
  const [password, setPassword] = useState('');

  const deletion = useMutation({
    mutationFn: () => api.business.delete(password, typed.trim()),
    onSuccess: () => {
      toast.show('success', `${name} deleted.`);
      leaveDeleted();
    },
  });
  const ready = typed.trim() === name && password.length > 0;

  return (
    <Dialog
      title={`Delete ${name}`}
      size="sm"
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose} disabled={deletion.isPending}>
            Cancel
          </Button>
          <Button
            tone="destructive"
            busy={deletion.isPending}
            disabled={!ready}
            onClick={() => deletion.mutate()}
          >
            Delete business
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {deletion.error && !describe(deletion.error).field ? (
          <Alert tone="error">{describe(deletion.error).message}</Alert>
        ) : null}
        <Field
          label={`Type ${name} to confirm`}
          required
          error={fieldError(deletion.error, 'confirm_name')}
        >
          {(id, describedBy) => (
            <TextInput
              id={id}
              aria-describedby={describedBy}
              value={typed}
              autoComplete="off"
              spellCheck={false}
              onChange={(event) => setTyped(event.target.value)}
            />
          )}
        </Field>
        <Field label="Your password" required error={fieldError(deletion.error, 'password')}>
          {(id, describedBy) => (
            <TextInput
              id={id}
              type="password"
              aria-describedby={describedBy}
              value={password}
              autoComplete="current-password"
              onChange={(event) => setPassword(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && ready && !deletion.isPending) deletion.mutate();
              }}
            />
          )}
        </Field>
      </div>
    </Dialog>
  );
}

function Locations() {
  const { can } = useSession();
  const client = useQueryClient();
  const toast = useToast();
  const [adding, setAdding] = useState<'branch' | 'warehouse' | null>(null);

  const branches = useQuery({ queryKey: ['branches'], queryFn: () => api.business.branches(true) });
  const warehouses = useQuery({ queryKey: ['warehouses'], queryFn: api.business.warehouses });

  const invalidate = () => {
    void client.invalidateQueries({ queryKey: ['branches'] });
    void client.invalidateQueries({ queryKey: ['warehouses'] });
  };

  return (
    <>
      <SectionHeader
        title="Branches and locations"
        actions={
          can('business.manage') ? (
            <>
              <Button size="compact" onClick={() => setAdding('branch')}>
                Add branch
              </Button>
              <Button size="compact" onClick={() => setAdding('warehouse')}>
                Add location
              </Button>
            </>
          ) : null
        }
      />

      <Card title="Branches" flush>
        {branches.isLoading ? (
          <div style={{ padding: 'var(--space-5)' }}>
            <Skeleton rows={3} height={16} />
          </div>
        ) : (
          <div className="table-frame">
            <table className="table">
              <thead>
                <tr>
                  <th style={{ width: '14%' }}>Code</th>
                  <th>Name</th>
                  <th style={{ width: '20%' }}>Telephone</th>
                  <th style={{ width: '18%' }}>Standing</th>
                </tr>
              </thead>
              <tbody>
                {(branches.data ?? []).map((branch) => (
                  <tr key={branch.id}>
                    <td className="numeric" style={{ textAlign: 'left' }}>
                      {branch.code}
                    </td>
                    <td>{branch.name}</td>
                    <td>{branch.telephone ?? <span className="muted">—</span>}</td>
                    <td>
                      {branch.is_primary ? (
                        <StatusChip tone="accent">Primary</StatusChip>
                      ) : branch.is_active ? (
                        <StatusChip tone="ok">Active</StatusChip>
                      ) : (
                        <StatusChip tone="neutral">Inactive</StatusChip>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card title="Stock-holding locations" flush>
        {warehouses.isLoading ? (
          <div style={{ padding: 'var(--space-5)' }}>
            <Skeleton rows={3} height={16} />
          </div>
        ) : (
          <div className="table-frame">
            <table className="table">
              <thead>
                <tr>
                  <th style={{ width: '14%' }}>Code</th>
                  <th>Name</th>
                  <th style={{ width: '22%' }}>Branch</th>
                  <th style={{ width: '18%' }}>Standing</th>
                </tr>
              </thead>
              <tbody>
                {(warehouses.data ?? []).map((warehouse) => (
                  <tr key={warehouse.id}>
                    <td className="numeric" style={{ textAlign: 'left' }}>
                      {warehouse.code}
                    </td>
                    <td>{warehouse.name}</td>
                    <td>
                      {branches.data?.find((branch) => branch.id === warehouse.branch_fk)?.name ??
                        '—'}
                    </td>
                    <td>
                      {warehouse.is_default ? (
                        <StatusChip tone="accent">Default</StatusChip>
                      ) : (
                        <StatusChip tone="ok">Active</StatusChip>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {adding === 'branch' ? (
        <BranchDialog
          onClose={() => setAdding(null)}
          onSaved={() => {
            invalidate();
            setAdding(null);
            toast.show('success', 'Branch added.');
          }}
        />
      ) : null}

      {adding === 'warehouse' ? (
        <WarehouseDialog
          branches={branches.data ?? []}
          onClose={() => setAdding(null)}
          onSaved={() => {
            invalidate();
            setAdding(null);
            toast.show('success', 'Location added.');
          }}
        />
      ) : null}
    </>
  );
}

function BranchDialog({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const [code, setCode] = useState('');
  const [name, setName] = useState('');
  const [telephone, setTelephone] = useState('');
  const [error, setError] = useState<unknown>(null);

  const create = useMutation({
    mutationFn: () => api.business.createBranch({ code, name, telephone: telephone || null }),
    onSuccess: onSaved,
    onError: setError,
  });

  return (
    <Dialog
      title="Add branch"
      size="sm"
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            busy={create.isPending}
            disabled={code.trim().length < 3 || name.trim().length === 0}
            onClick={() => create.mutate()}
          >
            Add branch
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {error ? <Alert tone="error">{describe(error).message}</Alert> : null}
        <Field
          label="Code"
          required
          hint="Three to sixteen characters. Appears in document numbers."
          error={fieldError(error, 'code')}
        >
          {(id, describedBy) => (
            <TextInput
              id={id}
              aria-describedby={describedBy}
              value={code}
              onChange={(event) => setCode(event.target.value.toLowerCase())}
              autoFocus
            />
          )}
        </Field>
        <Field label="Name" required error={fieldError(error, 'name')}>
          {(id) => (
            <TextInput id={id} value={name} onChange={(event) => setName(event.target.value)} />
          )}
        </Field>
        <Field label="Telephone" optional>
          {(id) => (
            <TextInput
              id={id}
              value={telephone}
              onChange={(event) => setTelephone(event.target.value)}
            />
          )}
        </Field>
      </div>
    </Dialog>
  );
}

function WarehouseDialog({
  branches,
  onClose,
  onSaved,
}: {
  branches: Branch[];
  onClose: () => void;
  onSaved: () => void;
}) {
  const [branchId, setBranchId] = useState(branches[0]?.id ?? '');
  const [code, setCode] = useState('');
  const [name, setName] = useState('');
  const [error, setError] = useState<unknown>(null);

  const create = useMutation({
    mutationFn: () => api.business.createWarehouse({ branch_id: branchId, code, name }),
    onSuccess: onSaved,
    onError: setError,
  });

  return (
    <Dialog
      title="Add stock-holding location"
      size="sm"
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            busy={create.isPending}
            disabled={!branchId || code.trim().length < 3 || name.trim().length === 0}
            onClick={() => create.mutate()}
          >
            Add location
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {error ? <Alert tone="error">{describe(error).message}</Alert> : null}
        <Field label="Branch" required>
          {(id) => (
            <Select id={id} value={branchId} onChange={(event) => setBranchId(event.target.value)}>
              {branches.map((branch) => (
                <option key={branch.id} value={branch.id}>
                  {branch.name}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <Field label="Code" required error={fieldError(error, 'code')}>
          {(id) => (
            <TextInput
              id={id}
              value={code}
              onChange={(event) => setCode(event.target.value.toLowerCase())}
              autoFocus
            />
          )}
        </Field>
        <Field label="Name" required error={fieldError(error, 'name')}>
          {(id) => (
            <TextInput id={id} value={name} onChange={(event) => setName(event.target.value)} />
          )}
        </Field>
      </div>
    </Dialog>
  );
}
