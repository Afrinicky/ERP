/**
 * Home: the day's starting point.
 *
 * Three things, in the order a newcomer needs them: the common actions, a short
 * checklist that sets the business up, and what is waiting to be done. Each count is
 * the length of a list a service returns; no amount is computed here.
 */

import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';

import { api } from '@/api/client';
import { Card, EmptyState, Skeleton, type Tone } from '@/components/primitives';
import { Icons, type IconName } from '@/components/icons';
import { WorkSurface } from '@/components/shell';
import { addressAs, dateTime, humanise } from '@/lib/format';
import { useSession } from '@/lib/session';

/* ================================================================ actions */

interface Action {
  to: string;
  label: string;
  icon: IconName;
  permission: string;
}

const ACTIONS: Action[] = [
  { to: '/sales?new=quotation', label: 'New quotation', icon: 'sales', permission: 'quotation.manage' },
  { to: '/register', label: 'Counter sale', icon: 'register', permission: 'pos.operate' },
  { to: '/purchases?new=order', label: 'New purchase order', icon: 'purchases', permission: 'purchase_order.manage' },
  { to: '/purchases?tab=receipts', label: 'Receive goods', icon: 'receive', permission: 'goods_receipt.manage' },
  { to: '/products?new=product', label: 'Add product', icon: 'products', permission: 'product.manage' },
  { to: '/parties?new=customer', label: 'Add customer', icon: 'parties', permission: 'customer.manage' },
];

function greeting(): string {
  const hour = new Date().getHours();
  if (hour < 12) return 'Good morning';
  if (hour < 17) return 'Good afternoon';
  return 'Good evening';
}

export function Dashboard() {
  const { actor, can } = useSession();
  const actions = ACTIONS.filter((action) => can(action.permission));
  const today = new Date().toLocaleDateString(undefined, {
    weekday: 'long',
    day: 'numeric',
    month: 'long',
    year: 'numeric',
  });

  return (
    <>
      <WorkSurface>
        <header className="home-heading">
          <h1 className="page-heading__title">
            {greeting()}, {addressAs(actor?.full_name)}
          </h1>
          <p className="home-heading__date">{today}</p>
        </header>

        {actions.length > 0 ? (
          <nav className="launcher" aria-label="Quick actions">
            {actions.map((action) => {
              const Icon = Icons[action.icon];
              return (
                <Link key={action.to} to={action.to} className="launcher__item">
                  <span className="launcher__icon">
                    <Icon />
                  </span>
                  <span className="launcher__label">{action.label}</span>
                </Link>
              );
            })}
          </nav>
        ) : null}

        <div className="home-columns">
          <div className="stack gap-5">
            <GettingStarted />
            <ToDo />
          </div>
          {can('audit.view') ? <RecentActivity /> : null}
        </div>
      </WorkSurface>
    </>
  );
}

/* ======================================================== getting started */

const SETUP_KEY = 'nickland.getting-started';

interface Step {
  key: string;
  label: string;
  to: string;
  action: string;
  done: boolean;
  permission: string;
}

/** A first-day checklist. It ticks itself from the records and leaves once complete. */
function GettingStarted() {
  const { can } = useSession();
  const [hidden, setHidden] = useState(() => {
    try {
      return window.localStorage.getItem(SETUP_KEY) === 'hidden';
    } catch {
      return false;
    }
  });

  const products = useQuery({
    queryKey: ['home', 'products'],
    queryFn: () => api.catalogue.search({ limit: 1 }),
    enabled: !hidden && can('product.view'),
  });
  const customers = useQuery({
    queryKey: ['home', 'customers'],
    queryFn: () => api.parties.search({ kind: 'customer', limit: 1 }),
    enabled: !hidden && can('customer.view'),
  });
  const suppliers = useQuery({
    queryKey: ['home', 'suppliers'],
    queryFn: () => api.parties.search({ kind: 'supplier', limit: 1 }),
    enabled: !hidden && can('supplier.view'),
  });
  const stock = useQuery({
    queryKey: ['home', 'stock'],
    queryFn: () => api.inventory.positions(),
    enabled: !hidden && can('stock.view'),
  });
  const sales = useQuery({
    queryKey: ['quotations', 'summary'],
    queryFn: () => api.quotations.summary(),
    enabled: !hidden && can('quotation.view'),
  });

  if (hidden) return null;
  const loading = [products, customers, suppliers, stock, sales].some((query) => query.isLoading);
  if (loading) return null;

  const quoted = Object.values(sales.data?.counts ?? {}).some((count) => count > 0);
  const steps: Step[] = [
    {
      key: 'product',
      label: 'Add your first product',
      to: '/products?new=product',
      action: 'Add product',
      done: (products.data?.total ?? 0) > 0,
      permission: 'product.manage',
    },
    {
      key: 'customer',
      label: 'Add a customer',
      to: '/parties?new=customer',
      action: 'Add customer',
      done: (customers.data?.total ?? 0) > 0,
      permission: 'customer.manage',
    },
    {
      key: 'supplier',
      label: 'Add a supplier',
      to: '/parties?new=supplier',
      action: 'Add supplier',
      done: (suppliers.data?.total ?? 0) > 0,
      permission: 'supplier.manage',
    },
    {
      key: 'stock',
      label: 'Add the stock you hold',
      to: '/inventory?new=opening',
      action: 'Add stock',
      done: (stock.data ?? []).length > 0,
      permission: 'stock.adjust',
    },
    {
      key: 'quotation',
      label: 'Send your first quotation',
      to: '/sales?new=quotation',
      action: 'New quotation',
      done: quoted,
      permission: 'quotation.manage',
    },
  ].filter((step) => can(step.permission));

  const complete = steps.filter((step) => step.done).length;
  if (steps.length === 0 || complete === steps.length) return null;
  const next = steps.find((step) => !step.done);

  const dismiss = () => {
    setHidden(true);
    try {
      window.localStorage.setItem(SETUP_KEY, 'hidden');
    } catch {
      // Hidden for this visit only.
    }
  };

  return (
    <section className="checklist" aria-labelledby="checklist-title">
      <header className="checklist__head">
        <h2 id="checklist-title" className="checklist__title">
          Get started
        </h2>
        <span className="checklist__count">
          {complete} of {steps.length} done
        </span>
        <button type="button" className="checklist__dismiss" onClick={dismiss}>
          Hide
        </button>
      </header>
      <div
        className="checklist__progress"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={steps.length}
        aria-valuenow={complete}
        aria-label="Setup progress"
      >
        <span style={{ transform: `scaleX(${complete / steps.length})` }} />
      </div>
      <ol className="checklist__steps">
        {steps.map((step) => (
          <li
            key={step.key}
            className="checklist__step"
            data-done={step.done || undefined}
            data-next={step === next || undefined}
          >
            <span className="checklist__mark" aria-hidden="true">
              {step.done ? <Icons.check /> : null}
            </span>
            <span className="checklist__label">
              {step.label}
              {step.done ? <span className="visually-hidden"> (done)</span> : null}
            </span>
            {!step.done ? (
              <Link
                to={step.to}
                className={`button button--compact ${step === next ? 'button--primary' : 'button--secondary'}`}
              >
                {step.action}
              </Link>
            ) : null}
          </li>
        ))}
      </ol>
    </section>
  );
}

/* ================================================================== to do */

interface Queue {
  label: string;
  count: number;
  to: string;
  tone: Tone;
}

/** Outstanding work. A queue holding nothing is not shown. */
function ToDo() {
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

  const all: Queue[] = [
    { label: 'Quotations to approve', count: sales.data?.awaiting_approval ?? 0, to: '/sales?tab=quotations', tone: 'warning' },
    { label: 'Requests to quote', count: sales.data?.open_requests ?? 0, to: '/sales?tab=requests', tone: 'warning' },
    { label: 'Draft quotations to send', count: counts['draft'] ?? 0, to: '/sales?tab=quotations', tone: 'neutral' },
    { label: 'Quotations awaiting the customer', count: counts['issued'] ?? 0, to: '/sales?tab=quotations', tone: 'info' },
    { label: 'Orders to fulfil', count: inProgress.length, to: '/sales?tab=orders', tone: 'info' },
    { label: 'Products to reorder', count: low.data?.length ?? 0, to: '/inventory', tone: 'warning' },
    { label: 'Invoices to collect', count: invoices.data?.length ?? 0, to: '/finance?tab=receivables', tone: 'warning' },
  ];
  const queues = all.filter((queue) => queue.count > 0);

  return (
    <Card title="To do" flush>
      {loading ? (
        <div className="card__pad">
          <Skeleton rows={3} height={18} />
        </div>
      ) : queues.length === 0 ? (
        <p className="todo__clear">
          <span className="todo__clear-mark" aria-hidden="true">
            <Icons.check />
          </span>
          All caught up
        </p>
      ) : (
        <ul className="todo">
          {queues.map((queue) => (
            <li key={queue.label}>
              <Link to={queue.to} className="todo__item">
                <span className={`todo__count todo__count--${queue.tone}`}>{queue.count}</span>
                <span className="todo__label">{queue.label}</span>
                <span className="todo__chevron" aria-hidden="true">
                  <Icons.chevronRight />
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

/* ======================================================= recent activity */

function RecentActivity() {
  const audit = useQuery({
    queryKey: ['audit', 'recent'],
    queryFn: () => api.platform.audit({ limit: 40 }),
  });
  /* Signing in and out is the trail's business, not the day's work. */
  const events = (audit.data?.items ?? [])
    .filter((event) => !/sign_?(in|out)|session/i.test(event.action))
    .slice(0, 8);

  return (
    <Card
      title="Recent activity"
      actions={
        <Link to="/settings/audit" className="button button--plain button--compact">
          View all
        </Link>
      }
      flush
    >
      {audit.isLoading ? (
        <div className="card__pad">
          <Skeleton rows={5} height={16} />
        </div>
      ) : events.length > 0 ? (
        <ul className="activity">
          {events.map((event) => (
            <li key={event.id} className="activity__item">
              <span className="activity__what">
                {humanise(event.action)}
                <span className="activity__record">
                  {event.entity_label ?? humanise(event.entity_type)}
                </span>
              </span>
              <span className="activity__when">
                {event.actor_username ?? 'System'} · {dateTime(event.occurred_at)}
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState title="No activity yet" />
      )}
    </Card>
  );
}
