/**
 * Changing the lines of a record already issued or posted: an order, an invoice.
 * A line keeps its id, so what was received, sent or invoiced against it stays with it.
 */

import type { Product } from "@/api/types";
import { ItemInput } from "@/components/finders";
import { Icons } from "@/components/icons";
import { Button, TextInput } from "@/components/primitives";
import { money, type CurrencyProfile } from "@/lib/format";

export interface AmendLine {
  /** The line as it stands; absent for one added now. */
  line_id: string | null;
  product_id: string | null;
  description: string;
  quantity: string;
  price: string;
  /** Below this the line cannot go: what has been received, sent or invoiced. */
  floor: number;
}

export const blankAmendLine = (): AmendLine => ({
  line_id: null,
  product_id: null,
  description: "",
  quantity: "1",
  price: "0",
  floor: 0,
});

const figure = (value: string): number => {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
};

export function amendTotal(lines: AmendLine[]): number {
  return lines.reduce((sum, line) => sum + figure(line.quantity) * figure(line.price), 0);
}

export function LinesEditor({
  lines,
  onChange,
  priceLabel,
  currency,
  canAdd = true,
}: {
  lines: AmendLine[];
  onChange: (lines: AmendLine[]) => void;
  priceLabel: string;
  currency: CurrencyProfile;
  canAdd?: boolean;
}) {
  const amend = (index: number, patch: Partial<AmendLine>) =>
    onChange(lines.map((line, position) => (position === index ? { ...line, ...patch } : line)));

  return (
    <div className="stack gap-2">
      <table className="quote-table">
        <thead>
          <tr>
            <th className="quote-table__index" aria-label="Line" />
            <th>Item</th>
            <th className="numeric quote-table__qty">Qty</th>
            <th className="numeric" style={{ width: "18%" }}>
              {priceLabel}
            </th>
            <th className="numeric" style={{ width: "16%" }}>
              Total
            </th>
            <th className="quote-table__menu" aria-label="Line actions" />
          </tr>
        </thead>
        <tbody>
          {lines.map((line, index) => {
            const locked = line.floor > 0;
            return (
              <tr key={line.line_id ?? `new-${index}`}>
                <td className="quote-table__index">{index + 1}</td>
                <td>
                  {line.line_id === null ? (
                    <ItemInput
                      description={line.description}
                      sku={null}
                      productId={line.product_id}
                      onType={(description) => amend(index, { description, product_id: null })}
                      onTake={(product: Product) =>
                        amend(index, { product_id: product.id, description: product.name })
                      }
                    />
                  ) : (
                    <TextInput
                      aria-label={`Item, line ${index + 1}`}
                      className="quote-input"
                      value={line.description}
                      onChange={(event) => amend(index, { description: event.target.value })}
                    />
                  )}
                </td>
                <td>
                  <TextInput
                    aria-label={`Quantity, line ${index + 1}`}
                    className="quote-input"
                    numeric
                    inputMode="decimal"
                    value={line.quantity}
                    onChange={(event) => amend(index, { quantity: event.target.value })}
                  />
                </td>
                <td>
                  <TextInput
                    aria-label={`${priceLabel}, line ${index + 1}`}
                    className="quote-input"
                    numeric
                    inputMode="decimal"
                    value={line.price}
                    onChange={(event) => amend(index, { price: event.target.value })}
                  />
                </td>
                <td className="numeric">
                  {money((figure(line.quantity) * figure(line.price)).toFixed(2), currency)}
                </td>
                <td className="quote-table__menu">
                  {lines.length > 1 && !locked ? (
                    <button
                      type="button"
                      className="icon-button"
                      aria-label={`Remove line ${index + 1}`}
                      onClick={() => onChange(lines.filter((_, position) => position !== index))}
                    >
                      <Icons.minus />
                    </button>
                  ) : null}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <div className="row row--between">
        {canAdd ? (
          <Button
            tone="secondary"
            size="compact"
            onClick={() => onChange([...lines, blankAmendLine()])}
          >
            Add line
          </Button>
        ) : (
          <span />
        )}
        <strong>{money(amendTotal(lines).toFixed(2), currency)}</strong>
      </div>
    </div>
  );
}
