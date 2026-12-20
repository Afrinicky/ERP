# ADR-0012 — Any record may be deleted permanently, with everything made from it

Status: accepted · Date: 20 December 2026 · Amends: PRD append-only rules for posted records

## Context

Test and demonstration records (three revisions of one quotation, customers and suppliers
made up for a walkthrough, a product listed by mistake) could only be withdrawn. The owner
asked to delete any of them permanently, together with what was generated from them, and
decided on 20 December 2026:

- Everything may be deleted, posted records included. Journal entries and stock movements
  go with the record, and the books and stock are worked out again.
- Linked records are deleted together, and the confirmation lists them first.
- Delete is out of plain sight, in a record's "More" menu, and goes ahead only once a
  sentence naming the record is typed.

## Decision

`PurgeService` (`application/services/purge.py`) deletes a record of one of the kinds in
`KINDS`. It works from the database's own references:

- A record takes with it every record that cannot exist without it (a required reference
  or one declared `ON DELETE CASCADE`), the references listed in `MADE_FROM`, and its
  postings. A posting takes its document with it, and a document its posting.
- A stock operation goes whole, with its movements, cost layers and reservations. Where
  removing it would leave a later operation drawing on stock that is no longer there, that
  later operation goes too, and is listed.
- Every quotation sharing a number goes together, so the revisions of one quotation are one
  thing to delete.
- Configuration (accounts, warehouses, users, roles, periods, tax rules and the like) is
  never collected. A deletion that would reach it is refused.

What remains is put right in the same transaction: stock balances and positions are
rebuilt from the movements left, serials are placed again, cost layers get back what the
deleted consumptions took, counters on surviving records (invoiced, received, refunded,
allocated) are reduced, entries whose reversal was deleted are posted again, subledger
balances lose the deleted lines, and the states of invoices, orders, deposits and tax
obligations are worked out again.

Categories and units are configuration with their own rule. A deleted category leaves
its products without a category and moves the categories beneath it up one level; the
pricing rules, instalment plans and affiliate terms for that category alone go with it.
A unit can be deleted only if nothing was ever recorded in it and it did not come with
the installation; otherwise it is withdrawn.

`GET /purge/{kind}/{id}` gives the plan: what goes, counts of journal entries, stock
movements and printed documents, and the sentence to type. `POST` with the sentence
deletes. The permission is `record.purge`, given to administrators by the migration
`8a41d6c2f0e9`.

## Consequences

- The audit trail stays append-only. Each deletion is recorded as `record_purged`, with the
  list of what went and the number of rows deleted.
- Numbers already issued are not reused: a deleted invoice leaves a gap in its sequence.
- Books and stock still agree after a deletion. The tests check the integrity report,
  the inventory reconciliation and the valuation after each kind of deletion, on SQLite
  and PostgreSQL.
