/**
 * The operating dashboard: outstanding items, and the tasks that advance them.
 *
 * Each task links directly to the screen that performs it. Each outstanding count is
 * the length of a list a service returns; no amount is computed here.
 */

import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';

import { api } from '@/api/client';
import type { HealthState } from '@/api/types';
import {
  Card,
  EmptyState,
  SectionHeader,
  Skeleton,
  StatusChip,
  type Tone,
} from '@/components/primitives';
import { ContextBar, PageHeading, WorkSurface } from '@/components/shell';
import { addressAs, dateTime, humanise } from '@/lib/format';
import { useSession } from '@/lib/session';

const TONE: Record<HealthState, Tone> = {
  ok: 'ok',
  degraded: 'warning',
  failed: 'error',
  unavailable: 'neutral',
};

const STATE_LABEL: Record<HealthState, string> = {
  ok: 'Operational',
  degraded: 'Attention required',
  failed: 'Failed',
  unavailable: 'Unavailable',
};

/** A task, and the permission required to perform it. */
interface Task {
  to: string;
  label: string;
  detail: string;
  permission?: string;
}

const SALES: Task[] = [
  {
    to: '/sales?new=quotation',
    label: 'Prepare a quotation',
    detail: 'Price an offer and save it for issue.',
    permission: 'quotation.manage',
  },
  {
    to: '/register',
    label: 'Record a counter sale',
    detail: 'Direct sale with payment taken at the counter.',
    permission: 'pos.operate',
  },
  {
    to: '/sales?tab=quotations',
    label: 'Issue a quotation or pro forma',
    detail: 'Send an offer, or render it as a pro forma invoice.',
    permission: 'quotation.view',
  },
  {
    to: '/sales?tab=orders',
    label: 'Convert an offer to an order',
    detail: 'Record acceptance and begin fulfilment.',
    permission: 'sales_order.manage',
  },
];

const OPERATIONS: Task[] = [
  {
    to: '/products?new=product',
    label: 'Register a product',
    detail: 'Add an item to the catalogue.',
    permission: 'product.manage',
  },
  {
    to: '/inventory',
    label: 'Record or adjust stock',
    detail: 'Opening balances, adjustments and corrections.',
    permission: 'stock.adjust',
  },
  {
    to: '/inventory?tab=assembly',
    label: 'Assemble an order',
    detail: 'Reserve and stage stock for dispatch.',
    permission: 'stock.view',
  },
  {
    to: '/dispatch',
    label: 'Dispatch and issue a waybill',
    detail: 'Release a consignment and render its waybill.',
    permission: 'dispatch.manage',
  },
];

const FINANCE: Task[] = [
  {
    to: '/finance?tab=receivables',
    label: 'Raise an invoice',
    detail: 'Bill an order, on delivery or in advance.',
    permission: 'sales_invoice.issue',
  },
  {
    to: '/finance?tab=receivables',
    label: 'Record a receipt',
    detail: 'Allocate payment against outstanding invoices.',
    permission: 'receipt.manage',
  },
  {
    to: '/purchases',
    label: 'Raise a purchase order',
    detail: 'Order from a supplier and receive against it.',
    permission: 'purchase_order.manage',
  },
  {
    to: '/documents',
    label: 'Retrieve an issued document',
    detail: 'Quotations, invoices, receipts and waybills.',
    permission: 'document.view',
  },
];

export function Dashboard() {
  const { actor, business, can } = useSession();

  const permitted = (tasks: Task[]) =>
    tasks.filter((task) => !task.permission || can(task.permission));

  return (
    <>
      <ContextBar
        trail={['Dashboard']}
        actions={
          can('business.view') ? (
            <Link to="/settings" className="button button--secondary button--compact">
              Settings
            </Link>
          ) : null
        }
      />
      <WorkSurface>
        <PageHeading
          title={`Good day, ${addressAs(actor?.full_name)}`}
          detail={business?.name ?? ''}
        />

        <Attention />

        <TaskGroup title="Sales" detail="Quotations, counter sales and orders." tasks={permitted(SALES)} />
        <TaskGroup
          title="Products and inventory"
          detail="The catalogue, stock held, and fulfilment."
          tasks={permitted(OPERATIONS)}
        />
        <TaskGroup
          title="Finance and documents"
          detail="Billing, collection, procurement and issued documents."
          tasks={permitted(FINANCE)}
        />

        {can('health.view') ? <Platform /> : null}
        {can('audit.view') ? <RecentActivity /> : null}
      </WorkSurface>
    </>
  );
}

/* ================================================================= the tasks */

function TaskGroup({ title, detail, tasks }: { title: string; detail: string; tasks: Task[] }) {
  if (tasks.length === 0) return null;
  return (
    <div className="stack gap-4">
      <SectionHeader title={title} detail={detail} />
      <div className="tasks">
        {tasks.map((task) => (
          <Link key={`${task.to}${task.label}`} to={task.to} className="task">
            <span className="task__label">{task.label}</span>
            <span className="task__detail">{task.detail}</span>
          </Link>
        ))}
      </div>
    </div>
  );
}

/* =============================================================== the queues */

function Queue({
  label,
  count,
  detail,
  to,
  tone,
}: {
  label: string;
  count: number;
  detail: string;
  to: string;
  tone: Tone;
}) {
  if (count === 0) return null;
  return (
    <Link to={to} className="queue">
      <StatusChip tone={tone}>{count}</StatusChip>
      <span className="queue__text">
        <span className="queue__label">{label}</span>
        <span className="queue__detail">{detail}</span>
      </span>
    </Link>
  );
}

/** Outstanding work. A queue holding nothing is not shown. */
function Attention() {
  const { can } = useSession();

  const sales = useQuery({
    queryKey: ['quotations', 'summary'],
    queryFn: () => api.quotations.summary(),
    enabled: can('quotation.view'),
  });

  const orders = useQuery({
    queryKey: ['orders', 'open'],
    queryFn: () => api.orders.list(undefined, 100),
    enabled: can('sales_order.manage'),
  });

  const low = useQuery({
    queryKey: ['inventory', 'low-stock'],
    queryFn: () => api.inventory.lowStock(),
    enabled: can('stock.view'),
  });

  const invoices = useQuery({
    queryKey: ['receivables', 'open'],
    queryFn: () => api.receivables.invoices({ open_only: true }),
    enabled: can('receivable.view'),
  });

  const counts = sales.data?.counts ?? {};
  const inProgress = (orders.data ?? []).filter(
    (order) => order.state === 'open' || order.state === 'partially_fulfilled',
  );
  const loading = sales.isLoading || orders.isLoading || low.isLoading || invoices.isLoading;

  const queues = [
    {
      label: 'Quotations awaiting approval',
      count: sales.data?.awaiting_approval ?? 0,
      detail: 'A discount or margin exceeds its limit.',
      to: '/sales?tab=quotations',
      tone: 'warning' as Tone,
    },
    {
      label: 'Quotations in draft',
      count: counts['draft'] ?? 0,
      detail: 'Prepared but not yet issued.',
      to: '/sales?tab=quotations',
      tone: 'neutral' as Tone,
    },
    {
      label: 'Quotations issued',
      count: counts['issued'] ?? 0,
      detail: 'Awaiting the customer’s decision.',
      to: '/sales?tab=quotations',
      tone: 'info' as Tone,
    },
    {
      label: 'Requests not yet quoted',
      count: sales.data?.open_requests ?? 0,
      detail: 'Enquiries received and not yet priced.',
      to: '/sales?tab=requests',
      tone: 'warning' as Tone,
    },
    {
      label: 'Orders in fulfilment',
      count: inProgress.length,
      detail: 'Accepted and not yet complete.',
      to: '/sales?tab=orders',
      tone: 'info' as Tone,
    },
    {
      label: 'Items at or below reorder level',
      count: low.data?.length ?? 0,
      detail: 'Replenishment required.',
      to: '/inventory',
      tone: 'warning' as Tone,
    },
    {
      label: 'Invoices outstanding',
      count: invoices.data?.length ?? 0,
      detail: 'Amounts due from customers.',
      to: '/finance?tab=receivables',
      tone: 'warning' as Tone,
    },
  ].filter((queue) => queue.count > 0);

  return (
    <div className="stack gap-4">
      <SectionHeader title="Requires attention" detail="Drawn from the records." />
      {loading ? (
        <Card flush>
          <div style={{ padding: 'var(--space-5)' }}>
            <Skeleton rows={3} height={18} />
          </div>
        </Card>
      ) : queues.length === 0 ? (
        <Card>
          <p className="muted">Nothing is outstanding.</p>
        </Card>
      ) : (
        <div className="queues">
          {queues.map((queue) => (
            <Queue key={queue.label} {...queue} />
          ))}
        </div>
      )}
    </div>
  );
}

function Platform() {
  const health = useQuery({
    queryKey: ['health', 'detail'],
    queryFn: api.platform.healthDetail,
    refetchInterval: 60_000,
  });

  const unwell = health.data && health.data.state !== 'ok';
  if (health.isLoading || !health.data) return null;

  return (
    <div className="stack gap-4">
      <SectionHeader
        title="Platform state"
        detail="Service, database, storage, network, backup and background work."
        actions={
          <StatusChip tone={TONE[health.data.state]}>{STATE_LABEL[health.data.state]}</StatusChip>
        }
      />
      {unwell ? (
        <Card flush>
          <div className="table-frame">
            <table className="table table--compact">
              <thead>
                <tr>
                  <th style={{ width: '22%' }}>Check</th>
                  <th style={{ width: '14%' }}>State</th>
                  <th>Detail</th>
                </tr>
              </thead>
              <tbody>
                {health.data.checks
                  .filter((check) => check.state !== 'ok')
                  .map((check) => (
                    <tr key={check.name}>
                      <td>{check.name}</td>
                      <td>
                        <StatusChip tone={TONE[check.state]}>{STATE_LABEL[check.state]}</StatusChip>
                      </td>
                      <td className="table__cell--wrap muted">{check.detail}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        </Card>
      ) : (
        <Card>
          <p className="muted">
            All checks passed. <Link to="/settings">Settings</Link> holds the detail and backups.
          </p>
        </Card>
      )}
    </div>
  );
}

function RecentActivity() {
  const audit = useQuery({
    queryKey: ['audit', 'recent'],
    queryFn: () => api.platform.audit({ limit: 8 }),
  });

  return (
    <div className="stack gap-4">
      <SectionHeader
        title="Recent activity"
        detail="Drawn from the audit trail, which is append-only."
        actions={
          <Link to="/settings/audit" className="button button--plain button--compact">
            View the full trail
          </Link>
        }
      />
      <Card flush>
        {audit.isLoading ? (
          <div style={{ padding: 'var(--space-5)' }}>
            <Skeleton rows={5} height={16} />
          </div>
        ) : audit.data && audit.data.items.length > 0 ? (
          <div className="table-frame">
            <table className="table table--compact">
              <thead>
                <tr>
                  <th style={{ width: '18%' }}>When</th>
                  <th style={{ width: '16%' }}>Who</th>
                  <th style={{ width: '24%' }}>Action</th>
                  <th>Record</th>
                </tr>
              </thead>
              <tbody>
                {audit.data.items.map((event) => (
                  <tr key={event.id}>
                    <td className="muted">{dateTime(event.occurred_at)}</td>
                    <td>{event.actor_username ?? <span className="muted">System</span>}</td>
                    <td>{humanise(event.action)}</td>
                    <td className="table__cell--wrap">
                      {event.entity_label ?? humanise(event.entity_type)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState
            title="No activity recorded"
            detail="Entries appear here as records are created and amended."
          />
        )}
      </Card>
    </div>
  );
}
