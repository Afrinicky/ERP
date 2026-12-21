/**
 * Auto-save: work in progress on a form is kept on this computer as it is typed, so
 * leaving the page, closing the window or losing power does not lose it. Coming back
 * to the same form offers to continue where it was left or to discard it.
 *
 * Kept in local storage, under the business and the user, so one person never sees
 * another's work and two businesses never mix. The business turns it on or off in
 * Settings; it is on unless turned off.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';

import { api } from '@/api/client';
import { Alert, Button } from '@/components/primitives';
import { relative } from './format';
import { useSession } from './session';

interface Kept<S> {
  state: S;
  savedAt: string;
}

const PREFIX = 'nickland.autosave';
/** Work older than this is not offered back. */
const KEPT_FOR_MS = 30 * 24 * 60 * 60 * 1000;
const PAUSE_MS = 500;

function storeKey(businessId: string, userId: string): string {
  return `${PREFIX}.${businessId}.${userId}`;
}

function readStore(key: string): Record<string, Kept<unknown>> {
  try {
    return JSON.parse(window.localStorage.getItem(key) ?? '{}') as Record<string, Kept<unknown>>;
  } catch {
    return {};
  }
}

function writeStore(key: string, records: Record<string, Kept<unknown>>): void {
  try {
    if (Object.keys(records).length === 0) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, JSON.stringify(records));
  } catch {
    // A full store only loses the convenience.
  }
}

/** Whether the business keeps work in progress. On until the preferences say otherwise. */
export function useAutosaveEnabled(): boolean {
  const { actor } = useSession();
  const preferences = useQuery({
    queryKey: ['preferences'],
    queryFn: api.business.preferences,
    enabled: Boolean(actor),
    staleTime: 60_000,
  });
  return preferences.data?.autosave ?? true;
}

export interface Autosave<S> {
  /** Work left on this form earlier, waiting for the operator to continue or discard it. */
  waiting: Kept<S> | null;
  /** Take the waiting work back into the form. */
  resume: () => void;
  /** Throw the waiting work away and start afresh. */
  discard: () => void;
  /** Forget the work: call once it has been saved for real. */
  clear: () => void;
}

/**
 * Keeps `value` for the form named `name` while `blank(value)` is false, and offers the
 * work kept earlier back through `waiting`. `restore` puts it into the form.
 */
export function useAutosave<S>({
  name,
  value,
  blank,
  restore,
  skip = false,
}: {
  name: string | null;
  value: S;
  blank: (value: S) => boolean;
  restore: (state: S) => void;
  /** True where the form is already restored some other way, such as a detour. */
  skip?: boolean;
}): Autosave<S> {
  const { actor } = useSession();
  const enabled = useAutosaveEnabled();
  const store = actor ? storeKey(actor.business_id, actor.user_id) : null;
  const active = Boolean(enabled && store && name);

  const [waiting, setWaiting] = useState<Kept<S> | null>(null);
  /* Nothing is written until the operator has decided about the work waiting. */
  const [decided, setDecided] = useState(false);
  const checked = useRef<string | null>(null);

  useEffect(() => {
    if (!active || !store || !name) return;
    const marker = `${store}:${name}`;
    if (checked.current === marker) return;
    checked.current = marker;
    const records = readStore(store);
    const kept = records[name] as Kept<S> | undefined;
    const fresh = kept && Date.now() - new Date(kept.savedAt).getTime() < KEPT_FOR_MS;
    if (kept && fresh && !skip && !blank(kept.state)) {
      setWaiting(kept);
      setDecided(false);
    } else {
      if (kept && !fresh) {
        delete records[name];
        writeStore(store, records);
      }
      setDecided(true);
    }
  }, [active, store, name, skip, blank]);

  /* Starting on the form without choosing starts afresh: the newer work is what is kept. */
  useEffect(() => {
    if (waiting && !blank(value)) {
      setWaiting(null);
      setDecided(true);
    }
  }, [waiting, value, blank]);

  const write = useCallback(
    (current: S) => {
      if (!store || !name) return;
      const records = readStore(store);
      if (blank(current)) delete records[name];
      else records[name] = { state: current, savedAt: new Date().toISOString() };
      writeStore(store, records);
    },
    [store, name, blank],
  );

  /* Written a moment after typing pauses, and at once when the form goes away. */
  const latest = useRef(value);
  latest.current = value;
  const pending = useRef(false);
  useEffect(() => {
    if (!active || !decided) return;
    pending.current = true;
    const timer = window.setTimeout(() => {
      pending.current = false;
      write(latest.current);
    }, PAUSE_MS);
    return () => window.clearTimeout(timer);
  }, [active, decided, value, write]);

  useEffect(() => {
    if (!active || !decided) return;
    const flush = () => {
      if (pending.current) {
        pending.current = false;
        write(latest.current);
      }
    };
    window.addEventListener('beforeunload', flush);
    return () => {
      window.removeEventListener('beforeunload', flush);
      flush();
    };
  }, [active, decided, write]);

  const resume = useCallback(() => {
    if (waiting) restore(waiting.state);
    setWaiting(null);
    setDecided(true);
  }, [waiting, restore]);

  const forget = useCallback(() => {
    if (!store || !name) return;
    const records = readStore(store);
    delete records[name];
    writeStore(store, records);
  }, [store, name]);

  const discard = useCallback(() => {
    forget();
    setWaiting(null);
    setDecided(true);
  }, [forget]);

  const clear = useCallback(() => {
    pending.current = false;
    setDecided(false);
    forget();
  }, [forget]);

  return { waiting: active ? waiting : null, resume, discard, clear };
}

/** The offer to continue earlier work, shown at the top of the form. */
export function ResumeBar<S>({ autosave }: { autosave: Autosave<S> }) {
  if (!autosave.waiting) return null;
  return (
    <Alert
      tone="info"
      title={`Unsaved work from ${relative(autosave.waiting.savedAt)}`}
      actions={
        <>
          <Button size="compact" tone="primary" onClick={autosave.resume}>
            Continue
          </Button>
          <Button size="compact" onClick={autosave.discard}>
            Discard
          </Button>
        </>
      }
    />
  );
}
