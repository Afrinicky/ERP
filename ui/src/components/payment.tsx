/**
 * Payment details: where the business is paid, and which of them a document prints.
 *
 * The administrator keeps the list once in business settings, marking which print by
 * default. Generating a quotation, pro forma, invoice or waybill offers the list with
 * the defaults ticked; any can be left off, and a detail can be added for that one
 * document, or kept for the next.
 */

import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { PaymentAccount, PaymentAccountKind, PaymentChoice } from '@/api/types';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  ConfirmDialog,
  Dialog,
  EmptyState,
  Field,
  RowMenu,
  Select,
  Skeleton,
  StatusChip,
  TextInput,
  useToast,
} from '@/components/primitives';
import { describe, fieldError } from '@/lib/errors';
import { date as formatDate } from '@/lib/format';
import { showDocument } from '@/lib/paper';
import { useSession } from '@/lib/session';

const KIND_LABEL: Record<PaymentAccountKind, string> = {
  bank: 'Bank account',
  mobile_money: 'Mobile money',
  other: 'Other',
};

/** One line describing an account, as the operator recognises it. */
export function paymentSummary(account: PaymentAccount): string {
  const name =
    account.kind === 'mobile_money' && !/money|momo/i.test(account.provider)
      ? `${account.provider} MoMo`
      : account.provider;
  return [name, account.account_number, account.account_name].filter(Boolean).join(' · ');
}

/* ============================================================ settings */

export function PaymentAccountsCard({ editable }: { editable: boolean }) {
  const client = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState<PaymentAccount | 'new' | null>(null);
  const [removing, setRemoving] = useState<PaymentAccount | null>(null);
  const accounts = useQuery({
    queryKey: ['payment-accounts'],
    queryFn: () => api.business.paymentAccounts(),
  });

  const toggle = useMutation({
    mutationFn: (account: PaymentAccount) =>
      api.business.amendPaymentAccount(account.id, {
        print_by_default: !account.print_by_default,
      }),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['payment-accounts'] }),
    onError: (error) => toast.show('error', describe(error).message),
  });
  const remove = useMutation({
    mutationFn: (account: PaymentAccount) => api.business.removePaymentAccount(account.id),
    onSuccess: () => {
      setRemoving(null);
      void client.invalidateQueries({ queryKey: ['payment-accounts'] });
    },
    onError: (error) => toast.show('error', describe(error).message),
  });

  return (
    <Card
      title="Payment details"
      flush
      actions={
        editable ? (
          <Button tone="secondary" size="compact" onClick={() => setEditing('new')}>
            Add payment details
          </Button>
        ) : null
      }
    >
      {accounts.isPending ? (
        <div style={{ padding: 'var(--space-4)' }}>
          <Skeleton rows={2} />
        </div>
      ) : (accounts.data ?? []).length === 0 ? (
        <EmptyState
          title="No payment details yet"
          action={
            editable ? (
              <Button tone="primary" onClick={() => setEditing('new')}>
                Add payment details
              </Button>
            ) : undefined
          }
        />
      ) : (
        <div className="table-frame">
          <table className="table table--compact">
            <thead>
              <tr>
                <th style={{ width: '16%' }}>Type</th>
                <th>Details</th>
                <th style={{ width: '18%' }}>On documents</th>
                <th style={{ width: '14%' }} />
              </tr>
            </thead>
            <tbody>
              {(accounts.data ?? []).map((account) => (
                <tr key={account.id}>
                  <td>{KIND_LABEL[account.kind]}</td>
                  <td className="table__cell--wrap">
                    {paymentSummary(account)}
                    {account.branch || account.note ? (
                      <span className="cell-note">
                        {[account.branch, account.note].filter(Boolean).join(' · ')}
                      </span>
                    ) : null}
                  </td>
                  <td>
                    <StatusChip tone={account.print_by_default ? 'ok' : 'neutral'}>
                      {account.print_by_default ? 'By default' : 'When chosen'}
                    </StatusChip>
                  </td>
                  <td className="table__actions">
                    {editable ? (
                      <>
                        <Button tone="plain" size="compact" onClick={() => setEditing(account)}>
                          Edit
                        </Button>
                        <RowMenu
                          label={`More for ${account.provider}`}
                          items={[
                            {
                              label: account.print_by_default
                                ? 'Print only when chosen'
                                : 'Print by default',
                              onSelect: () => toggle.mutate(account),
                            },
                            {
                              label: 'Remove',
                              tone: 'danger',
                              onSelect: () => setRemoving(account),
                            },
                          ]}
                        />
                      </>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {editing ? (
        <PaymentAccountDialog
          account={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
        />
      ) : null}
      {removing ? (
        <ConfirmDialog
          title="Remove payment details"
          record={paymentSummary(removing)}
          consequence="Documents already issued keep what they printed."
          confirmLabel="Remove"
          busy={remove.isPending}
          onConfirm={() => remove.mutate(removing)}
          onClose={() => setRemoving(null)}
        />
      ) : null}
    </Card>
  );
}

export function PaymentAccountDialog({
  account,
  initial,
  onClose,
  onSaved,
}: {
  account: PaymentAccount | null;
  initial?: Partial<PaymentAccount>;
  onClose: () => void;
  onSaved?: (account: PaymentAccount) => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const [kind, setKind] = useState<PaymentAccountKind>(account?.kind ?? initial?.kind ?? 'bank');
  const [provider, setProvider] = useState(account?.provider ?? initial?.provider ?? '');
  const [accountName, setAccountName] = useState(account?.account_name ?? '');
  const [accountNumber, setAccountNumber] = useState(
    account?.account_number ?? initial?.account_number ?? '',
  );
  const [branch, setBranch] = useState(account?.branch ?? '');
  const [swift, setSwift] = useState(account?.swift ?? '');
  const [note, setNote] = useState(account?.note ?? initial?.note ?? '');
  const [byDefault, setByDefault] = useState(account?.print_by_default ?? true);

  const save = useMutation({
    mutationFn: () => {
      const payload = {
        kind,
        provider,
        account_name: accountName || null,
        account_number: accountNumber || null,
        branch: kind === 'bank' ? branch || null : null,
        swift: kind === 'bank' ? swift || null : null,
        note: note || null,
        print_by_default: byDefault,
      };
      return account
        ? api.business.amendPaymentAccount(account.id, payload)
        : api.business.addPaymentAccount(payload);
    },
    onSuccess: (saved) => {
      toast.show('success', `${saved.provider} saved.`);
      void client.invalidateQueries({ queryKey: ['payment-accounts'] });
      onSaved?.(saved);
      onClose();
    },
  });

  return (
    <Dialog
      title={account ? `Edit ${account.provider}` : 'Add payment details'}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            busy={save.isPending}
            disabled={!provider.trim()}
            onClick={() => save.mutate()}
          >
            Save
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {save.isError && !fieldError(save.error, 'provider') && !fieldError(save.error, 'account_number') ? (
          <Alert tone="error" title={describe(save.error).message} />
        ) : null}
        <div className="form-grid">
          <Field label="Type" required>
            {(id) => (
              <Select
                id={id}
                value={kind}
                onChange={(event) => setKind(event.target.value as PaymentAccountKind)}
              >
                <option value="bank">Bank account</option>
                <option value="mobile_money">Mobile money</option>
                <option value="other">Other</option>
              </Select>
            )}
          </Field>
          <Field
            label={kind === 'bank' ? 'Bank' : kind === 'mobile_money' ? 'Network' : 'Heading'}
            required
            error={fieldError(save.error, 'provider')}
          >
            {(id) => (
              <TextInput
                id={id}
                value={provider}
                autoFocus
                placeholder={kind === 'bank' ? 'GCB Bank' : kind === 'mobile_money' ? 'MTN' : 'Cheques'}
                onChange={(event) => setProvider(event.target.value)}
              />
            )}
          </Field>
          {kind !== 'other' ? (
            <Field
              label={kind === 'bank' ? 'Account number' : 'Wallet number'}
              required
              error={fieldError(save.error, 'account_number')}
            >
              {(id) => (
                <TextInput
                  id={id}
                  value={accountNumber}
                  onChange={(event) => setAccountNumber(event.target.value)}
                />
              )}
            </Field>
          ) : null}
          <Field label="Account name" optional>
            {(id) => (
              <TextInput
                id={id}
                value={accountName}
                onChange={(event) => setAccountName(event.target.value)}
              />
            )}
          </Field>
          {kind === 'bank' ? (
            <>
              <Field label="Branch" optional>
                {(id) => (
                  <TextInput id={id} value={branch} onChange={(event) => setBranch(event.target.value)} />
                )}
              </Field>
              <Field label="SWIFT code" optional>
                {(id) => (
                  <TextInput id={id} value={swift} onChange={(event) => setSwift(event.target.value)} />
                )}
              </Field>
            </>
          ) : null}
          <Field label={kind === 'other' ? 'Details' : 'Note'} optional full>
            {(id) => (
              <TextInput id={id} value={note} onChange={(event) => setNote(event.target.value)} />
            )}
          </Field>
        </div>
        <Checkbox
          label="Print on documents by default"
          checked={byDefault}
          onChange={setByDefault}
        />
      </div>
    </Dialog>
  );
}

/* ============================================================ on a document */

interface Extra {
  label: string;
  value: string;
  keep: boolean;
}

/**
 * The payment details a document will print: the business's list with the defaults
 * ticked, and room for a detail for this document alone. ``resolve`` keeps any extra
 * the operator asked to keep, then gives the choice to send with the document.
 */
export function usePaymentChoice() {
  const { can } = useSession();
  const client = useQueryClient();
  const mayKeep = can('business.manage');
  const accounts = useQuery({
    queryKey: ['payment-accounts'],
    queryFn: () => api.business.paymentAccounts(),
  });
  const [ticked, setTicked] = useState<Set<string> | null>(null);
  const [extras, setExtras] = useState<Extra[]>([]);
  const [saving, setSaving] = useState(false);

  const chosen =
    ticked ??
    new Set((accounts.data ?? []).filter((item) => item.print_by_default).map((item) => item.id));
  const toggle = (id: string, on: boolean) => {
    const next = new Set(chosen);
    if (on) next.add(id);
    else next.delete(id);
    setTicked(next);
  };
  const amend = (index: number, changes: Partial<Extra>) =>
    setExtras((rows) =>
      rows.map((row, position) => (position === index ? { ...row, ...changes } : row)),
    );

  const resolve = async (): Promise<PaymentChoice> => {
    const filled = extras.filter((row) => row.label.trim() || row.value.trim());
    const ids = [...chosen];
    const oneOff: { label: string; value: string }[] = [];
    setSaving(true);
    try {
      for (const row of filled) {
        if (row.keep && mayKeep) {
          const saved = await api.business.addPaymentAccount({
            kind: 'other',
            provider: row.label.trim() || 'Payment',
            note: row.value.trim() || null,
            print_by_default: false,
          });
          ids.push(saved.id);
        } else {
          oneOff.push({ label: row.label.trim(), value: row.value.trim() });
        }
      }
    } finally {
      setSaving(false);
    }
    if (filled.some((row) => row.keep && mayKeep)) {
      // Kept now, so a retry after a failed issue does not keep them twice.
      setExtras((rows) => rows.filter((row) => !(row.keep && mayKeep)));
      setTicked(new Set(ids));
      void client.invalidateQueries({ queryKey: ['payment-accounts'] });
    }
    return { payment_account_ids: ids, extra_payment_details: oneOff };
  };

  const fields = (
    <div className="stack gap-3">
      {accounts.isPending ? (
        <Skeleton rows={2} />
      ) : (
        <div className="stack gap-2">
          {(accounts.data ?? []).map((account) => (
            <Checkbox
              key={account.id}
              label={paymentSummary(account)}
              checked={chosen.has(account.id)}
              onChange={(on) => toggle(account.id, on)}
            />
          ))}
          {(accounts.data ?? []).length === 0 && extras.length === 0 ? (
            <p className="muted">None recorded.</p>
          ) : null}
        </div>
      )}
      {extras.map((row, index) => (
        <div key={index} className="stack gap-2">
          <div className="form-grid">
            <Field label="Heading">
              {(id) => (
                <TextInput
                  id={id}
                  value={row.label}
                  autoFocus
                  placeholder="Vodafone Cash"
                  onChange={(event) => amend(index, { label: event.target.value })}
                />
              )}
            </Field>
            <Field label="Details">
              {(id) => (
                <TextInput
                  id={id}
                  value={row.value}
                  placeholder="020 000 0000 · Account name"
                  onChange={(event) => amend(index, { value: event.target.value })}
                />
              )}
            </Field>
          </div>
          {mayKeep ? (
            <Checkbox
              label="Keep for future documents"
              checked={row.keep}
              onChange={(keep) => amend(index, { keep })}
            />
          ) : null}
        </div>
      ))}
      <div>
        <Button
          tone="plain"
          size="compact"
          onClick={() => setExtras((rows) => [...rows, { label: '', value: '', keep: false }])}
        >
          Add payment details for this document
        </Button>
      </div>
    </div>
  );

  return { fields, resolve, loading: accounts.isPending, saving };
}

/** Open a document already issued, as it was issued. */
export async function openIssued(item: { id: string; number: string }): Promise<void> {
  await showDocument(await api.documents.file(item.id), item.number);
}

/**
 * Generate a document, choosing the payment details it prints. The defaults are
 * ticked, so in a busy hour the operator presses Generate and nothing else.
 */
export function GenerateDocumentDialog({
  title,
  busy,
  source,
  onClose,
  onGenerate,
}: {
  title: string;
  busy?: boolean;
  /** What it is made from: copies already generated are offered to open or print again. */
  source?: { type: string; id: string; kind: string };
  onClose: () => void;
  onGenerate: (choice: PaymentChoice) => void;
}) {
  const toast = useToast();
  const payment = usePaymentChoice();
  const kept = useQuery({
    queryKey: ['documents', 'from', source?.type, source?.id, source?.kind],
    queryFn: () => api.documents.issuedFrom(source!.type, source!.id, source!.kind),
    enabled: Boolean(source),
  });
  const copies = (kept.data ?? []).filter((item) => !item.replaced_at && !item.cancelled_at);

  const generate = async () => {
    try {
      onGenerate(await payment.resolve());
    } catch (failure) {
      toast.show('error', describe(failure).message);
    }
  };

  return (
    <Dialog
      title={title}
      size="sm"
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone={copies.length > 0 ? 'secondary' : 'primary'}
            busy={busy || payment.saving}
            disabled={payment.loading}
            onClick={() => void generate()}
          >
            {copies.length > 0 ? 'Generate a new one' : 'Generate'}
          </Button>
        </>
      }
    >
      <div className="stack gap-5">
        {copies.length > 0 ? (
          <div className="stack gap-3">
            <span className="column-header">Already generated</span>
            <ul className="kept-copies">
              {copies.map((item) => (
                <li key={item.id}>
                  <span>
                    {item.number}
                    <span className="cell-note">{formatDate(item.issued_on)}</span>
                  </span>
                  <Button
                    tone="primary"
                    size="compact"
                    onClick={() =>
                      void openIssued(item).catch((failure: unknown) =>
                        toast.show('error', describe(failure).message),
                      )
                    }
                  >
                    Open
                  </Button>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        <div className="stack gap-3">
          <span className="column-header">Payment details to print</span>
          {payment.fields}
        </div>
      </div>
    </Dialog>
  );
}
