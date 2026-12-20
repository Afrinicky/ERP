/**
 * The list of businesses on this installation. ADR-0011.
 *
 * Shown when an installation holds more than one business, and whenever someone asks
 * to switch. Each business opens to its own sign-in.
 */

import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { BusinessDirectory, DeletedBusiness, ListedBusiness } from '@/api/types';
import { Mark } from '@/components/brand';
import { Icons } from '@/components/icons';
import { Alert, Button, Card, Dialog, StatusChip, useToast } from '@/components/primitives';
import { businessName, openInNewWindow, useCanOpenWindows } from '@/lib/businesses';
import { describe } from '@/lib/errors';
import { dateTime } from '@/lib/format';

export function BusinessPicker({
  directory,
  onChoose,
}: {
  directory: BusinessDirectory;
  onChoose: (key: string) => void;
}) {
  const add = useMutation({
    mutationFn: api.businesses.add,
    onSuccess: (added) => onChoose(added.key),
  });
  const windows = useCanOpenWindows() && directory.businesses.length > 1;
  const deleted = useQuery({
    queryKey: ['businesses', 'deleted'],
    queryFn: api.businesses.deleted,
    enabled: directory.can_add,
  });
  const [restoring, setRestoring] = useState(false);

  return (
    <div className="centred">
      <div className="centred__panel centred__panel--picker">
        <div className="brand-lockup">
          <span className="brand-lockup__mark">
            <Mark size={40} title="Nickland" />
          </span>
          <span className="brand-lockup__text">
            <span className="brand-lockup__product">Nickland ERP</span>
          </span>
        </div>

        <Card
          title="Choose a business"
          flush
          footer={
            directory.can_add ? (
              <>
                {deleted.data?.length ? (
                  <Button tone="plain" onClick={() => setRestoring(true)}>
                    Restore a business
                  </Button>
                ) : null}
                <Button icon={<Icons.plus />} busy={add.isPending} onClick={() => add.mutate()}>
                  Add business
                </Button>
              </>
            ) : undefined
          }
        >
          {add.error ? (
            <div className="business-list__alert">
              <Alert tone="error">{describe(add.error).message}</Alert>
            </div>
          ) : null}
          <ul className="business-list">
            {directory.businesses.map((business) => (
              <BusinessRow
                key={business.key}
                business={business}
                windows={windows}
                onChoose={() => onChoose(business.key)}
              />
            ))}
          </ul>
        </Card>
      </div>
      {restoring && deleted.data ? (
        <RestoreDialog
          deleted={deleted.data}
          onClose={() => setRestoring(false)}
          onRestored={onChoose}
        />
      ) : null}
    </div>
  );
}

/* A deleted business comes back from its final backup with its own users and records. */
function RestoreDialog({
  deleted,
  onClose,
  onRestored,
}: {
  deleted: DeletedBusiness[];
  onClose: () => void;
  onRestored: (key: string) => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const restore = useMutation({
    mutationFn: (item: DeletedBusiness) => api.businesses.restore(item.file),
    onSuccess: async (restored, item) => {
      await client.invalidateQueries({ queryKey: ['businesses'] });
      toast.show('success', `${item.name} restored.`);
      onRestored(restored.key);
    },
  });

  return (
    <Dialog title="Restore a business" size="sm" onClose={onClose}>
      <div className="stack gap-3">
        {restore.error ? <Alert tone="error">{describe(restore.error).message}</Alert> : null}
        <ul className="deleted-list">
          {deleted.map((item) => (
            <li key={item.file} className="deleted-list__item">
              <span className="deleted-list__text">
                <span className="deleted-list__name">{item.name}</span>
                <span className="muted">Deleted {dateTime(item.deleted_at)}</span>
              </span>
              <Button
                tone="secondary"
                size="compact"
                busy={restore.isPending && restore.variables?.file === item.file}
                disabled={restore.isPending}
                onClick={() => restore.mutate(item)}
              >
                Restore
              </Button>
            </li>
          ))}
        </ul>
      </div>
    </Dialog>
  );
}

function BusinessRow({
  business,
  windows,
  onChoose,
}: {
  business: ListedBusiness;
  windows: boolean;
  onChoose: () => void;
}) {
  const name = businessName(business);
  const accent = business.accent
    ? { background: business.accent, color: business.text_on_accent ?? undefined }
    : undefined;

  return (
    <li className="business-list__item">
      <button
        type="button"
        className="business-list__choose"
        disabled={!business.available}
        onClick={onChoose}
      >
        <span className="business-list__mark" style={accent} aria-hidden="true">
          {name.trim().charAt(0).toUpperCase()}
        </span>
        <span className="business-list__name">{name}</span>
        {business.setup_required ? <StatusChip tone="neutral">Not set up</StatusChip> : null}
        {!business.available ? <StatusChip tone="warning">Unavailable</StatusChip> : null}
        <span className="business-list__go" aria-hidden="true">
          <Icons.chevronRight />
        </span>
      </button>
      {windows && business.available ? (
        <button
          type="button"
          className="business-list__window"
          aria-label={`Open ${name} in a new window`}
          title="Open in a new window"
          onClick={() => openInNewWindow(business)}
        >
          <Icons.newWindow />
        </button>
      ) : null}
    </li>
  );
}
