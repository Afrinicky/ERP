/**
 * Application root: the business, provisioning, authentication and routing.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { Navigate, Route, Routes, useNavigate } from 'react-router-dom';
import { QueryClientProvider, useQuery, useQueryClient } from '@tanstack/react-query';

import {
  api,
  chooseBusiness,
  forgetBusiness,
  getBusinessKey,
  ServiceError,
  setBusinessGoneHandler,
  ServiceUnreachableError,
} from '@/api/client';
import { Alert, Button, Card, Skeleton, ToastProvider } from '@/components/primitives';
import { Shell } from '@/components/shell';
import { Products } from '@/modules/catalogue/Products';
import { Documents } from '@/modules/documents/Documents';
import { Finance } from '@/modules/finance/Finance';
import { Planning } from '@/modules/planning/Planning';
import { Taxation } from '@/modules/taxation/Taxation';
import { Dashboard } from '@/modules/dashboard/Dashboard';
import { Affiliates } from '@/modules/affiliates/Affiliates';
import { Parties } from '@/modules/parties/Parties';
import { Sales } from '@/modules/sales/Sales';
import { Dispatch } from '@/modules/dispatch/Dispatch';
import { Inventory } from '@/modules/inventory/Inventory';
import { Purchases } from '@/modules/purchases/Purchases';
import { Reports } from '@/modules/reports/Reports';
import { Register } from '@/modules/pos/Register';
import { BusinessPicker } from '@/modules/businesses/BusinessPicker';
import { SetupWizard } from '@/modules/setup/SetupWizard';
import { SignIn } from '@/modules/session/SignIn';
import { Settings } from '@/modules/settings/Settings';
import { BusinessesContext, type BusinessesState, useBusinesses } from '@/lib/businesses';
import { createQueryClient } from '@/lib/queries';
import { resetTheme, SessionProvider, useSession } from '@/lib/session';
import type { BusinessDirectory } from '@/api/types';

export function App() {
  return (
    <ToastProvider>
      <BusinessGate />
    </ToastProvider>
  );
}

/*
 * Each business on the installation is a separate entity (ADR-0011). The window shows
 * one at a time: chosen from the list when there are several, and without asking when
 * there is only one. Each business shown gets a cache of its own, and switching takes
 * the colours of the one left behind off the page, but not its sign-in.
 */
function BusinessGate() {
  const client = useQueryClient();
  const navigate = useNavigate();
  const directory = useQuery({
    queryKey: ['businesses'],
    queryFn: api.businesses.list,
    retry: 1,
  });
  const [chosen, setChosen] = useState<string | null>(getBusinessKey);
  const [picking, setPicking] = useState(false);

  const businesses = directory.data?.businesses;
  const current = useMemo(() => {
    if (!businesses) return null;
    if (chosen) return businesses.find((item) => item.key === chosen && item.available) ?? null;
    const only = businesses.length === 1 ? businesses[0] : undefined;
    return !picking && only?.available ? only : null;
  }, [businesses, chosen, picking]);

  // The client addresses every request to the business shown.
  if (businesses && getBusinessKey() !== (current?.key ?? null)) chooseBusiness(current?.key ?? null);

  const currentKey = current?.key ?? null;
  const cache = useMemo(() => (currentKey ? createQueryClient() : null), [currentKey]);

  useEffect(() => {
    document.title = current?.name ? `${current.name} · Nickland ERP` : 'Nickland ERP';
  }, [current?.name]);

  const refresh = useCallback(
    () => client.invalidateQueries({ queryKey: ['businesses'] }),
    [client],
  );

  const choose = useCallback(
    (key: string) => {
      resetTheme();
      navigate('/', { replace: true });
      // A business just added is shown at once, before the list is fetched again.
      client.setQueryData<BusinessDirectory>(['businesses'], (old) =>
        old && !old.businesses.some((item) => item.key === key)
          ? {
              ...old,
              businesses: [
                ...old.businesses,
                {
                  key,
                  name: null,
                  setup_required: true,
                  available: true,
                  accent: null,
                  text_on_accent: null,
                },
              ],
            }
          : old,
      );
      chooseBusiness(key);
      setChosen(key);
      setPicking(false);
      void refresh();
    },
    [client, navigate, refresh],
  );

  const switchBusiness = useCallback(() => {
    resetTheme();
    navigate('/', { replace: true });
    chooseBusiness(null);
    setChosen(null);
    setPicking(true);
    void refresh();
  }, [navigate, refresh]);

  const cancelNew = useCallback(async () => {
    if (!currentKey) return;
    await api.businesses.remove(currentKey);
    forgetBusiness(currentKey);
    switchBusiness();
  }, [currentKey, switchBusiness]);

  const leaveDeleted = useCallback(() => {
    if (currentKey) forgetBusiness(currentKey);
    switchBusiness();
  }, [currentKey, switchBusiness]);

  // Deleted from another window, or on the host: back to the list.
  useEffect(() => {
    setBusinessGoneHandler(leaveDeleted);
    return () => setBusinessGoneHandler(null);
  }, [leaveDeleted]);

  const value = useMemo<BusinessesState | null>(
    () =>
      current && businesses
        ? {
            current,
            businesses,
            canAdd: directory.data?.can_add ?? false,
            switchBusiness,
            cancelNew,
            leaveDeleted,
            refresh: () => void refresh(),
          }
        : null,
    [current, businesses, directory.data?.can_add, switchBusiness, cancelNew, leaveDeleted, refresh],
  );

  if (directory.isLoading) return <Starting />;
  if (directory.isError || !directory.data) return <Unreachable error={directory.error} />;
  if (!value || !cache) return <BusinessPicker directory={directory.data} onChoose={choose} />;

  return (
    <BusinessesContext.Provider value={value}>
      <QueryClientProvider client={cache}>
        <SessionProvider key={value.current.key}>
          <Entry />
        </SessionProvider>
      </QueryClientProvider>
    </BusinessesContext.Provider>
  );
}

function Entry() {
  const client = useQueryClient();
  const { status } = useSession();
  const { refresh } = useBusinesses();
  const [provisioned, setProvisioned] = useState(false);

  const setup = useQuery({ queryKey: ['setup'], queryFn: api.setup.status, retry: 1 });

  if (setup.isLoading || status === 'resolving') {
    return <Starting />;
  }

  if (setup.isError) {
    return <Unreachable error={setup.error} />;
  }

  if (setup.data?.setup_required && !provisioned) {
    return (
      <SetupWizard
        onComplete={() => {
          setProvisioned(true);
          void client.invalidateQueries({ queryKey: ['setup'] });
          refresh();
        }}
      />
    );
  }

  if (status !== 'signed-in') {
    return <SignIn />;
  }

  return (
    <Shell>
      <Routes>
        <Route path="/" element={<Dashboard />} />
        <Route path="/settings/*" element={<Settings />} />
        <Route path="/products/*" element={<Products />} />
        <Route path="/parties/*" element={<Parties />} />

        <Route path="/sales/*" element={<Sales />} />

        <Route path="/register/*" element={<Register />} />

        <Route path="/purchases/*" element={<Purchases />} />

        <Route path="/inventory/*" element={<Inventory />} />

        <Route path="/dispatch/*" element={<Dispatch />} />

        <Route path="/affiliates/*" element={<Affiliates />} />

        <Route path="/taxation/*" element={<Taxation />} />

        <Route path="/finance/*" element={<Finance />} />

        <Route path="/planning/*" element={<Planning />} />

        <Route path="/documents/*" element={<Documents />} />

        <Route path="/reports/*" element={<Reports />} />

        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Shell>
  );
}

function Starting() {
  return (
    <div className="centred">
      <div className="centred__panel">
        <div className="brand-lockup">
          <span className="brand-lockup__mark" aria-hidden="true">
            N
          </span>
          <span className="brand-lockup__text">
            <span className="brand-lockup__product">Nickland ERP</span>
            <span className="brand-lockup__edition">Starting</span>
          </span>
        </div>
        <Card>
          <Skeleton rows={3} height={20} />
        </Card>
      </div>
    </div>
  );
}

/*
 * The first request failed. Say which way: a service that could not be reached at all,
 * or one that answered and refused, quoting its reason, since the two need different
 * remedies and "not responding" would be untrue of the second.
 */
function Unreachable({ error }: { error: unknown }) {
  const answered = error instanceof ServiceError;
  const title = answered
    ? 'The application service refused the request'
    : 'The application service is not responding';
  let reason: string;
  if (answered) {
    reason = `${error.message} (${error.code}, HTTP ${error.status})`;
  } else if (error instanceof ServiceUnreachableError) {
    reason =
      'The local service could not be reached. It may still be starting, or it may have stopped.';
  } else {
    reason = error instanceof Error ? error.message : 'The first request could not be completed.';
  }
  return (
    <div className="centred">
      <div className="centred__panel">
        <div className="brand-lockup">
          <span className="brand-lockup__mark" aria-hidden="true">
            N
          </span>
          <span className="brand-lockup__text">
            <span className="brand-lockup__product">Nickland ERP</span>
            <span className="brand-lockup__edition">Service unavailable</span>
          </span>
        </div>
        <Card title={title}>
          <div className="stack gap-4">
            <Alert tone="error">{reason}</Alert>
            <p className="muted">
              Closing and reopening the application starts the service afresh. If this
              persists, the application log holds the details.
            </p>
            <Button tone="primary" block onClick={() => window.location.reload()}>
              Try again
            </Button>
          </div>
        </Card>
      </div>
    </div>
  );
}
