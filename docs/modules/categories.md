# Categories and Units

## Category codes

A new category is given a code made from its name unless one is typed, as a product is
given its SKU. The owner asked for this on 20 December 2026.

| Name | Code |
| --- | --- |
| Consumables | `CON` |
| Chemistry Reagents | `CHR` |
| FBC Reagents | `FBR` |
| Medical imaging equipment | `MIE` |

One word gives its first three letters; two words give the first two letters of the first
and the first letter of the second; three or more give the first letters of the first
three. Linking words (`of`, `and`, `for`…) are passed over and accents dropped. Where a
category already holds the code, a number follows it: `CON2`, `CON3`.

The form shows the code the category would be given as the name is typed, marked
"Automatic". Typing over it keeps the typed code; "Use automatic" goes back. A code is
3 to 40 characters and is stored in lower case. The two letters a product SKU takes from
its category are read from this code.

## Amending

A category's name, code and parent can be changed in the Categories and units window.
Moving a category takes everything beneath it; a category cannot be put inside itself or
anything beneath it, and nesting stops at six levels. Products keep their category, and
SKUs already given keep their letters. A category can be withdrawn and restored.

A unit's name, plural and decimal places can be changed; what it measures and how many
base units it holds cannot, as every quantity recorded in it was converted by them.

## Deleting

"Delete permanently…" sits at the end of each row's menu and needs the sentence it names
typed. See [ADR-0012](../decisions/adr-0012-permanent-delete.md) for what goes with a
category, and why a unit in use is withdrawn rather than deleted.
