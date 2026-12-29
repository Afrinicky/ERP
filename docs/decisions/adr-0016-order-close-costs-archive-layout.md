# ADR-0016: Closing an order, order costs, the document archive, and document layout

Status: accepted · Date: 27 December 2026

## Context

The owner reported these problems on 27 December 2026:

1. A pro forma already issued could only be printed by generating another, and it did not
   show on the order it led to.
2. On the waybill, "Received by" ran over "Authorised by". Text and signatures printed
   small, and nothing could be adjusted. Signatures moved to another page when they could
   have stayed.
3. After quoting, delivering and agreeing to be paid in two months, the order asked for
   one more invoice before it would wait for the money.
4. Issued documents should be traceable, and a permanent deletion should be reversible.
5. Finance and Reports did not show an order from beginning to end, and costs such as
   transport, duty and tolls, often without receipts, were missing from its profit.
6. The location of the business could not be entered or printed.

## Decision

### Documents already generated

- The dialog that generates a quotation, pro forma or invoice lists those already
  generated, to open or print again. The order shows its pro forma.

### An order closes on its payment

- Recording a delivery puts the amount due on the customer's account by itself, due on the
  date agreed. Nobody raises an invoice for it. The steps end Delivered, then Paid.
- The entry in receivables is still a sales invoice, so statements, ageing, tax and
  revenue are unchanged. Its PDF is available from the order's menu when a customer asks.
- Recording the payment opens the payment receipt and closes the order.
- The bill that completes an order comes to the total agreed. An order is totalled once and
  a bill line by line and tax by tax, so they could end a pesewa apart; the difference, if
  no more than rounding explains, goes on the largest line.

### Costs of an order

- Any number of costs are added to an order at once, each an expense in the books.
- For costs with no receipt, a Certificate of Honour is issued. One can cover several.
- Profitability subtracts an order's own costs from that order, once, and leaves them out
  of the shared overheads.

### The order file

- Finance and Reports have an Orders page: value, received, outstanding, costs and profit
  for each order, and for one order everything that happened, with each document to open.

### The archive

- This extends ADR-0012. A permanent deletion keeps the rows it removed, and the documents,
  in a separate archive. The audit trail lists every document ever generated, those deleted
  included, and each deletion.
- Reinstating puts back exactly the rows that went, with the order, stock and journal
  entries they belonged to. It is refused, with the reason, when something recorded since
  stands in the way. The deletion and the reinstatement both stay on the audit trail.
- Records deleted before this release were not kept and cannot be reinstated.

### Layout

- Text size, spacing, signature size, the space between signatures and the space above
  them are settings for the whole business, with a live preview.
- Each signature block keeps its own column, and long names wrap inside it.
- When a document would run over by a little, it is drawn closer: blank space first, then
  the arrangement, then the sizes, never below a readable minimum. Whatever sizes are
  chosen, a page is added only when the contents cannot fit on fewer.
- Documents are configured in Settings.

### Location

- The business's location is kept in Settings. A switch shows it on documents, and it can
  be left off any kind of document.

## Consequences

- The archive holds what was deleted, so deleting no longer frees the space it took.
- An invoice line can differ by a pesewa or so from its quantity times its price.

## Goods sent back after billing

Goods returned for good are credited in full, whether or not they were paid for. What had
been paid on them stays the customer's: the receipt's share becomes unapplied, and a
deposit's is held again, to refund or use on another bill. The order's figures take a
cancelled quantity off either as never billed or through its credit note, never both.

## Installing over another version

The installer removes the earlier program files before it copies its own. It used to copy
over them, so a database step from a branch that was never merged stayed behind, gave the
migrations two ends and stopped the application from starting. That step is kept in
`migrations/retired`, outside the main line, so that a database it reached is taken back
off it and brought forward. Data from a version later than the program is refused by name
and left unchanged.
