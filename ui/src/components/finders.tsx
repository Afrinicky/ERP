/**
 * Finders: pick a party or a product by typing part of its name.
 *
 * A select listing every customer is unusable past a hundred of them, and a business
 * that sells to hospitals and laboratories across a country has more than that. These
 * search as the operator types and show what was matched on — a code, a barcode, a
 * manufacturer — so a near-miss is visibly a near-miss rather than an empty list.
 */

import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';

import { api } from '@/api/client';
import type { Party, Product } from '@/api/types';
import {
  Field,
  PickerAction,
  PickerList,
  PickerOption,
  SearchField,
} from '@/components/primitives';

/** How long a keystroke waits before it becomes a request. */
const SETTLE_MS = 200;

/** The value once typing has paused, so each keystroke is not its own request. */
export function useSettled(value: string, delay = SETTLE_MS): string {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(value), delay);
    return () => window.clearTimeout(timer);
  }, [value, delay]);
  return settled;
}

/**
 * Close the picker when the pointer goes elsewhere.
 *
 * Without this a picker left open covers the field below it, and the operator's next
 * click lands on a result instead of the control they aimed at.
 */
function useDismiss(onDismiss: () => void) {
  const frame = useRef<HTMLDivElement>(null);
  useEffect(() => {
    function onPointerDown(event: PointerEvent) {
      if (frame.current && !frame.current.contains(event.target as Node)) onDismiss();
    }
    document.addEventListener('pointerdown', onPointerDown);
    return () => document.removeEventListener('pointerdown', onPointerDown);
  }, [onDismiss]);
  return frame;
}

export function PartyFinder({
  label,
  kind,
  selected,
  onSelect,
  required = true,
  error,
  hint,
  autoFocus,
  onCreate,
}: {
  label: string;
  /** customer, supplier, affiliate — whichever role the party must hold. */
  kind: 'customer' | 'supplier' | 'affiliate';
  /** The chosen party; only its name is shown, so a remembered choice needs no fetch. */
  selected: { name: string } | null;
  onSelect: (party: Party | null) => void;
  required?: boolean;
  error?: string | null;
  hint?: string;
  autoFocus?: boolean;
  /** Offer to add the one searched for, with what was typed. */
  onCreate?: (typed: string) => void;
}) {
  const [term, setTerm] = useState('');
  const [open, setOpen] = useState(false);
  const settled = useSettled(term);
  const frame = useDismiss(() => setOpen(false));

  const results = useQuery({
    queryKey: ['parties', kind, 'finder', settled],
    queryFn: () => api.parties.search({ term: settled || undefined, kind, limit: 8 }),
    enabled: open,
    staleTime: 30_000,
  });

  if (selected) {
    return (
      <Field label={label} required={required} error={error} hint={hint}>
        {() => (
          <div className="finder__chosen">
            <span className="finder__chosen-name">{selected.name}</span>
            <button
              type="button"
              className="text-button"
              onClick={() => {
                onSelect(null);
                setTerm('');
                setOpen(true);
              }}
            >
              Change
            </button>
          </div>
        )}
      </Field>
    );
  }

  return (
    <Field label={label} required={required} error={error} hint={hint}>
      {() => (
        <div className="finder" ref={frame}>
          <SearchField
            label={label}
            value={term}
            autoFocus={autoFocus}
            placeholder={`Type part of the ${kind}'s name`}
            onChange={(value) => {
              setTerm(value);
              setOpen(true);
            }}
          />
          {open ? (
            <PickerList
              empty={
                results.isPending
                  ? 'Searching…'
                  : (results.data?.items.length ?? 0) === 0 && !onCreate
                    ? term
                      ? `No ${kind} matches “${term}”.`
                      : `No ${kind} is recorded yet.`
                    : undefined
              }
            >
              {(results.data?.items ?? []).map((party) => (
                <PickerOption
                  key={party.id}
                  label={party.name}
                  secondary={party.code}
                  unavailable={party.credit_on_hold ? 'on credit hold' : null}
                  onSelect={() => {
                    onSelect(party);
                    setOpen(false);
                  }}
                />
              ))}
              {onCreate && !results.isPending ? (
                <PickerAction
                  label={term.trim() ? `Add “${term.trim()}” as a new ${kind}` : `Add a new ${kind}`}
                  onSelect={() => {
                    setOpen(false);
                    onCreate(term.trim());
                  }}
                />
              ) : null}
            </PickerList>
          ) : null}
        </div>
      )}
    </Field>
  );
}

export function ProductFinder({
  label = 'Item',
  onSelect,
  sellableOnly,
  itemClass,
  placeholder = 'Type a name, SKU or barcode',
  autoFocus,
  onCreate,
}: {
  label?: string;
  onSelect: (product: Product) => void;
  sellableOnly?: boolean;
  itemClass?: string;
  placeholder?: string;
  autoFocus?: boolean;
  /** Offer to add the product searched for, with what was typed. */
  onCreate?: (typed: string) => void;
}) {
  const [term, setTerm] = useState('');
  const [open, setOpen] = useState(false);
  const settled = useSettled(term);
  const frame = useDismiss(() => setOpen(false));

  const results = useQuery({
    queryKey: ['products', 'finder', settled, sellableOnly, itemClass],
    queryFn: () =>
      api.catalogue.search({
        term: settled || undefined,
        sellable_only: sellableOnly,
        item_class: itemClass,
        limit: 8,
      }),
    enabled: open && settled.length >= 1,
    staleTime: 30_000,
  });

  return (
    <div className="finder" ref={frame}>
      <SearchField
        label={label}
        value={term}
        autoFocus={autoFocus}
        placeholder={placeholder}
        onChange={(value) => {
          setTerm(value);
          setOpen(true);
        }}
      />
      {open && term.length >= 1 ? (
        <PickerList
          empty={
            results.isPending
              ? 'Searching…'
              : (results.data?.items.length ?? 0) === 0 && !onCreate
                ? `No product matches “${term}”.`
                : undefined
          }
        >
          {(results.data?.items ?? []).map((product) => (
            <PickerOption
              key={product.id}
              label={`${product.sku} — ${product.name}`}
              secondary={product.manufacturer ?? undefined}
              onSelect={() => {
                onSelect(product);
                setTerm('');
                setOpen(false);
              }}
            />
          ))}
          {onCreate && !results.isPending ? (
            <PickerAction
              label={`Add “${term.trim()}” as a new product`}
              onSelect={() => {
                setOpen(false);
                onCreate(term.trim());
              }}
            />
          ) : null}
        </PickerList>
      ) : null}
    </div>
  );
}

/**
 * An item on a document line: what the customer will read, with the catalogue
 * searched as it is typed. Choosing a match takes the catalogue item; carrying on
 * typing keeps the words as a description of something not catalogued; or the item
 * can be added to the catalogue there and then.
 */
export function ItemInput({
  description,
  sku,
  productId,
  onType,
  onTake,
  onAddProduct,
  label = 'Item',
  placeholder = 'Type an item or search the catalogue',
}: {
  description: string;
  sku: string | null;
  productId: string | null;
  onType: (description: string) => void;
  onTake: (product: Product) => void;
  onAddProduct?: (typed: string) => void;
  label?: string;
  placeholder?: string;
}) {
  const [open, setOpen] = useState(false);
  const settled = useSettled(description);
  const frame = useDismiss(() => setOpen(false));

  const term = settled.trim();
  const results = useQuery({
    queryKey: ['products', 'finder', term, true],
    queryFn: () => api.catalogue.search({ term, sellable_only: true, limit: 6 }),
    enabled: open && term.length >= 2,
    staleTime: 30_000,
  });

  return (
    <div className="quote-item finder" ref={frame}>
      <div className="quote-item__field">
        {sku ? <span className="quote-item__sku">{sku}</span> : null}
        <input
          className="input quote-input quote-input--item"
          aria-label={label}
          value={description}
          placeholder={placeholder}
          autoComplete="off"
          onFocus={() => setOpen(true)}
          onChange={(event) => {
            onType(event.target.value);
            setOpen(true);
          }}
          onKeyDown={(event) => {
            if (event.key === 'Escape' || event.key === 'Tab') setOpen(false);
          }}
        />
      </div>
      {open && term.length >= 2 && !productId ? (
        <PickerList empty={results.isPending ? 'Searching…' : undefined}>
          {(results.data?.items ?? []).map((product) => (
            <PickerOption
              key={product.id}
              label={product.name}
              secondary={product.sku}
              onSelect={() => {
                setOpen(false);
                onTake(product);
              }}
            />
          ))}
          {onAddProduct && !results.isPending ? (
            <PickerAction
              label={`Add “${term}” as a new product`}
              onSelect={() => {
                setOpen(false);
                onAddProduct(term);
              }}
            />
          ) : null}
        </PickerList>
      ) : null}
    </div>
  );
}
