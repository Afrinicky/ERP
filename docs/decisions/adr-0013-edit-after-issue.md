# ADR-0013 — Issued and posted records are edited in place, under the same number

Status: accepted · Date: 20 December 2026 · Amends: PRD append-only rules for issued documents and posted entries

## Context

The owner asked to be able to change any customer, supplier, order, product or generated
document, and decided on 20 December 2026 that an issued or posted record is edited in
place: it keeps its number, the books and stock are adjusted, and the copy printed earlier
is kept and marked as replaced.

## Decision

Each record changes through its own service, which keeps what has already happened against
it whole:

| Record | Endpoint | What cannot change |
|---|---|---|
| Purchase order | `PUT /purchases/orders/{id}` | A line below what was received or invoiced; the product of a line with goods received; the supplier, warehouse, currency and rate once anything was received or invoiced |
| Sales order | `PUT /orders/{id}` | A line below what was procured, received, sent or invoiced; the product of such a line |
| Customer invoice | `PUT /receivables/invoices/{id}` | Point-of-sale invoices; an invoice credited, written off or provided against; a total below what was received; quantities above the order |
| Shipment | `PUT /dispatch/shipments/{id}` | A cancelled shipment. Only carriage details change: nothing is posted from them |
| Issued quotation | Edit opens the next revision, under the same number | — |

A line keeps its id, so a receipt, shipment or invoice made against it stays with it.

An edited invoice is posted again: its journal entry is reversed and a new one posted, and
its tax assessments are recorded afresh, with the obligations they were declared in worked
out again.

### Printed copies

`issued_documents` carries `copy_number`, `replaced_at` and `replaced_by_fk`, and the
number is unique with the copy number. After an edit, every copy issued from the record
and neither replaced nor cancelled is rendered again from the record as it now stands:

- the new copy carries the same number, the next copy number and a "Revised copy" line;
- the earlier copy is kept byte for byte and marked replaced, pointing at its successor;
- the record's own link to its document (an invoice's, a shipment's waybill) moves to the
  new copy.

The immutability guard lets an issued copy change only its cancellation and replacement
fields. The audit trail stays append-only: `purchase_order_amended`, `sales_order_amended`,
`sales_invoice_amended`, `shipment_amended` and `document_reissued` record before and after.

## Consequences

- A customer may hold a copy that was later replaced; the register shows which copy is
  current, and the new copy says it is a revision.
- Downgrading the migration renames later copies `NUMBER/2`, `NUMBER/3` so the old unique
  number holds.
