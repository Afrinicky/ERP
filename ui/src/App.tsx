/**
 * Application root: provisioning, authentication and routing.
 */

import { useState } from 'react';
import { Navigate, Route, Routes } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';

import { api, ServiceError, ServiceUnreachableError } from '@/api/client';
import { Alert, Button, Card, Skeleton, ToastProvider } from '@/components/primitives';
import { PaperProvider } from '@/components/paper';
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
import { SetupWizard } from '@/modules/setup/SetupWizard';
import { SignIn } from '@/modules/session/SignIn';
import { Settings } from '@/modules/settings/Settings';
import { SessionProvider, useSession } from '@/lib/session';

export function App() {
  return (
    <ToastProvider>
      <PaperProvider>
        <SessionProvider>
          <Entry />
        </SessionProvider>
      </PaperProvider>
    </ToastProvider>
  );
}

function Entry() {
  const client = useQueryClient();
  const { status } = useSession();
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
