/**
 * The cache of records fetched from the service.
 *
 * Each business shown gets a cache of its own (ADR-0011), so nothing fetched for one
 * business is ever shown for another, even for a moment after switching.
 */

import { QueryClient } from '@tanstack/react-query';

import { ServiceError } from '@/api/client';

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        refetchOnWindowFocus: false,
        // A permission denial or a missing record will not succeed on retry.
        retry: (attempts, error) => {
          if (error instanceof ServiceError) return false;
          return attempts < 2;
        },
      },
      mutations: { retry: false },
    },
  });
}
