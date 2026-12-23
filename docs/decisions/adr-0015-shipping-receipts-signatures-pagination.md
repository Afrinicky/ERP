# ADR-0015: Shipping bought-in goods, payment receipts, required signatures, and page breaks

Status: accepted · Date: 22 December 2026

## Context

The owner reported these problems on 22 December 2026:

1. A sales order of reagents bought in for the customer could not be shipped. Raising
   an invoice refused with "Nothing on this order remains to be billed on what has been
   delivered", although nothing had been delivered.
2. It was unclear which document travels with the goods: the invoice or the waybill.
3. A customer's payment had no receipt document. Only a till sale had one.
4. A signature should be uploaded once and printed wherever its owner authorises a
   document, as LQMS does.
5. "Download a template" on the import screen did nothing in the desktop window, and
   suppliers and products needed a dependable bulk import.
6. Previewing a template failed with "Permission denied" on `document.pdf`.
7. Every document should have a heading that names it, such as "Payment Receipt".
8. The receiver's designation should be printed on the waybill and invoice.
9. Part of the authorisation could fall onto the next page, although the page still
   had room.

## Decision

### Goods bought in for an order ship like stock

- Non-stock lines are prepared, packed, dispatched and delivered like stocked lines.
  They have no stock to reserve or move, so only the quantities are recorded.
- A non-stock line can ship what has been received for it, less what is already on
  shipments that are not cancelled.
- Services are never shipped.
- The order's steps show "Prepare shipment" whenever a line ships, and offer the
  waybill PDF once one is issued.

### Waybill and invoice

- The waybill (delivery note) travels with the goods. The receiver signs it on
  delivery.
- The invoice asks for payment. It is raised on what was delivered, or ahead of
  delivery when the customer pays before the goods leave.
- Each prints under its own heading.

### Payment receipt

- A customer payment can be printed from its row in Receipts.
- It lists each invoice paid, and anything paid on account.
- The total is what was received, with the amount in words. Its terms give the date,
  the account paid into, the reference and any tax withheld.
- It prints on A4 with the authorisation block. A till sale keeps its roll receipt.
- It is issued once: printing it again returns the same document.

### Headings

- Each document prints under a heading that names it:
  - a customer payment prints "Payment Receipt";
  - a till sale prints "Sales Receipt";
  - the other kinds keep their own names, such as "Waybill", "Invoice" and
    "Pro Forma Invoice".
- A heading set in the designer still takes precedence.

### Required signatures

- A document that prints "Authorised by" is refused unless the issuer has a signature
  on file. The refusal opens "My profile and signature", where it can be added.
- An administrator with `user.manage` can add or replace a user's signature under
  Users.
- The rule is on by default, and Settings → Preferences can turn it off.
- Previews are never refused.

### Signature blocks and page breaks

- Every block prints four ruled lines: Name, Designation, Signature and Date.
  - Lines whose details are known are filled in.
  - The others are left blank for the signer to write on.
- "Received by" is filled from the proof of delivery: the receiver's name and
  designation.
- The blocks sit side by side on one line, which a page break cannot split. The
  authorisation therefore moves to the next page whole, and only when it does not fit
  where it would follow.
- The closing area no longer moves as one piece.
  - The totals float on the right.
  - Notes, terms and payment details flow down the left, block by block.
  - Each block is kept whole, so a page holds as much as fits before anything moves
    on.

### Import and saving files

- Imports accept CSV and Excel (.xlsx).
  - CSV may be in UTF-8 or Windows-1252, separated by commas, semicolons or tabs.
  - The notes row of the downloaded template is skipped.
- Downloads go through the desktop window's save path, so the template download works
  there.
- A document whose file name is held open by another program is saved beside it as
  "name (2).pdf", and so on.
- Previews are named "… preview".

## Consequences

- Test fixtures and the phase scripts sign as the issuer, or turn the signature rule
  off. The rule has its own tests.
- A business that issues documents for people who have no signature on file must add
  the signatures first, or turn the rule off.
