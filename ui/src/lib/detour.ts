/**
 * Detours: leave a form to add what it needs, then come back to it as it was left.
 *
 * A quotation for an item that is not in the catalogue, or for a customer not yet
 * recorded, should not have to be abandoned. The form puts its working state aside,
 * the operator adds the record on its own page, and on saving is brought back with
 * the new record already in place. Cancelling also comes back, with nothing lost.
 *
 * The working state is kept in session storage, which belongs to one window, so two
 * windows on two businesses never pick up each other's drafts.
 */

import { useCallback, useEffect, useRef } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';

import { liveParameters } from './view';

export type DetourKind = 'customer' | 'supplier' | 'affiliate' | 'product';

export interface Created {
  id: string;
  name: string;
}

export interface DetourRecord<S = unknown> {
  id: string;
  kind: DetourKind;
  /** The address to come back to. */
  origin: string;
  /** What the operator was doing, in words: "New quotation". */
  from: string;
  /** Which field on the origin the new record goes into. */
  slot: string;
  /** What was typed, so the new record's form starts with it. */
  name: string;
  /** The origin's working state, put aside. */
  state: S;
  /** Starting values for the new record's form, where the origin knows better. */
  preset: Record<string, string>;
  created: Created | null;
}

const STORE = 'nickland.detours';

function readAll(): Record<string, DetourRecord> {
  try {
    return JSON.parse(window.sessionStorage.getItem(STORE) ?? '{}') as Record<
      string,
      DetourRecord
    >;
  } catch {
    return {};
  }
}

function writeAll(records: Record<string, DetourRecord>): void {
  try {
    window.sessionStorage.setItem(STORE, JSON.stringify(records));
  } catch {
    // A full store only loses the convenience; the record itself is still saved.
  }
}

export function readDetour(id: string | null): DetourRecord | null {
  if (!id) return null;
  return readAll()[id] ?? null;
}

function saveDetour(record: DetourRecord): void {
  writeAll({ ...readAll(), [record.id]: record });
}

function dropDetour(id: string): void {
  const records = readAll();
  delete records[id];
  writeAll(records);
}

const TARGET: Record<DetourKind, string> = {
  customer: '/parties',
  supplier: '/parties',
  affiliate: '/parties',
  product: '/products',
};

export const KIND_NAME: Record<DetourKind, string> = {
  customer: 'customer',
  supplier: 'supplier',
  affiliate: 'affiliate',
  product: 'product',
};

/** Add parameters to an address, replacing any of the same name. */
export function withParameters(address: string, parameters: Record<string, string>): string {
  const [path, query = ''] = address.split('?');
  const search = new URLSearchParams(query);
  for (const [key, value] of Object.entries(parameters)) search.set(key, value);
  const text = search.toString();
  return text ? `${path}?${text}` : path!;
}

/**
 * The origin's side: start a detour from the current page.
 *
 * ``origin`` defaults to the current address; a form shown in a dialog passes an
 * address that opens the dialog again.
 */
export function useDetour() {
  const navigate = useNavigate();
  const location = useLocation();
  return useCallback(
    <S>(detour: {
      kind: DetourKind;
      slot: string;
      from: string;
      name?: string;
      state: S;
      origin?: string;
      preset?: Record<string, string>;
    }) => {
      const id = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
      const origin = detour.origin ?? `${location.pathname}${location.search}`;
      saveDetour({
        id,
        kind: detour.kind,
        origin,
        from: detour.from,
        slot: detour.slot,
        name: detour.name?.trim() ?? '',
        state: detour.state,
        preset: detour.preset ?? {},
        created: null,
      });
      navigate(`${TARGET[detour.kind]}?new=${detour.kind}&detour=${id}`);
    },
    [navigate, location.pathname, location.search],
  );
}

/**
 * The origin's side: pick up the working state on coming back.
 *
 * Called once, with the state as it was left and the record added (or null if the
 * operator cancelled). The parameter is cleared so a refresh does not repeat it.
 */
export function useResume<S>(
  onResume: (state: S, slot: string, created: Created | null) => void,
): void {
  const [parameters, setParameters] = useSearchParams();
  const id = parameters.get('resume');
  const handled = useRef<string | null>(null);
  const callback = useRef(onResume);
  callback.current = onResume;

  useEffect(() => {
    if (!id || handled.current === id) return;
    handled.current = id;
    const record = readDetour(id);
    setParameters(
      () => {
        const next = liveParameters();
        next.delete('resume');
        return next;
      },
      { replace: true },
    );
    if (!record) return;
    dropDetour(id);
    callback.current(record.state as S, record.slot, record.created);
  }, [id, setParameters]);
}

/** Whether the current address is coming back from a detour. */
export function useResuming(): boolean {
  const [parameters] = useSearchParams();
  return parameters.has('resume');
}

/**
 * The target's side: the detour this page was opened for, if any, with the two ways
 * back. ``finish`` carries the new record; ``back`` returns with nothing added.
 */
export function useDetourTarget(kind?: DetourKind | DetourKind[]) {
  const navigate = useNavigate();
  const [parameters] = useSearchParams();
  const id = parameters.get('detour');
  const record = readDetour(id);
  const kinds = kind === undefined ? null : Array.isArray(kind) ? kind : [kind];
  const applies = record !== null && (kinds === null || kinds.includes(record.kind));

  const finish = useCallback(
    (created: Created) => {
      if (!record) return;
      saveDetour({ ...record, created });
      navigate(withParameters(record.origin, { resume: record.id }));
    },
    [navigate, record],
  );

  const back = useCallback(() => {
    if (!record) return;
    navigate(withParameters(record.origin, { resume: record.id }));
  }, [navigate, record]);

  return applies ? { record: record!, finish, back } : null;
}
