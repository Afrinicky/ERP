/**
 * Revising a document that has already been issued.
 *
 * An issued document is never rewritten: the copy in the customer's hands cannot be
 * recalled, and a reprint has to serve the bytes that were sent. So a correction is
 * the same number issued again at the next revision, and the revision it replaces is
 * cancelled with a reason and kept.
 *
 * The figures come from the record, so the record is corrected first and the revision
 * follows. The dialog says so rather than implying that typing a reason will change
 * what the document says.
 */

import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { IssuedDocument } from '@/api/types';
import { Alert, Button, Dialog, Field, TextArea, useToast } from '@/components/primitives';
import { usePaper } from '@/components/paper';
import { describe } from '@/lib/errors';

export function ReviseDocumentDialog({
  documentId,
  number,
  revision,
  label,
  onClose,
  onRevised,
}: {
  documentId: string;
  number: string;
  revision: number;
  /** What the document is called, for the heading: "Waybill", "Pro forma invoice". */
  label: string;
  onClose: () => void;
  onRevised?: (issued: IssuedDocument) => void;
}) {
  const [reason, setReason] = useState('');
  const client = useQueryClient();
  const toast = useToast();
  const paper = usePaper();

  const revise = useMutation({
    mutationFn: async () => {
      const issued = await api.documents.revise(documentId, reason.trim());
      return { issued, url: await api.documents.file(issued.id) };
    },
    onSuccess: ({ issued, url }) => {
      void client.invalidateQueries({ queryKey: ['documents'] });
      void client.invalidateQueries({ queryKey: ['dispatch'] });
      void client.invalidateQueries({ queryKey: ['receivables'] });
      toast.show('success', `${issued.number} reissued at revision ${issued.revision}.`);
      onRevised?.(issued);
      onClose();
      paper({ url, name: `${issued.number} revision ${issued.revision}` });
    },
  });

  return (
    <Dialog
      title={`Revise ${label.toLowerCase()} ${number}`}
      onClose={onClose}
      footer={
        <>
          <Button tone="plain" onClick={onClose}>
            Cancel
          </Button>
          <Button
            tone="primary"
            size="transactional"
            onClick={() => revise.mutate()}
            busy={revise.isPending}
            disabled={!reason.trim()}
          >
            Issue revision {revision + 1}
          </Button>
        </>
      }
    >
      <div className="stack gap-4">
        {revise.error ? <Alert tone="error" title={describe(revise.error).message} /> : null}
        <Alert tone="info" title="The record is read again">
          Revision {revision + 1} carries {number} with the figures the record holds now. Correct
          the record first; revision {revision} is withdrawn, stays on file and stays reprintable,
          because the copy the customer holds cannot be recalled.
        </Alert>
        <Field label="Why the document is being reissued" required>
          {(id) => (
            <TextArea
              id={id}
              rows={3}
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              placeholder="The consignee's address was recorded from the order rather than the delivery note"
            />
          )}
        </Field>
      </div>
    </Dialog>
  );
}
