/**
 * Links between records: a customer named on an order opens the customer, an invoice
 * named on an order opens the invoice, and so on.
 *
 * Each address is one the page it leads to already honours, so a link works from
 * anywhere, from a bookmark and from the browser's history alike.
 */

import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';

import { api } from '@/api/client';

export const recordPath = {
  party: (id: string) => `/parties?open=${id}`,
  product: (id: string) => `/products?open=${id}`,
  request: (id: string) => `/sales?tab=requests&open=${id}`,
  quotation: (id: string) => `/sales?tab=quotations&open=${id}`,
  order: (id: string) => `/sales?tab=orders&focus=${id}`,
  purchaseOrder: (id: string) => `/purchases?tab=orders&open=${id}`,
  shipment: (id: string) => `/dispatch?shipment=${id}`,
  invoice: (id: string) => `/finance?tab=receivables&invoice=${id}`,
} as const;

export type RecordKind = keyof typeof recordPath;

/** A record named in another record's page, opening it. */
export function RecordLink({
  kind,
  id,
  children,
}: {
  kind: RecordKind;
  id: string | null | undefined;
  children: ReactNode;
}) {
  if (!id) return <>{children}</>;
  return (
    <Link to={recordPath[kind](id)} className="text-button record-link">
      {children}
    </Link>
  );
}

/** Several records of one kind, as links separated by commas. */
export function RecordLinks({
  kind,
  items,
  empty = '—',
}: {
  kind: RecordKind;
  items: { id: string; label: string }[];
  empty?: ReactNode;
}) {
  if (items.length === 0) return <>{empty}</>;
  return (
    <span className="record-links">
      {items.map((item, index) => (
        <span key={item.id}>
          {index > 0 ? ', ' : null}
          <RecordLink kind={kind} id={item.id}>
            {item.label}
          </RecordLink>
        </span>
      ))}
    </span>
  );
}

/** The records one record is tied to, named across its top, each opening that record. */
export function Related({ items }: { items: ([string, ReactNode] | false | null)[] }) {
  const shown = items.filter((item): item is [string, ReactNode] => Array.isArray(item));
  if (shown.length === 0) return null;
  return (
    <dl className="related">
      {shown.map(([term, value]) => (
        <div key={term} className="related__item">
          <dt>{term}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** A customer's request named by its number, fetched once and kept. */
export function RequestLink({ id }: { id: string }) {
  const request = useQuery({
    queryKey: ['sales', 'request', id],
    queryFn: () => api.sourcing.request(id),
    staleTime: 5 * 60_000,
  });
  return (
    <RecordLink kind="request" id={id}>
      {request.data?.number ?? 'Request'}
    </RecordLink>
  );
}
