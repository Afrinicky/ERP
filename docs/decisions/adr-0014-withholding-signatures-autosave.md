# ADR-0014: Withholding on quotations, signed documents, and auto-save

Status: accepted · Date: 21 December 2026

## Context

The owner reported four problems on 21 December 2026:

1. A tax rule could not be added, deleted or brought back once withdrawn.
2. A quotation for a company customer showed GH₵0 withholding tax, although the
   withholding rule was in force.
3. Every document printed both "Prepared by" and "Approved by". A business run by one
   person has no one to fill the second block.
4. Work on a form was lost when the operator left the page without saving.

On the open questions the owner decided:

- Withholding is grossed up into the price, and the deduction is shown.
- Every organisation withholds unless its tax treatment says otherwise.
- The person who issues a document signs it.
- One switch turns auto-save on or off for the whole business.

## Decision

### Tax rules

- `POST /taxation/rules` adds a rule, with its conditions in the same transaction. The
  interface offers four kinds:
  - added to the price;
  - included in the price;
  - withheld from us by the customer;
  - withheld by us from a supplier.
- `POST /taxation/rules/{id}/reinstate` brings a withdrawn rule back from today. If its
  last version has not run out, that version is reopened; otherwise a copy of it is
  added as a new version.
- `tax-rule` is a purge kind (ADR-0012). Deleting a rule also deletes:
  - its versions and conditions;
  - every assessment, obligation, filing and override made under it;
  - the allocations of payments to it, with their journal entries.

  The payments themselves are kept and left unallocated.

### Withholding on sales

**Why the quotation showed nothing.** The cause had two parts:

- The context the tax engine evaluates never set `party_is_withholding_agent`, so the
  withholding condition never held.
- Even where it did hold, a withheld amount was dropped from what the quotation
  displayed.

**Who withholds.** `domain.parties.withholds(party_type, tax_treatment)` decides:

| Customer | Withholds |
|---|---|
| Tax treatment `withholding_agent` | Yes |
| Tax treatment `not_withholding` (new) or `exempt` | No |
| Any other organisation | Yes |
| Any other individual | No |

**Pricing.** `domain.pricing.apply_withholding_gross_up` raises a price to
`price ÷ (1 − rate)`. It is applied after commission, to the list price and to the price
after discount alike. The business therefore receives its discounted price once the
customer has deducted the tax, whether the discount is a percentage or a fixed amount.
The gross-up:

- appears as a confidential step, "Withholding tax gross-up";
- is left out of the contribution.

**Quotations.**

- Pricing asks the tax engine as the system, the way invoices already did. A quotation
  therefore carries the same taxes whoever writes it, including a salesperson without
  `tax.view`. Before this change, such a quotation carried no tax at all.
- Each quotation stores `withholding_total` and `tax_exclusions`.
- The builder has a Tax section that lists every applicable tax, each with a switch.
- A rule switched off is not applicable to that quotation.
- The exclusions carry through to the sales order and the invoice.

**Printed totals.** The quotation and the invoice print, after Total:

- "Less withholding tax N%";
- "Net payable".

**Receipts.** A customer receipt records `withheld`:

| Entry | Account |
|---|---|
| Debit: cash | Bank |
| Debit: withheld | 11300, withholding tax recoverable, with the authority as its subledger |
| Credit: the whole amount | Receivables |

### Authorisation block

- Each user keeps a designation and a signature image (PNG, JPEG or WebP, up to 1 MB)
  through `/session/profile`. The image is stored as an attachment owned by the user.
- When a document is rendered, the issuing user is its signatory. The signature is
  embedded as a data URI, scaled to fit a box 35 mm × 8 mm, with the name, the
  designation and the date. This follows the LQMS pattern.
- "Authorised by" is always printed.
- "Prepared by" is printed only when the business preference `documents.show_prepared_by`
  is on. It is off by default.
- Documents the customer signs for keep a blank "Received by" block. A pick list keeps
  "Checked by".

### Auto-save

- `work.autosave` is a business preference, on by default. Everyone signed in can read
  `GET /business/preferences`; only `business.manage` can change it.
- `ui/src/lib/autosave.tsx` keeps a form's state in local storage, under the business
  and the user, while it differs from where the form started. Work older than 30 days
  is dropped.
- Coming back to the form offers "Continue" or "Discard". Typing without choosing keeps
  the newer work.
- Saving the record clears what was kept.
- Forms covered:
  - the quotation builder;
  - a new purchase order for stock;
  - a new customer request;
  - customers and suppliers;
  - a new product.

### Withholding not applied on the document

A quotation or pro forma can go out with the withholding switched off. The customer still
deducts it when paying, so the payment comes short of the document by that amount. The
shortfall is withholding tax suffered, not a debt the customer still owes.

- `tax_sale` evaluates the document again with its switched-off withholding rules back
  on. What they would withhold is returned per line as `unbilled`.
- An invoice keeps that as `withholding_unbilled` beside `withholding_total` (the
  withholding priced in). Their sum is `withholding_expected`. Only `withholding_total`
  is printed.
- An order keeps `withholding_expected`, worked out when it is converted or amended, kept
  to the currency line by line as the invoice will be.
- Each receipt allocation records `withheld`, the part of it that is withholding. What is
  still due on an invoice is what was expected less what has been recognised, never more
  than is outstanding.
- A receipt with no withholding stated (`withheld` left out) works it out. When cash
  leaves an invoice short by no more than the withholding still due, the invoice is
  settled and the shortfall is posted as withheld. Paying in full infers nothing. A part
  payment is taken as cash alone, and the last payment's shortfall carries everything
  that was deducted. Stating `withheld`, zero included, turns the inference off.
- Deposits are cash alone. When an invoice is issued and the deposits applied to it
  leave it short by no more than the withholding still due (within one cent), a receipt
  with no cash and only the withholding is recorded and allocated to it.
- A receipt with no cash and only withholding posts no cash line.
- The order screen prefills both a deposit and a receipt with the balance less the
  expected withholding. An order paid except for its withholding counts as paid.

| Customer pays the document total less withholding not applied | Entry |
|---|---|
| Debit: the cash received | Bank or cash |
| Debit: the shortfall | 11300 Withholding tax receivable, on the authority's subledger |
| Credit: the invoice total | Receivables |

## Consequences

- An organisation customer now pays a grossed-up price unless it is marked "Does not
  withhold". Existing customers who are known not to withhold should be marked so.
- On screen, money is now rounded half up to the currency's places instead of being cut
  short. Grossed-up prices have more than two decimal places, and the screen must agree
  with the printed copy.
- Point of sale still treats no customer as withholding.
- A receipt short of an invoice by the withholding it expected settles the invoice. To
  keep the shortfall owed, state the withholding as 0.
- Orders converted before this change expect no withholding until they are amended. Their
  invoices work it out when issued.
