/**
 * The application shell: navigation rail, header, toolbar and command palette.
 *
 * Built for someone who has never been shown the application. The rail holds the
 * everyday destinations under three plain headings, with the occasional ones behind
 * "More"; the header holds one search that reaches every page, action and record, and
 * one "New" menu for the things most often created. Platform state is shown only when
 * something needs attention, and in full from the account menu.
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from 'react';
import { Link, NavLink, useLocation, useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';

import { api, SIGNATURE_REQUIRED } from '@/api/client';
import type { HealthState } from '@/api/types';
import { Mark as BrandMark } from '@/components/brand';
import { ProfileDialog } from '@/components/profile';
import { Icons, type IconName } from '@/components/icons';
import { useBusinesses } from '@/lib/businesses';
import { KIND_NAME, useDetourTarget } from '@/lib/detour';
import { initials, relative } from '@/lib/format';
import { useSession } from '@/lib/session';

/* ============================================================ destinations */

interface Destination {
  to: string;
  label: string;
  icon: IconName;
  permission?: string;
}

interface Group {
  label: string | null;
  items: Destination[];
}

/** The everyday destinations, in the order the work flows. */
const GROUPS: Group[] = [
  { label: null, items: [{ to: '/', label: 'Home', icon: 'dashboard' }] },
  {
    label: 'Sell',
    items: [
      { to: '/sales', label: 'Sales', icon: 'sales', permission: 'quotation.view' },
      { to: '/register', label: 'Point of sale', icon: 'register', permission: 'pos.operate' },
      { to: '/parties', label: 'Customers & suppliers', icon: 'parties', permission: 'customer.view' },
    ],
  },
  {
    label: 'Stock',
    items: [
      { to: '/products', label: 'Products', icon: 'products', permission: 'product.view' },
      { to: '/inventory', label: 'Stock', icon: 'inventory', permission: 'stock.view' },
      { to: '/purchases', label: 'Purchases', icon: 'purchases', permission: 'purchase_order.manage' },
      { to: '/dispatch', label: 'Deliveries', icon: 'dispatch', permission: 'dispatch.view' },
    ],
  },
  {
    label: 'Money',
    items: [
      { to: '/finance', label: 'Finance', icon: 'finance', permission: 'account.view' },
      { to: '/reports', label: 'Reports', icon: 'reports', permission: 'report.view' },
    ],
  },
];

/** The occasional destinations, folded away until wanted. */
const MORE: Destination[] = [
  { to: '/taxation', label: 'Tax', icon: 'taxation', permission: 'tax.view' },
  { to: '/affiliates', label: 'Affiliates', icon: 'affiliates', permission: 'affiliate.view' },
  { to: '/planning', label: 'Planning', icon: 'planning', permission: 'report.view' },
];

const SETTINGS: Destination = {
  to: '/settings',
  label: 'Settings',
  icon: 'settings',
  permission: 'business.view',
};

/** What the "New" menu creates. Each opens the form directly. */
interface Creation {
  to: string;
  label: string;
  icon: IconName;
  permission: string;
  /** How the search names it, where "New …" reads badly. */
  command?: string;
}

const CREATIONS: Creation[] = [
  { to: '/sales?tab=requests&new=request', label: 'Customer request', icon: 'sales', permission: 'rfq.manage' },
  { to: '/sales?new=quotation', label: 'Quotation', icon: 'sales', permission: 'quotation.manage' },
  { to: '/register', label: 'Counter sale', icon: 'register', permission: 'pos.operate' },
  { to: '/purchases?new=order', label: 'Purchase order', icon: 'purchases', permission: 'purchase_order.manage' },
  { to: '/products?new=product', label: 'Product', icon: 'products', permission: 'product.manage' },
  {
    to: '/inventory?new=opening',
    label: 'Stock',
    icon: 'inventory',
    permission: 'stock.adjust',
    command: 'Add stock',
  },
  { to: '/parties?new=customer', label: 'Customer', icon: 'parties', permission: 'customer.manage' },
  { to: '/parties?new=supplier', label: 'Supplier', icon: 'parties', permission: 'supplier.manage' },
];

/** Every page and view the search can open, beyond the rail's own destinations. */
const VIEWS: { to: string; label: string; within: string; permission?: string }[] = [
  { to: '/sales?tab=requests', label: 'Requests', within: 'Sales', permission: 'quotation.view' },
  { to: '/sales?tab=sourcing', label: 'Supplier prices', within: 'Sales', permission: 'quotation.view' },
  { to: '/sales?tab=quotations', label: 'Quotations', within: 'Sales', permission: 'quotation.view' },
  { to: '/sales?tab=orders', label: 'Sales orders', within: 'Sales', permission: 'quotation.view' },
  { to: '/sales?tab=policy', label: 'Pricing rules', within: 'Sales', permission: 'quotation.view' },
  { to: '/inventory?tab=assembly', label: 'Picking', within: 'Stock', permission: 'stock.view' },
  { to: '/inventory?tab=transfers', label: 'Transfers', within: 'Stock', permission: 'stock.view' },
  { to: '/inventory?tab=counts', label: 'Stock counts', within: 'Stock', permission: 'stock.view' },
  { to: '/inventory?tab=expiry', label: 'Expiry', within: 'Stock', permission: 'stock.view' },
  { to: '/inventory?tab=ledger', label: 'Stock movements', within: 'Stock', permission: 'stock.view' },
  { to: '/purchases?tab=receipts', label: 'Goods received', within: 'Purchases', permission: 'purchase_order.manage' },
  { to: '/purchases?tab=invoices', label: 'Supplier bills', within: 'Purchases', permission: 'purchase_order.manage' },
  { to: '/purchases?tab=payables', label: 'Supplier payments', within: 'Purchases', permission: 'purchase_order.manage' },
  { to: '/finance?tab=receivables', label: 'Invoices and receipts', within: 'Finance', permission: 'receivable.view' },
  { to: '/finance?tab=expenses', label: 'Expenses', within: 'Finance', permission: 'expense.manage' },
  { to: '/finance?tab=treasury', label: 'Cash and bank', within: 'Finance', permission: 'journal.view' },
  { to: '/finance?tab=statements', label: 'Financial statements', within: 'Finance', permission: 'report.view' },
  { to: '/finance?tab=accounts', label: 'Chart of accounts', within: 'Finance', permission: 'account.view' },
  { to: '/settings/documents', label: 'Documents', within: 'Settings', permission: 'document.view' },
  { to: '/settings/documents?tab=issued', label: 'Issued documents', within: 'Settings', permission: 'document.view' },
  { to: '/settings/users', label: 'Users', within: 'Settings', permission: 'user.view' },
  { to: '/settings/import', label: 'Import', within: 'Settings', permission: 'product.view' },
  { to: '/settings/backup', label: 'Backup and restore', within: 'Settings', permission: 'health.view' },
];

const RAIL_KEY = 'nickland.rail';
const MORE_KEY = 'nickland.rail.more';

function remembered(key: string, value: string): boolean {
  try {
    return window.localStorage.getItem(key) === value;
  } catch {
    return false;
  }
}

function remember(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // A remembered preference is a convenience; its absence changes nothing.
  }
}

/* ================================================================== shell */

export function Shell({ children }: { children: ReactNode }) {
  const { business, can } = useSession();
  const location = useLocation();
  const [collapsed, setCollapsed] = useState(() => remembered(RAIL_KEY, 'collapsed'));
  const [searching, setSearching] = useState(false);

  useEffect(() => remember(RAIL_KEY, collapsed ? 'collapsed' : 'expanded'), [collapsed]);

  /* Ctrl+K or / opens the search from anywhere. */
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const typing =
        event.target instanceof HTMLElement &&
        (event.target.isContentEditable ||
          ['INPUT', 'TEXTAREA', 'SELECT'].includes(event.target.tagName));
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        setSearching(true);
      } else if (event.key === '/' && !typing) {
        event.preventDefault();
        setSearching(true);
      }
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, []);

  const permitted = (item: { permission?: string }) => !item.permission || can(item.permission);
  const more = MORE.filter(permitted);
  const inMore = more.some((item) => location.pathname.startsWith(item.to));

  return (
    <div className="shell" data-rail={collapsed ? 'collapsed' : 'expanded'}>
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <nav className="rail" id="main-navigation" aria-label="Main navigation">
        {/* The toggle sits beside the wordmark: the pilot found one at the foot of the rail unfindable. */}
        <div className="rail__brand">
          <span className="rail__mark">
            <BrandMark size={26} onDark title="Nickland" />
          </span>
          <span className="rail__wordmark">
            <span className="rail__product">{business?.name ?? 'Nickland ERP'}</span>
            <span className="rail__edition">Nickland ERP</span>
          </span>
          <button
            type="button"
            className="rail__toggle"
            onClick={() => setCollapsed((current) => !current)}
            aria-expanded={!collapsed}
            aria-controls="main-navigation"
            aria-label={collapsed ? 'Expand menu' : 'Collapse menu'}
            title={collapsed ? 'Expand menu' : 'Collapse menu'}
          >
            {collapsed ? <Icons.expand /> : <Icons.collapse />}
          </button>
        </div>

        <div className="rail__nav">
          {GROUPS.map((group) => {
            const items = group.items.filter(permitted);
            if (items.length === 0) return null;
            return (
              <div className="rail__group" key={group.label ?? 'home'}>
                {group.label ? <p className="rail__group-label">{group.label}</p> : null}
                {items.map((item) => (
                  <RailLink key={item.to} item={item} collapsed={collapsed} />
                ))}
              </div>
            );
          })}

          {more.length > 0 ? <MoreGroup items={more} collapsed={collapsed} active={inMore} /> : null}
        </div>

        <div className="rail__foot">
          {permitted(SETTINGS) ? <RailLink item={SETTINGS} collapsed={collapsed} /> : null}
        </div>
      </nav>

      <header className="header">
        <button type="button" className="header__search" onClick={() => setSearching(true)}>
          <Icons.search />
          <span className="header__search-text">Search or go to…</span>
          <kbd className="header__kbd">Ctrl K</kbd>
        </button>

        <div className="grow" />

        <SystemNotice />
        <NewMenu />
        <AccountMenu />
      </header>

      <main className="main" id="main-content" tabIndex={-1}>
        {children}
      </main>

      {searching ? <CommandPalette onClose={() => setSearching(false)} /> : null}
    </div>
  );
}

function RailLink({ item, collapsed }: { item: Destination; collapsed: boolean }) {
  const Icon = Icons[item.icon];
  return (
    <NavLink
      to={item.to}
      end={item.to === '/'}
      className="rail__item"
      title={collapsed ? item.label : undefined}
    >
      <span className="rail__icon">
        <Icon />
      </span>
      <span className="rail__label">{item.label}</span>
    </NavLink>
  );
}

function MoreGroup({
  items,
  collapsed,
  active,
}: {
  items: Destination[];
  collapsed: boolean;
  active: boolean;
}) {
  const [open, setOpen] = useState(() => active || remembered(MORE_KEY, 'open'));
  useEffect(() => {
    if (active) setOpen(true);
  }, [active]);
  useEffect(() => remember(MORE_KEY, open ? 'open' : 'closed'), [open]);

  return (
    <div className="rail__group">
      <button
        type="button"
        className="rail__item rail__more"
        aria-expanded={open}
        onClick={() => setOpen((current) => !current)}
        title={collapsed ? 'More' : undefined}
      >
        <span className="rail__icon">
          <Icons.more />
        </span>
        <span className="rail__label">More</span>
        <span className="rail__chevron" aria-hidden="true">
          <Icons.chevronDown />
        </span>
      </button>
      {open ? items.map((item) => <RailLink key={item.to} item={item} collapsed={collapsed} />) : null}
    </div>
  );
}

/* ================================================================= menus */

/**
 * A button that opens a menu below it. The menu closes on a choice, on Escape, or on
 * a click elsewhere, and returns focus to its button.
 */
function useMenu() {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const location = useLocation();

  useEffect(() => setOpen(false), [location.pathname, location.search]);

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: MouseEvent) => {
      if (root.current && !root.current.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onPointer);
    const first = root.current?.querySelector<HTMLElement>('[role="menuitem"]');
    first?.focus();
    return () => document.removeEventListener('mousedown', onPointer);
  }, [open]);

  const onKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (!open) return;
    const items = Array.from(
      root.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [],
    );
    const index = items.indexOf(document.activeElement as HTMLElement);
    if (event.key === 'Escape') {
      event.preventDefault();
      setOpen(false);
      trigger.current?.focus();
    } else if (event.key === 'ArrowDown') {
      event.preventDefault();
      items[(index + 1) % items.length]?.focus();
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      items[(index - 1 + items.length) % items.length]?.focus();
    }
  };

  return { open, setOpen, root, trigger, onKeyDown };
}

function NewMenu() {
  const { can } = useSession();
  const menu = useMenu();
  const choices = CREATIONS.filter((choice) => can(choice.permission));
  if (choices.length === 0) return null;

  return (
    <div className="menu" ref={menu.root} onKeyDown={menu.onKeyDown}>
      <button
        type="button"
        ref={menu.trigger}
        className="button button--primary header__new"
        aria-haspopup="menu"
        aria-expanded={menu.open}
        onClick={() => menu.setOpen((current) => !current)}
      >
        <Icons.plus />
        New
      </button>
      {menu.open ? (
        <div className="menu__panel menu__panel--end" role="menu" aria-label="Create">
          {choices.map((choice) => {
            const Icon = Icons[choice.icon];
            return (
              <Link key={choice.to} to={choice.to} role="menuitem" className="menu__item">
                <span className="menu__icon">
                  <Icon />
                </span>
                {choice.label}
              </Link>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}

function AccountMenu() {
  const { actor, signOut, can } = useSession();
  const { businesses, canAdd, switchBusiness } = useBusinesses();
  const several = businesses.length > 1;
  const menu = useMenu();
  const [profileOpen, setProfileOpen] = useState(false);
  useEffect(() => {
    const open = () => setProfileOpen(true);
    window.addEventListener(SIGNATURE_REQUIRED, open);
    return () => window.removeEventListener(SIGNATURE_REQUIRED, open);
  }, []);
  const role = actor?.role_codes.map((code) => code.replace(/_/g, ' ')).join(', ') ?? '';

  return (
    <div className="menu" ref={menu.root} onKeyDown={menu.onKeyDown}>
      <button
        type="button"
        ref={menu.trigger}
        className="header__identity"
        aria-haspopup="menu"
        aria-expanded={menu.open}
        aria-label={`Account: ${actor?.full_name ?? ''}`}
        onClick={() => menu.setOpen((current) => !current)}
      >
        <span className="header__initials" aria-hidden="true">
          {initials(actor?.full_name ?? '')}
        </span>
        <span className="header__identity-body">
          <span className="header__identity-name">{actor?.full_name}</span>
          <span className="header__identity-role">{role}</span>
        </span>
        <Icons.chevronDown />
      </button>
      {menu.open ? (
        <div className="menu__panel menu__panel--end menu__panel--wide" role="menu" aria-label="Account">
          <div className="menu__heading">
            <span className="menu__name">{actor?.full_name}</span>
            <span className="menu__role">{role}</span>
          </div>
          <SystemSummary />
          <div className="menu__rule" role="separator" />
          <button
            type="button"
            role="menuitem"
            className="menu__item"
            onClick={() => {
              menu.setOpen(false);
              setProfileOpen(true);
            }}
          >
            <span className="menu__icon">
              <Icons.profile />
            </span>
            My profile and signature
          </button>
          {can('business.view') ? (
            <Link to="/settings" role="menuitem" className="menu__item">
              <span className="menu__icon">
                <Icons.settings />
              </span>
              Settings
            </Link>
          ) : null}
          {several || canAdd ? (
            <button type="button" role="menuitem" className="menu__item" onClick={switchBusiness}>
              <span className="menu__icon">
                <Icons.switchBusiness />
              </span>
              {several ? 'Switch business' : 'Add a business'}
            </button>
          ) : null}
          <button
            type="button"
            role="menuitem"
            className="menu__item"
            onClick={() => void signOut()}
          >
            <span className="menu__icon">
              <Icons.signOut />
            </span>
            Sign out
          </button>
        </div>
      ) : null}
      {profileOpen ? <ProfileDialog onClose={() => setProfileOpen(false)} /> : null}
    </div>
  );
}

/* ========================================================= platform state */

const MODE_LABEL: Record<string, string> = {
  standalone: 'This computer only',
  lan_host: 'Network host',
  lan_client: 'Network client',
};

function useHealth() {
  const { can } = useSession();
  const detailed = can('health.view');
  return useQuery({
    queryKey: ['health', detailed],
    queryFn: () => (detailed ? api.platform.healthDetail() : api.platform.health()),
    refetchInterval: 60_000,
    staleTime: 30_000,
  });
}

function useOpenPeriod() {
  const { can } = useSession();
  return useQuery({
    queryKey: ['ledger', 'summary'],
    queryFn: () => api.financialReports.summary(),
    enabled: can('account.view'),
    staleTime: 60_000,
  });
}

/** Deployment, database, backup and accounting period, listed in the account menu. */
function SystemSummary() {
  const { can } = useSession();
  const report = useHealth().data;
  const period = useOpenPeriod().data?.open_period_label;
  const check = (name: string) => report?.checks.find((item) => item.name === name);
  const database = check('Database');
  const backup = check('Backup');

  const lines: { state: HealthState; text: string }[] = [
    {
      state: report?.state ?? 'unavailable',
      text: MODE_LABEL[report?.deployment_mode ?? ''] ?? 'This computer only',
    },
    {
      state: database?.state ?? 'unavailable',
      text: database?.state === 'ok' ? 'Database connected' : 'Database unavailable',
    },
  ];
  if (backup) {
    lines.push({
      state: backup.state,
      text:
        backup.state === 'ok'
          ? `Backed up ${relative(String(backup.measurements.taken_at ?? ''))}`
          : 'No recent backup',
    });
  }
  if (can('account.view')) {
    lines.push({
      state: period ? 'ok' : 'degraded',
      text: period ? `Period ${period}` : 'No open accounting period',
    });
  }

  return (
    <ul className="menu__status" aria-label="System">
      {lines.map((line) => (
        <li key={line.text}>
          <span className={`state-dot state-dot--${line.state}`} aria-hidden="true" />
          {line.text}
        </li>
      ))}
    </ul>
  );
}

/** Shown in the header only when something needs the operator's attention. */
function SystemNotice() {
  const { can } = useSession();
  const report = useHealth().data;
  const summary = useOpenPeriod();
  const backup = report?.checks.find((item) => item.name === 'Backup');
  const database = report?.checks.find((item) => item.name === 'Database');

  let notice: { text: string; to: string; tone: 'warning' | 'error' } | null = null;
  if (database && database.state !== 'ok') {
    notice = { text: 'Database problem', to: '/settings/health', tone: 'error' };
  } else if (can('account.view') && summary.isSuccess && !summary.data?.open_period_label) {
    notice = { text: 'No open period', to: '/finance?tab=calendar', tone: 'warning' };
  } else if (backup && backup.state !== 'ok' && can('health.view')) {
    notice = { text: 'Back up now', to: '/settings/backup', tone: 'warning' };
  }
  if (!notice) return null;

  return (
    <Link to={notice.to} className={`header__notice header__notice--${notice.tone}`}>
      <span className={`state-dot state-dot--${notice.tone === 'error' ? 'failed' : 'degraded'}`} aria-hidden="true" />
      {notice.text}
    </Link>
  );
}

/* ======================================================== command palette */

interface Entry {
  key: string;
  section: string;
  label: string;
  detail?: string;
  icon: IconName;
  to: string;
}

function useDebounced<T>(value: T, delay: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(value), delay);
    return () => window.clearTimeout(timer);
  }, [value, delay]);
  return settled;
}

function matches(text: string, term: string): boolean {
  const haystack = text.toLowerCase();
  return term
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((word) => haystack.includes(word));
}

/**
 * One search for everything: the pages, the things that can be created, and the
 * products and customers on record. Opened from the header or with Ctrl+K.
 */
function CommandPalette({ onClose }: { onClose: () => void }) {
  const { can } = useSession();
  const navigate = useNavigate();
  const [term, setTerm] = useState('');
  const [cursor, setCursor] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const settled = useDebounced(term.trim(), 180);
  const searching = settled.length >= 2;

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    input.current?.focus();
    return () => previous?.focus?.();
  }, []);

  const products = useQuery({
    queryKey: ['palette', 'products', settled],
    queryFn: () => api.catalogue.search({ term: settled, limit: 5 }),
    enabled: searching && can('product.view'),
  });
  const parties = useQuery({
    queryKey: ['palette', 'parties', settled],
    queryFn: () => api.parties.search({ term: settled, limit: 5 }),
    enabled: searching && can('customer.view'),
  });

  const entries = useMemo<Entry[]>(() => {
    const permitted = (item: { permission?: string }) => !item.permission || can(item.permission);
    const query = term.trim();

    const create: Entry[] = CREATIONS.filter(permitted).map((item) => ({
      key: `new-${item.to}`,
      section: 'Create',
      label: item.command ?? `New ${item.label.toLowerCase()}`,
      icon: item.icon,
      to: item.to,
    }));

    const pages: Entry[] = [
      ...GROUPS.flatMap((group) => group.items),
      ...MORE,
      SETTINGS,
    ]
      .filter(permitted)
      .map((item) => ({
        key: `go-${item.to}`,
        section: 'Go to',
        label: item.label,
        icon: item.icon,
        to: item.to,
      }));

    const views: Entry[] = VIEWS.filter(permitted).map((item) => ({
      key: `view-${item.to}`,
      section: 'Go to',
      label: item.label,
      detail: item.within,
      icon: 'chevronRight',
      to: item.to,
    }));

    if (!query) return [...create, ...pages];

    const found: Entry[] = [
      ...create.filter((entry) => matches(entry.label, query)),
      ...[...pages, ...views].filter((entry) =>
        matches(`${entry.label} ${entry.detail ?? ''}`, query),
      ),
    ];

    if (searching) {
      for (const product of products.data?.items ?? []) {
        found.push({
          key: `product-${product.id}`,
          section: 'Products',
          label: product.name,
          detail: product.sku,
          icon: 'products',
          to: `/products?open=${product.id}`,
        });
      }
      for (const party of parties.data?.items ?? []) {
        const roles = [
          party.is_customer ? 'Customer' : null,
          party.is_supplier ? 'Supplier' : null,
          party.is_affiliate ? 'Affiliate' : null,
        ]
          .filter(Boolean)
          .join(', ');
        found.push({
          key: `party-${party.id}`,
          section: 'Customers & suppliers',
          label: party.name,
          detail: roles,
          icon: 'parties',
          to: `/parties?open=${party.id}`,
        });
      }
    }
    return found;
  }, [term, can, searching, products.data, parties.data]);

  useEffect(() => setCursor(0), [term]);

  useEffect(() => {
    list.current
      ?.querySelector<HTMLElement>(`[data-index="${cursor}"]`)
      ?.scrollIntoView({ block: 'nearest' });
  }, [cursor]);

  const choose = useCallback(
    (entry: Entry | undefined) => {
      if (!entry) return;
      onClose();
      navigate(entry.to);
    },
    [navigate, onClose],
  );

  const onKeyDown = (event: ReactKeyboardEvent) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      onClose();
    } else if (event.key === 'ArrowDown') {
      event.preventDefault();
      setCursor((current) => Math.min(current + 1, entries.length - 1));
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setCursor((current) => Math.max(current - 1, 0));
    } else if (event.key === 'Enter') {
      event.preventDefault();
      choose(entries[cursor]);
    }
  };

  const sections = entries.reduce<{ name: string; items: { entry: Entry; index: number }[] }[]>(
    (accumulated, entry, index) => {
      const last = accumulated[accumulated.length - 1];
      if (last && last.name === entry.section) last.items.push({ entry, index });
      else accumulated.push({ name: entry.section, items: [{ entry, index }] });
      return accumulated;
    },
    [],
  );
  const loading = searching && (products.isFetching || parties.isFetching);

  return (
    <div className="palette-backdrop" onMouseDown={onClose}>
      <div
        className="palette"
        role="dialog"
        aria-modal="true"
        aria-label="Search"
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={onKeyDown}
      >
        <div className="palette__field">
          <Icons.search />
          <input
            ref={input}
            className="palette__input"
            value={term}
            onChange={(event) => setTerm(event.target.value)}
            placeholder="Search pages, products, customers…"
            role="combobox"
            aria-expanded="true"
            aria-controls="palette-results"
            aria-activedescendant={entries[cursor] ? `palette-${cursor}` : undefined}
            aria-autocomplete="list"
            spellCheck={false}
          />
          <kbd className="palette__kbd">Esc</kbd>
        </div>
        <div className="palette__results" id="palette-results" role="listbox" ref={list}>
          {sections.map((section) => (
            <div key={section.name} className="palette__section" role="group" aria-label={section.name}>
              <p className="palette__section-name">{section.name}</p>
              {section.items.map(({ entry, index }) => {
                const Icon = Icons[entry.icon];
                return (
                  <div
                    key={entry.key}
                    id={`palette-${index}`}
                    data-index={index}
                    role="option"
                    aria-selected={index === cursor}
                    className="palette__option"
                    onMouseMove={() => setCursor(index)}
                    onClick={() => choose(entry)}
                  >
                    <span className="palette__icon">
                      <Icon />
                    </span>
                    <span className="palette__label">{entry.label}</span>
                    {entry.detail ? <span className="palette__detail">{entry.detail}</span> : null}
                  </div>
                );
              })}
            </div>
          ))}
          {entries.length === 0 && !loading ? (
            <p className="palette__empty">No matches for “{term.trim()}”</p>
          ) : null}
          {loading && entries.length === 0 ? <p className="palette__empty">Searching…</p> : null}
        </div>
      </div>
    </div>
  );
}

/* ============================================================ page chrome */

/**
 * The page's toolbar: where the operator is, a way back up, and the page's actions.
 * The first step of a deeper trail leads back to the module's own first view.
 */
/**
 * Shown while the operator has stepped out of a form to add something it needs: what
 * they are adding, for what, and the way back to the form as they left it.
 */
function DetourBar() {
  const detour = useDetourTarget();
  if (!detour) return null;
  return (
    <div className="detour-bar" role="status">
      <span className="detour-bar__text">
        Adding a {KIND_NAME[detour.record.kind]} for <strong>{detour.record.from}</strong>
      </span>
      <button type="button" className="detour-bar__back" onClick={detour.back}>
        <Icons.back />
        Back to {detour.record.from}
      </button>
    </div>
  );
}

export function ContextBar({ trail, actions }: { trail: string[]; actions?: ReactNode }) {
  const location = useLocation();
  const root = `/${location.pathname.split('/')[1] ?? ''}`;
  const deep = trail.length > 1;

  return (
    <>
    <DetourBar />
    <div className="context-bar">
      <nav className="breadcrumb" aria-label="Breadcrumb">
        {trail.map((item, index) => {
          const last = index === trail.length - 1;
          return (
            <span key={`${item}-${index}`} className="breadcrumb__step">
              {index > 0 ? (
                <span className="breadcrumb__separator" aria-hidden="true">
                  <Icons.chevronRight />
                </span>
              ) : null}
              {index === 0 && deep ? (
                <Link to={root} className="breadcrumb__item breadcrumb__link">
                  {item}
                </Link>
              ) : (
                <span
                  className={`breadcrumb__item${last ? ' breadcrumb__item--current' : ''}`}
                  aria-current={last ? 'page' : undefined}
                >
                  {item}
                </span>
              )}
            </span>
          );
        })}
      </nav>
      {actions ? <div className="context-bar__actions">{actions}</div> : null}
    </div>
    </>
  );
}

export function WorkSurface({ children }: { children: ReactNode }) {
  const location = useLocation();
  useEffect(() => {
    document.querySelector('.work-surface')?.scrollTo({ top: 0 });
  }, [location.pathname]);
  return (
    <div className="work-surface">
      <div className="work-surface__inner">{children}</div>
    </div>
  );
}

/** The page's title. What the page is for is said by its title and its actions. */
export function PageHeading({ title, actions }: { title: string; actions?: ReactNode }) {
  return (
    <div className="page-heading">
      <h1 className="page-heading__title">{title}</h1>
      {actions ? <div className="page-heading__actions">{actions}</div> : null}
    </div>
  );
}
