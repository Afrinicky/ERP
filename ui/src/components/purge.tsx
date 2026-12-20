/**
 * Permanent deletion of a record and everything made from it.
 *
 * Kept out of plain sight: it is the last item of a record's "More" menu, offered only
 * to those allowed, and the deletion goes ahead only once the sentence the service
 * names is typed. The dialog lists what goes before anything is deleted.
 */

import { useCallback, useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { PurgeKind } from '@/api/types';
import { describe } from '@/lib/errors';
import { useSession } from '@/lib/session';

import {
  Alert,
  Button,
  Dialog,
  Field,
  Skeleton,
  TextInput,
  useToast,
  type RowMenuItem,
} from './primitives';

interface Target {
  kind: PurgeKind;
  id: string;
  onDone?: () => void;
}

const normal = (value: string) => value.trim().replace(/\s+/g, ' ').toLowerCase();

/** Whether the signed-in person may delete permanently. */
export function useCanPurge(): boolean {
  const { actor } = useSession();
  return Boolean(
    actor && (actor.is_administrator || actor.permissions.includes('record.purge')),
  );
}

/**
 * The "Delete permanently…" menu item and the dialog it opens.
 *
 * `item(kind, id, onDone)` gives the menu entry, or null where it is not allowed;
 * `dialog` is rendered once by the page. `onDone` runs after the deletion, to close a
 * panel that showed the deleted record.
 */
export function usePurge(): {
  item: (kind: PurgeKind, id: string | null | undefined, onDone?: () => void) => RowMenuItem | null;
  open: (kind: PurgeKind, id: string, onDone?: () => void) => void;
  dialog: ReactNode;
} {
  const allowed = useCanPurge();
  const [target, setTarget] = useState<Target | null>(null);
  const open = useCallback(
    (kind: PurgeKind, id: string, onDone?: () => void) => setTarget({ kind, id, onDone }),
    [],
  );
  const item = (kind: PurgeKind, id: string | null | undefined, onDone?: () => void) =>
    allowed && id
      ? {
          label: 'Delete permanently…',
          tone: 'danger' as const,
          divided: true,
          onSelect: () => open(kind, id, onDone),
        }
      : null;
  const dialog = target ? (
    <PurgeDialog
      kind={target.kind}
      id={target.id}
      onClose={() => setTarget(null)}
      onDone={target.onDone}
    />
  ) : null;
  return { item, open, dialog };
}

export function PurgeDialog({
  kind,
  id,
  onClose,
  onDone,
}: {
  kind: PurgeKind;
  id: string;
  onClose: () => void;
  onDone?: () => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const [typed, setTyped] = useState('');
  const plan = useQuery({
    queryKey: ['purge-plan', kind, id],
    queryFn: () => api.purge.plan(kind, id),
    gcTime: 0,
    staleTime: 0,
    retry: false,
  });
  const run = useMutation({
    mutationFn: (sentence: string) =>
      api.purge.run(kind, id, sentence, plan.data?.fingerprint),
    onSuccess: (outcome) => {
      onClose();
      onDone?.();
      toast.show('success', `${outcome.reference} deleted permanently.`);
      void client.invalidateQueries({
        predicate: (query) => query.queryKey[0] !== 'purge-plan',
      });
    },
    onError: (error) => toast.show('error', describe(error).message),
  });

  const sentence = plan.data?.sentence ?? '';
  const ready = Boolean(sentence) && normal(typed) === normal(sentence);

  return (
    <Dialog
      title="Delete permanently"
      size="md"
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose} disabled={run.isPending}>
            Cancel
          </Button>
          <Button
            tone="destructive"
            busy={run.isPending}
            disabled={!ready}
            onClick={() => run.mutate(typed)}
          >
            Delete permanently
          </Button>
        </>
      }
    >
      {plan.isPending ? (
        <Skeleton rows={4} />
      ) : plan.isError ? (
        <Alert tone="error" title="This cannot be deleted">
          {describe(plan.error).message}
        </Alert>
      ) : (
        <form
          className="stack gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            if (ready && !run.isPending) run.mutate(typed);
          }}
        >
          <ul className="purge-list" aria-label="What is deleted">
            {plan.data.items.map((entry) => (
              <li key={`${entry.noun}:${entry.reference}`} className="purge-list__item">
                <span className="purge-list__noun">{entry.noun}</span>
                <strong className="purge-list__reference">{entry.reference}</strong>
              </li>
            ))}
            {plan.data.more > 0 ? (
              <li className="purge-list__item purge-list__more">and {plan.data.more} more</li>
            ) : null}
          </ul>
          {plan.data.counts.length > 0 ? (
            <dl className="purge-counts">
              {plan.data.counts.map((entry) => (
                <div key={entry.label}>
                  <dt>{entry.label}</dt>
                  <dd className="numeric">{entry.count}</dd>
                </div>
              ))}
            </dl>
          ) : null}
          <Field label={`Type “${sentence}”`}>
            {(fieldId, describedBy) => (
              <TextInput
                id={fieldId}
                aria-describedby={describedBy}
                value={typed}
                autoComplete="off"
                spellCheck={false}
                autoFocus
                onChange={(event) => setTyped(event.target.value)}
              />
            )}
          </Field>
        </form>
      )}
    </Dialog>
  );
}
