/**
 * The rules: every charge the business is subject to.
 *
 * A rate is changed from a date, never in place. The versions a rule has carried are
 * listed beside it, because the question "what were we charging in March" is asked
 * far more often than "what are we charging now".
 */

import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { TaxRule } from '@/api/types';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  ConfirmDialog,
  Details,
  Dialog,
  EmptyState,
  Field,
  RowMenu,
  Select,
  Skeleton,
  StatusChip,
  TextInput,
  useToast,
  type Tone,
} from '@/components/primitives';
import { usePurge } from '@/components/purge';
import { describe, fieldError } from '@/lib/errors';
import { date as formatDate, humanise } from '@/lib/format';

const CATEGORY_TONE: Record<string, Tone> = {
  value_added: 'info',
  levy: 'info',
  withholding: 'warning',
  import_duty: 'neutral',
  excise: 'neutral',
  income_tax: 'accent',
  payroll: 'neutral',
  statutory_fee: 'neutral',
  other: 'neutral',
};

/** A rate is held as a fraction; a reader wants a percentage. */
function percent(rate: string | null): string {
  if (rate === null) return '—';
  const scaled = (Number(rate) * 100).toFixed(4).replace(/0+$/, '').replace(/\.$/, '');
  return `${scaled}%`;
}

export function TaxRules({ canManage }: { canManage: boolean }) {
  const [withdrawn, setWithdrawn] = useState(false);
  const [raising, setRaising] = useState<TaxRule | null>(null);
  const [withdrawing, setWithdrawing] = useState<TaxRule | null>(null);
  const [adding, setAdding] = useState(false);
  const client = useQueryClient();
  const toast = useToast();
  const purge = usePurge();
  const reinstate = useMutation({
    mutationFn: (rule: TaxRule) => api.taxation.reinstateRule(rule.id),
    onSuccess: (rule) => {
      void client.invalidateQueries({ queryKey: ['taxation'] });
      toast.show('success', `${rule.name} reinstated.`);
    },
    onError: (error) => toast.show('error', describe(error).message),
  });

  const rules = useQuery({
    queryKey: ['taxation', 'rules', withdrawn],
    queryFn: () => api.taxation.rules(withdrawn),
  });

  return (
    <div className="stack gap-5">
      <Card
        title={`${(rules.data ?? []).length} rules`}
        actions={
          <>
            <Button tone="plain" size="compact" onClick={() => setWithdrawn(!withdrawn)}>
              {withdrawn ? 'Hide withdrawn' : 'Include withdrawn'}
            </Button>
            {canManage ? (
              <Button tone="primary" size="compact" onClick={() => setAdding(true)}>
                Add tax
              </Button>
            ) : null}
          </>
        }
        flush
      >
        {rules.isPending ? (
          <div style={{ padding: 'var(--space-4)' }}>
            <Skeleton rows={6} />
          </div>
        ) : (rules.data ?? []).length === 0 ? (
          <EmptyState title="No tax rules are configured." />
        ) : (
          <div className="table-frame">
            <table className="table table--compact">
              <thead>
                <tr>
                  <th className="numeric" style={{ width: '6%' }}>
                    Order
                  </th>
                  <th>Charge</th>
                  <th style={{ width: '11%' }}>Category</th>
                  <th style={{ width: '10%' }}>Applies to</th>
                  <th className="numeric" style={{ width: '8%' }}>
                    Rate
                  </th>
                  <th style={{ width: '10%' }}>Standing</th>
                  <th style={{ width: '19%' }} />
                </tr>
              </thead>
              <tbody>
                {(rules.data ?? []).map((rule) => (
                  <tr key={rule.id}>
                    <td className="numeric">{rule.cascade_order}</td>
                    <td className="table__cell--wrap">
                      {rule.name}
                      {rule.compounds_on_preceding || rule.conditions.length > 0 ? (
                        <span className="cell-note">
                          {[
                            rule.compounds_on_preceding ? 'Compounds on the charges before it' : null,
                            rule.conditions.length > 0
                              ? `${rule.conditions.length} condition${
                                  rule.conditions.length === 1 ? '' : 's'
                                }`
                              : null,
                          ]
                            .filter(Boolean)
                            .join(' · ')}
                        </span>
                      ) : null}
                    </td>
                    <td>
                      <StatusChip tone={CATEGORY_TONE[rule.category] ?? 'neutral'}>
                        {humanise(rule.category)}
                      </StatusChip>
                    </td>
                    <td className="caption table__cell--wrap">
                      {[
                        rule.applies_to_sales ? 'Sales' : null,
                        rule.applies_to_purchases ? 'Purchases' : null,
                      ]
                        .filter(Boolean)
                        .join(', ')}
                    </td>
                    <td className="numeric">{percent(rule.current_rate)}</td>
                    <td>
                      {rule.is_active ? (
                        <StatusChip tone="ok">In force</StatusChip>
                      ) : (
                        <StatusChip tone="neutral">Withdrawn</StatusChip>
                      )}
                    </td>
                    <td className="table__actions">
                      {canManage && rule.is_active ? (
                        <>
                          <Button tone="plain" size="compact" onClick={() => setRaising(rule)}>
                            Change rate
                          </Button>
                          <Button
                            tone="plain"
                            size="compact"
                            onClick={() => setWithdrawing(rule)}
                          >
                            Withdraw
                          </Button>
                        </>
                      ) : null}
                      {canManage && !rule.is_active ? (
                        <Button
                          tone="plain"
                          size="compact"
                          busy={reinstate.isPending && reinstate.variables?.id === rule.id}
                          onClick={() => reinstate.mutate(rule)}
                        >
                          Reinstate
                        </Button>
                      ) : null}
                      {canManage ? (
                        <RowMenu
                          label={`More for ${rule.name}`}
                          items={[purge.item('tax-rule', rule.id)]}
                        />
                      ) : null}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {(rules.data ?? []).map((rule) =>
        rule.versions.length > 1 || rule.conditions.length > 0 ? (
          <RuleDetail key={rule.id} rule={rule} />
        ) : null,
      )}

      {raising ? <RateDialog rule={raising} onClose={() => setRaising(null)} /> : null}
      {withdrawing ? (
        <WithdrawDialog rule={withdrawing} onClose={() => setWithdrawing(null)} />
      ) : null}
      {adding ? <AddRuleDialog onClose={() => setAdding(false)} /> : null}
      {purge.dialog}
    </div>
  );
}

function RuleDetail({ rule }: { rule: TaxRule }) {
  return (
    <Card title={rule.name} subtitle={rule.description ?? undefined}>
      <div className="stack gap-4">
        {rule.conditions.length > 0 ? (
          <Details
            rows={rule.conditions.map((condition) => [
              humanise(condition.field),
              `${humanise(condition.operator).toLowerCase()} ${
                condition.value ?? (condition.values ?? []).join(', ')
              }`,
            ])}
          />
        ) : null}
        {rule.versions.length > 1 ? (
          <div className="table-frame">
            <table className="table table--compact">
              <thead>
                <tr>
                  <th style={{ width: '18%' }}>From</th>
                  <th style={{ width: '18%' }}>To</th>
                  <th className="numeric" style={{ width: '14%' }}>
                    Rate
                  </th>
                  <th>Note</th>
                </tr>
              </thead>
              <tbody>
                {rule.versions.map((version) => (
                  <tr key={version.id}>
                    <td className="numeric">{formatDate(version.effective_from)}</td>
                    <td className="numeric">
                      {version.effective_to ? formatDate(version.effective_to) : 'In force'}
                    </td>
                    <td className="numeric">{percent(version.rate)}</td>
                    <td className="caption table__cell--wrap">{version.note ?? ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </div>
    </Card>
  );
}

function RateDialog({ rule, onClose }: { rule: TaxRule; onClose: () => void }) {
  const client = useQueryClient();
  const toast = useToast();
  const [percentage, setPercentage] = useState(
    rule.current_rate ? String(Number(rule.current_rate) * 100) : '',
  );
  const [from, setFrom] = useState(() => new Date().toISOString().slice(0, 10));
  const [note, setNote] = useState('');

  const save = useMutation({
    mutationFn: () =>
      api.taxation.setRate(rule.id, {
        // The form takes a percentage because that is how a rate is published; the
        // engine holds a fraction because that is how it is multiplied.
        rate: String(Number(percentage) / 100),
        effective_from: from,
        note: note || null,
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['taxation'] });
      toast.show('success', `${rule.name} changes from ${from}.`);
      onClose();
    },
  });

  return (
    <Dialog
      title={`Change the rate of ${rule.name}`}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            busy={save.isPending}
            disabled={percentage === ''}
            onClick={() => save.mutate()}
          >
            Publish the new rate
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {save.error ? <Alert tone="error">{describe(save.error).message}</Alert> : null}
        <div className="form-grid">
          <Field label="Rate" hint="As a percentage." error={fieldError(save.error, 'rate')}>
            {(id) => (
              <TextInput
                id={id}
                value={percentage}
                numeric
                inputMode="decimal"
                onChange={(event) => setPercentage(event.target.value)}
              />
            )}
          </Field>
          <Field
            label="Effective from"
            error={fieldError(save.error, 'effective_from')}
          >
            {(id) => (
              <TextInput
                id={id}
                type="date"
                value={from}
                onChange={(event) => setFrom(event.target.value)}
              />
            )}
          </Field>
          <div className="form-grid__full">
            <Field label="Note" optional hint="Why the rate changed. Kept with the version.">
              {(id) => (
                <TextInput
                  id={id}
                  value={note}
                  onChange={(event) => setNote(event.target.value)}
                />
              )}
            </Field>
          </div>
        </div>
      </div>
    </Dialog>
  );
}

function WithdrawDialog({ rule, onClose }: { rule: TaxRule; onClose: () => void }) {
  const client = useQueryClient();
  const toast = useToast();
  const withdraw = useMutation({
    mutationFn: (reason: string) => api.taxation.withdrawRule(rule.id, reason),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['taxation'] });
      toast.show('success', `${rule.name} withdrawn.`);
      onClose();
    },
    onError: (error) => toast.show('error', describe(error).message),
  });

  return (
    <ConfirmDialog
      title="Withdraw this rule"
      record={`${rule.code} — ${rule.name}`}
      consequence="It stops applying to new transactions. Everything already charged under it stays charged, and the rule stays readable so those charges stay explained."
      confirmLabel="Withdraw the rule"
      requireReason
      busy={withdraw.isPending}
      onClose={onClose}
      onConfirm={(reason) => withdraw.mutate(reason)}
    />
  );
}

/** How a new charge behaves, with the accounts it posts to by default. */
const KINDS = {
  added: {
    label: 'Added to sales prices',
    treatment: 'exclusive',
    sales: true,
    purchases: false,
    liability: '21000',
    recoverable: null,
  },
  included: {
    label: 'Included in sales prices',
    treatment: 'inclusive',
    sales: true,
    purchases: false,
    liability: '21000',
    recoverable: null,
  },
  withheld_from_us: {
    label: 'Withheld by customers from what they pay us',
    treatment: 'withheld',
    sales: true,
    purchases: false,
    liability: null,
    recoverable: '11300',
  },
  withheld_by_us: {
    label: 'Withheld by us from what we pay suppliers',
    treatment: 'withheld',
    sales: false,
    purchases: true,
    liability: '21100',
    recoverable: null,
  },
} as const;
type KindCode = keyof typeof KINDS;

const CATEGORIES = [
  'value_added',
  'levy',
  'withholding',
  'excise',
  'import_duty',
  'statutory_fee',
  'other',
];

/** A code the engine accepts, made from the name and kept apart from those in use. */
function codeFor(name: string, taken: Set<string>): string {
  let base = name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 32);
  if (!/^[a-z]/.test(base)) base = `tax_${base}`;
  if (base.length < 3) base = `${base}_tax`;
  let code = base;
  for (let n = 2; taken.has(code); n += 1) code = `${base.slice(0, 36)}_${n}`;
  return code;
}

function AddRuleDialog({ onClose }: { onClose: () => void }) {
  const client = useQueryClient();
  const toast = useToast();
  const all = useQuery({
    queryKey: ['taxation', 'rules', true],
    queryFn: () => api.taxation.rules(true),
  });
  const [name, setName] = useState('');
  const [percentage, setPercentage] = useState('');
  const [kind, setKind] = useState<KindCode>('added');
  const [category, setCategory] = useState('levy');
  const [from, setFrom] = useState(() => new Date().toISOString().slice(0, 10));
  const [order, setOrder] = useState('');
  const [compounds, setCompounds] = useState(false);

  const nextOrder =
    Math.max(0, ...(all.data ?? []).map((rule) => rule.cascade_order)) + 10;

  const save = useMutation({
    mutationFn: async () => {
      const chosen = KINDS[kind];
      const taken = new Set((all.data ?? []).map((rule) => rule.code));
      const rule = await api.taxation.createRule({
        code: codeFor(name, taken),
        name: name.trim(),
        category: chosen.treatment === 'withheld' ? 'withholding' : category,
        treatment: chosen.treatment,
        rate: String(Number(percentage) / 100),
        effective_from: from,
        applies_to_sales: chosen.sales,
        applies_to_purchases: chosen.purchases,
        cascade_order: order === '' ? nextOrder : Number(order),
        compounds_on_preceding: compounds,
        liability_account_code: chosen.liability,
        recoverable_account_code: chosen.recoverable,
      });
      if (kind === 'withheld_from_us') {
        return api.taxation.setConditions(rule.id, [
          { field: 'party_is_withholding_agent', operator: 'equals', value: 'true', values: [] },
        ]);
      }
      return rule;
    },
    onSuccess: (rule) => {
      void client.invalidateQueries({ queryKey: ['taxation'] });
      toast.show('success', `${rule.name} added.`);
      onClose();
    },
  });

  return (
    <Dialog
      title="Add tax"
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            busy={save.isPending}
            disabled={name.trim() === '' || percentage === '' || all.isPending}
            onClick={() => save.mutate()}
          >
            Add tax
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {save.error ? <Alert tone="error">{describe(save.error).message}</Alert> : null}
        <div className="form-grid">
          <div className="form-grid__full">
            <Field label="Name" required error={fieldError(save.error, 'name')}>
              {(id) => (
                <TextInput id={id} value={name} onChange={(event) => setName(event.target.value)} />
              )}
            </Field>
          </div>
          <Field label="Rate" hint="%" required error={fieldError(save.error, 'rate')}>
            {(id) => (
              <TextInput
                id={id}
                value={percentage}
                numeric
                inputMode="decimal"
                onChange={(event) => setPercentage(event.target.value)}
              />
            )}
          </Field>
          <Field label="Effective from" error={fieldError(save.error, 'effective_from')}>
            {(id) => (
              <TextInput
                id={id}
                type="date"
                value={from}
                onChange={(event) => setFrom(event.target.value)}
              />
            )}
          </Field>
          <div className="form-grid__full">
            <Field label="How it applies">
              {(id) => (
                <Select
                  id={id}
                  value={kind}
                  onChange={(event) => setKind(event.target.value as KindCode)}
                >
                  {(Object.keys(KINDS) as KindCode[]).map((code) => (
                    <option key={code} value={code}>
                      {KINDS[code].label}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          </div>
          {KINDS[kind].treatment !== 'withheld' ? (
            <Field label="Category">
              {(id) => (
                <Select id={id} value={category} onChange={(event) => setCategory(event.target.value)}>
                  {CATEGORIES.filter((code) => code !== 'withholding').map((code) => (
                    <option key={code} value={code}>
                      {humanise(code)}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          ) : null}
          <Field label="Order" hint={`Default ${nextOrder}`} error={fieldError(save.error, 'cascade_order')}>
            {(id) => (
              <TextInput
                id={id}
                value={order}
                numeric
                inputMode="numeric"
                placeholder={String(nextOrder)}
                onChange={(event) => setOrder(event.target.value)}
              />
            )}
          </Field>
          {KINDS[kind].treatment !== 'withheld' ? (
            <div className="form-grid__full">
              <Checkbox
                label="Charged on the taxes before it"
                checked={compounds}
                onChange={setCompounds}
              />
            </div>
          ) : null}
        </div>
      </div>
    </Dialog>
  );
}
