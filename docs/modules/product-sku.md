# Automatic Product SKUs

## Purpose

A new product is given a SKU without anyone having to invent one, and anyone adding a
product can still type their own. The owner chose the format on 2026-12-19: the first
letters of the name, then a running number.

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

## The format

The default pattern is `{name}-{counter:4}`.

| Product | SKU |
| --- | --- |
| Patient monitor, 5-parameter | `PAT-MON-0001` |
| Syringe pump, single channel | `SYR-PUM-0002` |
| Box of gloves | `BOX-GLO-0003` |
| Stethoscope | `STE-0004` |

- `{name}` is the first three letters of each of the first two words of the name.
- Linking words (a, an, and, of, for, the, with, in, on, to, by, or, per) are passed over.
- Accents are dropped.
- A name with no letters or digits gives `ITEM`.
- `{category}` is the first three letters of the first word of the category code, so
  `medical_equipment` gives `MED`.
- A blank part closes up, so `{category}-{name}-{counter:4}` gives `PAT-MON-0001` for a
  product with no category.
- The running number is shared by every product. It never restarts.
- A number whose SKU someone has already typed by hand is passed over.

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

- Its pattern may use `{name}`, `{category}`, `{prefix}`, the date placeholders and
  `{counter}`.
- It must include `{counter}`.
- It must make a valid SKU from the longest name, category and running number it will meet.
- It cannot be set to restart, because a restarted series would offer SKUs already in use.
- `{name}` and `{category}` are refused in any document pattern.
- A designed document type cannot take the code of a built-in series.

## Import

A product row with no SKU matches the one product of the same name (case and spacing
aside), as Zoho's item import does, so importing a file without SKUs twice does not add every
product twice. A name shared by two products refuses the row and asks for a SKU. A name
matching no product adds one with the next automatic SKU.

## Existing businesses

Migration `5c2e8f1a9d47` gives every business set up before it the series
`{name}-{counter:4}`, starting at 1 and never restarting.

## Test obligations

- `tests/unit/test_catalogue_rules.py`: the name and category parts.
- `tests/unit/test_organisation.py`: the pattern, the blank-part rule and the checks.
- `tests/integration/test_catalogue.py` (`TestAutomaticSku`, `TestSkuSeries`):
  - allocation, the override and passing over typed numbers;
  - the preview, the category-led pattern and variants;
  - the series settings.
- `tests/integration/test_importing.py` (`TestRowsWithoutSku`): rows without a SKU.
- `tests/e2e/test_automatic_sku.py`: the API and the numbering settings.
