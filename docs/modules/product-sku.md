# Automatic Product SKUs

## Purpose

A new product is given a SKU without anyone having to invent one, and anyone adding a
product can still type their own. On 2026-12-19 the owner asked for a short code in the
form `CT0107B`: two letters from the name, a running number, and a check letter.

## How other systems do it

| System | What fills the code | Override |
| --- | --- | --- |
| Microsoft Business Central | A number series set in Inventory Setup ("Item Nos.") | Allowed where the series permits manual numbers |
| ERPNext | A naming series, or the item code; variants add attribute abbreviations | Item code typed instead |
| Odoo | Nothing by default; common add-ons fill the internal reference from a category prefix and a sequence, only when the field is left empty | Typed reference kept |
| Zoho Inventory and Commerce | A pattern of segments (item name, attributes, custom text), each limited to its first or last letters | SKU typed instead |

Retail guidance converges on a short, readable start and a running number at the end that
guarantees uniqueness (Shopify, Lightspeed, Square, Plytix).

Nickland takes Zoho's readable start (letters of the name) and Business Central's number
series. The series is a numbering sequence like any document's, so it is claimed atomically
and a number is never handed out twice. Like Odoo's add-ons, it fills only a SKU left blank.
The check letter is picked the way the control letter of the Spanish identity card (DNI) is,
so a code typed at the till with a digit wrong is caught.

## The format

The default pattern is `{initials}{counter:4}{check}`.

| Product | SKU |
| --- | --- |
| Patient monitor, 5-parameter | `PM0001G` |
| Syringe pump, single channel | `SP0002Y` |
| Box of gloves | `BG0003R` |
| Stethoscope | `ST0004V` |

The last letter depends on the rest; `CT0107` gives `CT0107B`.

- `{initials}` is the first letter of each of the first two words of the name, so
  "Patient monitor" gives `PM`. A one-word name gives its first two letters, so
  "Stethoscope" gives `ST`.
- Linking words (a, an, and, of, for, the, with, in, on, to, by, or, per) are passed over,
  unless the name has no other words.
- Figures and accents are dropped, so "Écran plat" gives `EP`.
- A name with fewer than two letters is made up with `X`.
- `{category}` is the initials of the category code, so `medical_equipment` gives `ME`.
- A blank part closes up, so `{category}-{initials}{counter:4}{check}` gives `PM0001G` for
  a product with no category, and `ME-PM0001Q` for one in Medical equipment.
- The running number is shared by every product. It never restarts.
- A number whose SKU someone has already typed by hand is passed over.

### The check letter

`{check}` is worked out from the letters and digits before it; separators and case are not
counted.

1. Each character takes its base-36 value: `0`–`9` are 0–9, `A`–`Z` are 10–35.
2. The value is multiplied by its position: 1 for the first character, 2 for the second,
   and so on, starting again at 1 after the 22nd.
3. The products are added up and the total divided by 23.
4. The remainder picks a letter from `ABCDEFGHJKLMNPQRSTVWXYZ`. I, O and U are left out,
   being read as 1, 0 and V.

Because 23 is prime and neighbouring positions have different weights, a wrong digit or
two neighbouring digits swapped always gives a different letter. So does a wrong letter,
except A for X, B for Y or C for Z, whose values are 23 apart. Tried against every code from
`AA0000` to `ZZ0019` (13,520 codes), no wrong digit and no swapped pair of digits went
unnoticed.

At the till, a scanned or typed code that has the shape of an automatic SKU (two letters,
four or more digits, a letter) but fails its check is reported as possibly mistyped,
rather than as simply unknown.

## Rules

1. A SKU left blank on the form, in the API (`sku` omitted, `null` or empty) or in an import
   row is taken from the series when the product is saved, inside the same transaction.
2. A typed SKU is validated and checked for uniqueness as before. It does not use a number.
3. The form shows the SKU the product would be given now, from
   `GET /api/v1/products/next-sku`. Nothing is taken until the product is saved, so a
   product saved by someone else in between can push the saved SKU one number higher.
   The confirmation names the SKU actually given.
4. A variant's SKU still derives from its parent's SKU and its attribute values.
5. Existing SKUs are never changed.

## Settings

The series is listed as "Product SKU" under Settings → Document numbering.

- Its pattern may use `{initials}`, `{category}`, `{check}`, `{prefix}`, the date
  placeholders and `{counter}`.
- It must include `{counter}`.
- It must make a valid SKU from the longest initials, category and running number it will
  meet.
- It cannot be set to restart, because a restarted series would offer SKUs already in use.
- `{initials}`, `{category}` and `{check}` are refused in any document pattern.
- A designed document type cannot take the code of a built-in series.

## Import

A product row with no SKU matches the one product of the same name (case and spacing
aside), as Zoho's item import does, so importing a file without SKUs twice does not add every
product twice. A name shared by two products refuses the row and asks for a SKU. A name
matching no product adds one with the next automatic SKU.

## Existing businesses

Migration `5c2e8f1a9d47` gives every business set up before it the series
`{initials}{counter:4}{check}`, starting at 1 and never restarting. Existing SKUs are left
as they are.

## Test obligations

- `tests/unit/test_catalogue_rules.py`: the initials, the category part and the check
  letter.
- `tests/unit/test_organisation.py`: the pattern, the blank-part rule and the checks.
- `tests/integration/test_catalogue.py` (`TestAutomaticSku`, `TestSkuSeries`):
  - allocation, the override and passing over typed numbers;
  - the preview, the category-led pattern and variants;
  - the series settings.
- `tests/integration/test_importing.py` (`TestRowsWithoutSku`): rows without a SKU.
- `tests/integration/test_pos.py`: a mistyped automatic SKU at the till.
- `tests/e2e/test_automatic_sku.py`: the API and the numbering settings.
