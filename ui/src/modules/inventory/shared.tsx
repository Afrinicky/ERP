/**
 * What every inventory view reads: the warehouses with their places, and the stocked
 * items a storekeeper picks from.
 */

import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import { api } from "@/api/client";
import type { Product, StockStateName, StockWarehouse } from "@/api/types";
import {
  Field,
  PickerAction,
  PickerList,
  PickerOption,
  SearchField,
  Select,
  StatusChip,
  type Tone,
} from "@/components/primitives";

export function useWarehouses() {
  return useQuery({
    queryKey: ["inventory", "warehouses"],
    queryFn: () => api.inventory.warehouses(),
    staleTime: 60_000,
  });
}

/** The service refuses a page larger than this, so a longer catalogue is paged. */
const PAGE = 200;

/**
 * Every stocked item, in pages.
 *
 * Asking for five hundred in one request was refused outright, which left every
 * dialogue that picks an item — opening stock, adjustments, transfers, counts — with
 * an empty list and no way to record anything at all.
 */
export function useStockedProducts() {
  return useQuery({
    queryKey: ["inventory", "products"],
    queryFn: async () => {
      const collected: Product[] = [];
      for (let offset = 0; ; offset += PAGE) {
        const page = await api.catalogue.search({
          item_class: "stocked",
          limit: PAGE,
          offset,
        });
        collected.push(...page.items);
        if (collected.length >= page.total || page.items.length === 0) break;
      }
      return collected;
    },
    staleTime: 60_000,
  });
}

export function WarehouseSelect({
  label = "Warehouse",
  value,
  onChange,
  warehouses,
  exclude,
}: {
  label?: string;
  value: string;
  onChange: (id: string) => void;
  warehouses: StockWarehouse[];
  exclude?: string;
}) {
  return (
    <Field label={label} required>
      {(id) => (
        <Select id={id} value={value} onChange={(event) => onChange(event.target.value)}>
          <option value="">Select a warehouse</option>
          {warehouses
            .filter((item) => item.id !== exclude)
            .map((item) => (
              <option key={item.id} value={item.id}>
                {item.code} · {item.name}
              </option>
            ))}
        </Select>
      )}
    </Field>
  );
}

/** How many matches to offer before asking the operator to narrow the search. */
const SHOWN = 8;

/**
 * Pick a stocked item by typing part of its code or name.
 *
 * A list of every stocked item in a drop-down is unreadable past a page of them, and
 * a storekeeper knows the code or the first word of the name. The chosen item stays
 * on screen with its code, because picking the wrong reagent is not a small mistake.
 */
export function ProductSelect({
  value,
  onChange,
  products,
  label = "Item",
  onCreate,
}: {
  value: string;
  onChange: (product: Product | null) => void;
  products: Product[];
  label?: string;
  /** Offer to add an item not yet in the catalogue, with what was typed. */
  onCreate?: (typed: string) => void;
}) {
  const [term, setTerm] = useState("");
  const chosen = useMemo(
    () => products.find((item) => item.id === value) ?? null,
    [products, value],
  );

  const matches = useMemo(() => {
    const needle = term.trim().toLowerCase();
    const pool = needle
      ? products.filter(
          (item) =>
            item.sku.toLowerCase().includes(needle) ||
            item.name.toLowerCase().includes(needle) ||
            (item.manufacturer ?? "").toLowerCase().includes(needle),
        )
      : products;
    return { shown: pool.slice(0, SHOWN), total: pool.length };
  }, [products, term]);

  if (chosen) {
    return (
      <Field label={label} required>
        {() => (
          <div className="finder__chosen">
            <span className="finder__chosen-name">
              {chosen.sku} — {chosen.name}
            </span>
            <button
              type="button"
              className="text-button"
              onClick={() => {
                onChange(null);
                setTerm("");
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
    <Field label={label} required>
      {() => (
        <div className="finder">
          <SearchField
            label={label}
            value={term}
            placeholder="Type a code or name"
            onChange={setTerm}
          />
          <PickerList
            empty={
              products.length === 0 && !onCreate
                ? "No stocked item has been recorded in the catalogue."
                : matches.total === 0
                  ? onCreate
                    ? undefined
                    : `No stocked item matches “${term}”.`
                  : matches.total > SHOWN
                    ? `Showing ${SHOWN} of ${matches.total}. Narrow the search to see the rest.`
                    : undefined
            }
          >
            {matches.shown.map((item) => (
              <PickerOption
                key={item.id}
                label={`${item.sku} — ${item.name}`}
                secondary={item.manufacturer ?? undefined}
                onSelect={() => {
                  onChange(item);
                  setTerm("");
                }}
              />
            ))}
            {onCreate ? (
              <PickerAction
                label={term.trim() ? `Add “${term.trim()}” as a new product` : "Add a new product"}
                onSelect={() => onCreate(term.trim())}
              />
            ) : null}
          </PickerList>
        </div>
      )}
    </Field>
  );
}

const STATE_LABEL: Record<StockStateName, [string, Tone]> = {
  usable: ["Usable", "ok"],
  quarantine: ["Quarantine", "warning"],
  rejected: ["Rejected", "error"],
  in_transit: ["In transit", "info"],
  reserved: ["Reserved", "accent"],
};

export function StateChip({ state }: { state: StockStateName }) {
  const [label, tone] = STATE_LABEL[state];
  return <StatusChip tone={tone}>{label}</StatusChip>;
}

export const MOVEMENT_LABEL: Record<string, string> = {
  opening: "Opening stock",
  receipt: "Goods received",
  inspection_pass: "Inspection passed",
  inspection_fail: "Inspection failed",
  return_to_supplier: "Returned to supplier",
  relocation: "Relocation",
  transfer_out: "Transfer dispatched",
  transfer_in: "Transfer received",
  reservation: "Reserved",
  release: "Released",
  issue: "Issued",
  customer_return: "Customer return",
  damage: "Damage",
  expiry: "Expiry write-off",
  count_gain: "Count gain",
  count_loss: "Count loss",
  adjustment_gain: "Adjustment gain",
  adjustment_loss: "Adjustment loss",
  revaluation: "Revaluation",
  reversal: "Reversal",
};

/** Serial numbers typed one per line or separated by commas. */
export function serialList(text: string): string[] {
  return text
    .split(/[\n,]/)
    .map((item) => item.trim())
    .filter(Boolean);
}
