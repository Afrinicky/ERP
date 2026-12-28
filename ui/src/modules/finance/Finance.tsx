/**
 * Financial Management.
 *
 * The command centre, treasury, receivables, expenses, debt and loans, reconciliation, and the
 * ledger's own views: the position, the chart, the journal, the statements and the
 * accounting calendar. Each reads from the same posted entries, so no figure here is
 * maintained separately from the record it summarises.
 */

import { useState } from 'react';

import { Button, Tabs } from '@/components/primitives';
import { ContextBar, PageHeading, WorkSurface } from '@/components/shell';
import { useSession } from '@/lib/session';
import { useView } from '@/lib/view';

import { ChartOfAccounts } from './ChartOfAccounts';
import { CommandCentre } from './CommandCentre';
import { Expenses } from './Expenses';
import { Financing } from './Financing';
import { OrderFiles } from './OrderFiles';
import { Receivables } from './Receivables';
import { Reconciliation } from './Reconciliation';
import { Treasury } from './Treasury';
import { FinanceOverview } from './FinanceOverview';
import { FinancialStatements } from './FinancialStatements';
import { JournalRegister } from './JournalRegister';
import { AccountingCalendar } from './AccountingCalendar';

type View =
  | 'command'
  | 'overview'
  | 'orders'
  | 'treasury'
  | 'receivables'
  | 'expenses'
  | 'financing'
  | 'reconciliation'
  | 'accounts'
  | 'journal'
  | 'statements'
  | 'calendar';

const NAMES = [
  'command',
  'overview',
  'orders',
  'treasury',
  'receivables',
  'expenses',
  'financing',
  'reconciliation',
  'accounts',
  'journal',
  'statements',
  'calendar',
] as const satisfies readonly View[];

const VIEWS: { id: View; label: string; permission?: string }[] = [
  { id: 'command', label: 'Overview', permission: 'report.view' },
  { id: 'overview', label: 'Balances' },
  { id: 'orders', label: 'Orders', permission: 'report.view' },
  { id: 'treasury', label: 'Cash & bank', permission: 'journal.view' },
  { id: 'receivables', label: 'Invoices & receipts', permission: 'receivable.view' },
  { id: 'expenses', label: 'Expenses', permission: 'expense.manage' },
  { id: 'financing', label: 'Loans', permission: 'loan.view' },
  { id: 'reconciliation', label: 'Reconciliation', permission: 'reconciliation.manage' },
  { id: 'accounts', label: 'Accounts', permission: 'account.view' },
  { id: 'journal', label: 'Journal', permission: 'journal.view' },
  { id: 'statements', label: 'Statements', permission: 'report.view' },
  { id: 'calendar', label: 'Periods', permission: 'account.view' },
];


export function Finance() {
  const { can } = useSession();
  const [view, setView] = useView<View>(NAMES, can('report.view') ? 'command' : 'overview');
  // The view's primary action lives in the context bar, where every other module
  // puts it, rather than inside the filter card where it competed with the filters
  // and never quite aligned with them. The request is passed down and consumed.
  const [request, setRequest] = useState(false);
  const available = VIEWS.filter((item) => !item.permission || can(item.permission));

  const action =
    view === 'journal' && can('journal.post')
      ? 'New journal'
      : view === 'accounts' && can('account.manage')
        ? 'New account'
        : null;

  const show = (next: View) => {
    setRequest(false);
    setView(next);
  };

  return (
    <>
      <ContextBar
        trail={['Finance', labelFor(view)]}
        actions={
          action ? (
            <Button tone="primary" size="compact" onClick={() => setRequest(true)}>
              {action}
            </Button>
          ) : undefined
        }
      />

      <WorkSurface>
        <PageHeading title="Finance" />

        <Tabs
          items={available.map(({ id, label }) => ({ id, label }))}
          active={view}
          onChange={show}
        />

        {view === 'command' ? <CommandCentre /> : null}
        {view === 'overview' ? <FinanceOverview /> : null}
        {view === 'orders' ? <OrderFiles /> : null}
        {view === 'treasury' ? <Treasury /> : null}
        {view === 'receivables' ? <Receivables /> : null}
        {view === 'expenses' ? <Expenses /> : null}
        {view === 'financing' ? <Financing /> : null}
        {view === 'reconciliation' ? <Reconciliation /> : null}
        {view === 'accounts' ? (
          <ChartOfAccounts requested={request} onHandled={() => setRequest(false)} />
        ) : null}
        {view === 'journal' ? (
          <JournalRegister requested={request} onHandled={() => setRequest(false)} />
        ) : null}
        {view === 'statements' ? <FinancialStatements /> : null}
        {view === 'calendar' ? <AccountingCalendar /> : null}
      </WorkSurface>
    </>
  );
}

function labelFor(view: View): string {
  return VIEWS.find((item) => item.id === view)?.label ?? 'Position';
}
