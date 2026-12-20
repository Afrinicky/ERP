# Usability redesign — 17 December 2026

Goal: a person with no training can set up the business and do a day's core work without
help. Method: a scripted first-day walkthrough on a fresh install, run before and after the
changes, with every point of friction fixed and the walkthrough run again until it completed
unaided. Reviewed with the Impeccable, UI/UX Pro Max, Apple Design, frontend-design and UI
review skills, and against the navigation of Xero, QuickBooks Online, Zoho Books, ERPNext,
Business Central, and Shopify and Square point of sale.

## What the first walkthrough found

| Where | Friction |
| --- | --- |
| Navigation | Fifteen top-level items in six uppercase groups; Finance alone had eleven tabs |
| Naming | The menu said *Procurement*, the page *Purchases*; *Add party*, *Raise in draft*, *Command centre*, *Position* |
| Home | Twelve cards, each with a sentence; nothing said what to do first |
| Every page | A descriptive paragraph under the title, a subtitle on every card, a hint on every field |
| Finding things | No search and no single place to create a record |
| Forms | Every field marked *required* or *optional*; SKU before Name; every party field shown at once |
| Setup | *PRD 28.1* and *the pharmacy terminal reference* shown as palette sources; password rule revealed only after refusal |
| Purchase order | Defaulted to *customer order* with no open order, a dead end |
| Status strip | Four technical states on every screen, needing action in none |

## What the second walkthrough found

Fixed as found:

- **Add product could not be pressed** when the form was opened straight from Home or the
  New menu: the units had not loaded, the Unit box showed *Box* but held nothing.
- **Dialogs put focus on Close**, not on the first field, and returned focus to the wrong
  element on closing.
- **Add stock**: the item picker was squeezed to a sliver beside the quantity stepper.
- **Point of sale**: the amount due sat in *Cash received* as placeholder text, so
  *Complete sale* was disabled with no visible reason. A blank amount now means exact cash,
  and *Complete sale* takes it.
- **Quotation**: the cost from stock filled in as *52.000000*; the list read *1 quotations*.
- **Product search** in quotations and purchase orders was named *Item* to assistive
  technology while labelled *Product* on screen.
- **Purchase order lines** were free text only; they now pick a catalogue product.

## What changed

- Rail grouped as Sell, Stock, Money, with Tax, Affiliates, Documents and Planning under
  **More**. Labels in sentence case. Nothing removed; every address still works.
- Header: search (Ctrl K) across pages, tabs, products and parties; **New** for every
  record; account menu holding the system status. Only a state needing action is shown.
- Home: shortcuts, a **Get started** checklist (product, customer, supplier, stock, first
  quotation) and the to-do queues.
- Plain names: Customers & suppliers, Stock, Deliveries, Tax, Goods received, Supplier
  bills, Add stock, Start shift.
- Page descriptions, card subtitles and explanatory empty-state text removed. Field hints
  behind an information button; rules needed before typing shown under the field.
- Forms: essentials first, the rest under **More details**; SKU suggested from the name.
- Quotation builder: two columns with the total kept in view; advanced line fields folded.
- Point of sale: tap-to-add item tiles; one-click cash sale.

## Decisions taken without asking, since confirmed by the owner

1. Plain, professional wording over the house's formal register.
2. Nothing removed from navigation; rare pages grouped under More.
3. The status strip replaced by the account menu and a header notice (PRD §9.4 states
   still reported).
4. The walkthrough video is silent, with captions.

## Verification

`npm run typecheck`, `npm run build`, the full Python suite, `ruff check`, and
`tools/generate_tokens.py --check` pass. The walkthrough script completes on a fresh
install with no manual step.
