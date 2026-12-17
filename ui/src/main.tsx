import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { QueryClientProvider } from '@tanstack/react-query';

import { App } from '@/App';
import { createQueryClient } from '@/lib/queries';

import '@/styles/base.css';
import '@/styles/components.css';
import '@/styles/shell.css';

const client = createQueryClient();

const container = document.getElementById('root');
if (!container) throw new Error('The application root element is absent.');

createRoot(container).render(
  <StrictMode>
    <QueryClientProvider client={client}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
