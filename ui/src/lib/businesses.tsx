/**
 * The businesses on this installation, and the one this window shows. ADR-0011.
 *
 * Each business is a separate entity with its own users, records and look. Switching
 * leaves the business behind signed in, so returning to it needs no password until its
 * session lapses.
 */

import { createContext, useContext, useEffect, useState } from 'react';

import { isDesktopWindow } from '@/api/client';
import type { ListedBusiness } from '@/api/types';

export interface BusinessesState {
  current: ListedBusiness;
  businesses: ListedBusiness[];
  canAdd: boolean;
  /** Return to the list of businesses. */
  switchBusiness: () => void;
  /** Remove the current business, when it was added here and never set up. */
  cancelNew: () => Promise<void>;
  /** Leave the business just deleted, for the list. */
  leaveDeleted: () => void;
  /** Fetch the list again, as when a business has just been set up and named. */
  refresh: () => void;
}

export const BusinessesContext = createContext<BusinessesState | null>(null);

export function useBusinesses(): BusinessesState {
  const value = useContext(BusinessesContext);
  if (!value) throw new Error('useBusinesses requires a business to be chosen');
  return value;
}

/** The name a business is listed under, before and after it is set up. */
export function businessName(business: ListedBusiness): string {
  return business.name ?? 'New business';
}

/**
 * Open a business in a window of its own, beside this one. In the desktop application
 * the host opens the window; in a browser it is a new tab.
 */
export function openInNewWindow(business: ListedBusiness): void {
  const bridge = window.pywebview?.api?.open_business;
  if (isDesktopWindow()) {
    if (bridge) void bridge(business.key, businessName(business));
    return;
  }
  window.open(`/?business=${encodeURIComponent(business.key)}`, '_blank');
}

/** Whether a window of its own can be opened from here. */
export function canOpenWindows(): boolean {
  return isDesktopWindow() ? Boolean(window.pywebview?.api?.open_business) : true;
}

/**
 * The same, kept current: the desktop window's bridge can become ready after the list of
 * businesses is drawn, when the token arrived by the host's other route first.
 */
export function useCanOpenWindows(): boolean {
  const [able, setAble] = useState(canOpenWindows);
  useEffect(() => {
    if (able) return undefined;
    const check = () => setAble(canOpenWindows());
    window.addEventListener('pywebviewready', check);
    return () => window.removeEventListener('pywebviewready', check);
  }, [able]);
  return able;
}
