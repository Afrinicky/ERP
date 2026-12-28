"""The stylesheets a document is laid out with.

Two sheets, because two media. The page sheet is for stock a person files or posts:
generous leading, a ruled table, a totals block aligned right. The roll sheet is for a
thermal printer, where there is no colour, no greyscale worth the name, and 48 to 72
millimetres to work in.

Colour comes in as literal values rather than as the interface's custom properties: a
PDF is rendered outside the browser, where no theme is installed, and a document must
look the same whichever palette the operator happens to be using.
"""

from __future__ import annotations

import re
from decimal import Decimal

from nickland.domain.documents import DocumentLayout, PageFormat

INK = "#111827"
MUTED = "#5B6B79"
RULE = "#D4DCE2"
RULE_STRONG = "#9AA8B2"
BAND = "#F2F6F7"
BRAND_NAVY = "#042249"
BRAND_TEAL = "#119598"


SANS = '"DejaVu Sans", "Liberation Sans", Arial, Helvetica, sans-serif'
"""One stack everywhere on the page, its margins included: on Windows neither of the first
two is installed, and a stack without Arial falls back to a serif."""

BASE_PT = Decimal("9")
"""The body size the sheet below is drawn at; every size scales from it."""

NARROWEST_BLOCK_MM = Decimal("50")
"""The least a signature block is given, whatever gap is asked for."""


def _scaled(sheet: str, layout: DocumentLayout, page: PageFormat) -> str:
    """The sheet with its type set at the size the business chose, smaller on A5."""
    factor = layout.text_size / BASE_PT
    if page is PageFormat.A5:
        factor *= Decimal("0.85")

    def grow(match: re.Match[str]) -> str:
        size = (Decimal(match.group(1)) * factor).quantize(Decimal("0.01"))
        return f"font-size: {size}pt"

    return re.sub(r"font-size: ([\d.]+)pt", grow, sheet)


def signature_widths(
    page: PageFormat, layout: DocumentLayout, blocks: int
) -> tuple[Decimal, Decimal]:
    """The width of each signature block and the gap between them, in millimetres.

    The blocks and the gap fill the page's width. The gap gives way before a block becomes
    too narrow to write a name in. One block alone keeps the width it has beside another.
    """
    across = max(blocks, 2)
    # A hair less than the page, so rounding never sends the last block to a second row.
    width = page.geometry.printable_width_mm - Decimal("0.5")
    narrowest = min(NARROWEST_BLOCK_MM, width / across - 3)
    gap = min(layout.signature_gap, (width - narrowest * across) / (across - 1))
    block = (width - gap * (across - 1)) / across
    cent = Decimal("0.01")
    return block.quantize(cent), gap.quantize(cent)


def page_stylesheet(
    page: PageFormat, *, accent: str = BRAND_TEAL, layout: DocumentLayout | None = None
) -> str:
    """The sheet for printed stock: A4, A5, Letter or Legal."""
    chosen = layout or DocumentLayout()
    return _scaled(_page_sheet(page, accent, chosen), chosen, page)


def _page_sheet(page: PageFormat, accent: str, layout: DocumentLayout) -> str:
    geometry = page.geometry
    space = layout.section_spacing
    row = max(Decimal("1.2"), min(Decimal("2.4"), space / 3)).quantize(Decimal("0.01"))
    head, line = (Decimal("1.4"), Decimal(6)) if layout.fitted else (Decimal(2), Decimal("7.5"))
    return f"""
@page {{
  size: {geometry.css_size};
  margin: {geometry.margin_top_mm}mm {geometry.margin_right_mm}mm
          {geometry.margin_bottom_mm}mm {geometry.margin_left_mm}mm;
  @bottom-left {{
    content: element(runningfoot);
  }}
  @bottom-right {{
    content: "Page " counter(page) " of " counter(pages);
    font-family: {SANS};
    font-size: 7.5pt;
    color: {MUTED};
  }}
}}

* {{ box-sizing: border-box; }}

html {{
  font-family: {SANS};
  font-size: 9pt;
  line-height: 1.42;
  color: {INK};
}}

body {{ margin: 0; }}

/* ------------------------------------------------------------------ masthead */

/* The issuer's identity sits left and the mark sits right, which is the structure
   of the reference documents: the eye reads the sender, then the title, then the
   references, down the left and across to the right. */
.masthead {{
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10mm;
  padding-bottom: 4mm;
  border-bottom: 0.5pt solid {RULE_STRONG};
}}

.masthead__identity {{ max-width: 110mm; }}

.masthead__name {{
  margin: 0 0 1mm;
  font-size: 13pt;
  font-weight: 700;
  letter-spacing: 0.01em;
  color: {BRAND_NAVY};
}}

.masthead__strapline {{
  margin: 0 0 2mm;
  font-size: 8.5pt;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: {accent};
}}

.masthead__address {{
  margin: 0;
  font-size: 8pt;
  line-height: 1.45;
  color: {MUTED};
}}

.masthead__address span {{ display: block; }}

.masthead__mark {{ flex: 0 0 auto; }}
.masthead__mark img, .masthead__mark svg {{ width: 24mm; height: auto; }}

/* -------------------------------------------------------------------- title */

/* The title and the reference block start together at the top. Aligning their
   baselines instead pushed the title down the page whenever the references ran to
   more than three rows, which they usually do. */
.title-row {{
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8mm;
  margin: {space}mm 0;
}}

.title {{
  margin: 0;
  font-size: 17pt;
  font-weight: 700;
  letter-spacing: 0.02em;
  text-transform: uppercase;
  color: {BRAND_NAVY};
}}

/* A table, not a grid: a grid with its columns packed to the end lets a long number run
   past the margin, and the references must end where the rules and the table end. */
.references {{ flex: 0 0 auto; margin-left: auto; font-size: 8.5pt; }}
.references table {{ border-collapse: collapse; margin-left: auto; }}
.references th {{
  padding: 0.4mm 5mm 0.4mm 0;
  font-weight: 700;
  color: {MUTED};
  text-align: right;
  white-space: nowrap;
}}
.references td {{
  padding: 0.4mm 0;
  text-align: right;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}}

/* ------------------------------------------------------------------- parties */

.parties {{
  display: flex;
  gap: 8mm;
  padding: {space * 3 / 5}mm 0 {space * 4 / 5}mm;
  border-top: 0.5pt solid {RULE};
  border-bottom: 0.5pt solid {RULE};
}}

.party {{ flex: 1 1 0; font-size: 8.5pt; }}

.party__label {{
  margin: 0 0 1.2mm;
  font-size: 7.5pt;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: {MUTED};
}}

.party__name {{ font-weight: 700; }}
.party p {{ margin: 0; }}
.party span {{ display: block; }}

/* --------------------------------------------------------------------- items */

.items {{
  width: 100%;
  margin-top: {space}mm;
  border-collapse: collapse;
  font-size: 8.5pt;
}}

.items thead {{ display: table-header-group; }}
.items tfoot {{ display: table-row-group; }}

.items th {{
  padding: {head}mm 2mm;
  font-size: 7.5pt;
  font-weight: 700;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  text-align: left;
  color: {BRAND_NAVY};
  background: {BAND};
  border-top: 0.5pt solid {RULE_STRONG};
  border-bottom: 0.5pt solid {RULE_STRONG};
}}

.items td {{
  padding: {row}mm 2mm;
  vertical-align: top;
  border-bottom: 0.5pt solid {RULE};
}}

.items tbody tr {{ page-break-inside: avoid; }}

.items .num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
.items .sku {{ white-space: nowrap; font-variant-numeric: tabular-nums; }}
.items .idx {{ text-align: right; color: {MUTED}; width: 8mm; }}
.items__note {{ display: block; font-size: 7.5pt; color: {MUTED}; }}

.items__carried td {{
  font-weight: 700;
  background: {BAND};
}}

/* -------------------------------------------------------------------- totals */

/* The totals float right and the notes, terms and payment details flow down the left,
   so a page that cannot take the whole closing still takes what fits: each block
   moves on whole, the totals with it where they do not fit, and nothing is split. */
.closing {{ margin-top: {space}mm; }}
.closing::after {{ content: ""; display: block; clear: both; }}
.closing__left {{ margin-right: 82mm; }}
.closing--single .closing__left, .closing--single {{ margin-right: 0; }}
.closing__right {{
  float: right;
  width: 72mm;
  break-inside: avoid;
  page-break-inside: avoid;
}}
.closing__left > *:first-child {{ margin-top: 0; }}

.totals {{ width: 100%; border-collapse: collapse; font-size: 8.5pt; }}
.totals td {{ padding: 1.4mm 2mm; }}
.totals td:last-child {{
  text-align: right;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}}
.totals tr.rule td {{ border-top: 0.5pt solid {RULE}; }}
.totals tr.grand td {{
  font-size: 10pt;
  font-weight: 700;
  color: {BRAND_NAVY};
  border-top: 1pt solid {BRAND_NAVY};
  border-bottom: 1pt solid {BRAND_NAVY};
}}

.in-words {{
  margin: 3mm 0 0;
  font-size: 8pt;
  font-style: italic;
  color: {MUTED};
}}

/* --------------------------------------------------------------------- blocks */

.block {{ margin-top: {space}mm; page-break-inside: avoid; }}

.block__heading {{
  margin: 0 0 1.5mm;
  font-size: 8pt;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: {BRAND_NAVY};
}}

.block dl {{
  display: grid;
  /* minmax(0, 1fr) rather than 1fr: inside a flex item with a zero basis the bare
     fr track resolves to its own min-content, and a value column the width of its
     longest word breaks "20 Dec 2026" across two lines. */
  grid-template-columns: 34mm minmax(0, 1fr);
  gap: 0.8mm 4mm;
  margin: 0;
  font-size: 8.5pt;
}}

.block dt {{ color: {MUTED}; }}
.block dd {{ margin: 0; }}
.block p {{ margin: 0 0 1mm; font-size: 8.5pt; }}

.payment {{
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 2.5mm 4mm;
  font-size: 8.5pt;
}}

.payment__entry span {{ display: block; }}
.payment__name {{ font-weight: 700; }}

.standout {{
  padding: 2mm 3mm;
  font-size: 8.5pt;
  font-weight: 700;
  border-left: 1.5pt solid {accent};
  background: {BAND};
}}

/* ------------------------------------------------------------------ signature */

.signatures {{
  margin-top: {layout.signature_space}mm;
  break-inside: avoid;
  page-break-inside: avoid;
  font-size: 0;
  white-space: nowrap;
}}

/* Blocks sit side by side as inline boxes, not flex items: a line of inline boxes is
   never split across a page, so the authorisation moves to the next page whole or not
   at all. Their widths are set on them, since they depend on how many there are. */
.signature {{
  display: inline-block;
  vertical-align: top;
  font-size: 9pt;
  white-space: normal;
  break-inside: avoid;
}}

.signature__role {{
  margin: 0 0 2mm;
  font-size: 8.5pt;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: {BRAND_NAVY};
}}

.signature__lines {{ width: 100%; border-collapse: collapse; }}

.signature__lines th {{
  width: 1%;
  padding: 1mm 3mm 0.8mm 0;
  font-weight: 400;
  font-size: 8.5pt;
  color: {MUTED};
  text-align: left;
  vertical-align: bottom;
  white-space: nowrap;
}}

/* A long name or designation takes a second line rather than losing its end. */
.signature__lines td {{
  height: {line}mm;
  padding: 1mm 0 0.8mm;
  border-bottom: 0.5pt solid {RULE_STRONG};
  vertical-align: bottom;
  color: {INK};
  overflow-wrap: anywhere;
}}

.signature__name td {{ font-weight: 600; }}

.signature__signature td {{ height: {layout.signature_height + 2}mm; }}

/* Beneath the totals, a lone block takes the width of its column. */
.closing__right .signature {{ width: 100% !important; margin-right: 0 !important; }}

/* A narrow block has no room for the labels beside the values: they go above. */
.signatures--narrow .signature__lines,
.signatures--narrow .signature__lines tbody,
.signatures--narrow .signature__lines tr,
.signatures--narrow .signature__lines th,
.signatures--narrow .signature__lines td {{ display: block; width: auto; }}
.signatures--narrow .signature__lines th {{ padding: 1.2mm 0 0; font-size: 7.5pt; }}
.signatures--narrow .signature__lines td {{ height: auto; min-height: 5.5mm; padding-top: 0; }}
.signatures--narrow .signature__signature td {{ min-height: {layout.signature_height + 1}mm; }}

.signature__image {{
  display: block;
  max-width: 100%;
  height: {layout.signature_height}mm;
  object-fit: contain;
  object-position: left bottom;
  mix-blend-mode: multiply;
}}

/* --------------------------------------------------------------------- footer */

.runningfoot {{
  position: running(runningfoot);
  font-size: 7.5pt;
  color: {MUTED};
}}

/* ------------------------------------------------------------------ watermark */

/* A preview must be unmistakable on paper as well as on screen, so the mark is
   printed rather than drawn behind the content where a mono printer would lose it. */
.watermark {{
  position: fixed;
  top: 44%;
  left: 0;
  right: 0;
  text-align: center;
  font-size: 54pt;
  font-weight: 700;
  letter-spacing: 0.12em;
  color: rgba(17, 149, 152, 0.14);
  transform: rotate(-24deg);
}}
"""


def roll_stylesheet(page: PageFormat) -> str:
    """The sheet for a thermal roll.

    A thermal head prints black dots on heat-sensitive paper. Greys dither into
    smudge, hairlines disappear, and the paper is 48 or 72 millimetres wide. So this
    sheet uses no colour, no fill, dashed rules, and a monospaced face that keeps the
    figure columns aligned on a printer with no font of its own.
    """
    geometry = page.geometry
    narrow = page is PageFormat.ROLL_58
    base = "8pt" if narrow else "8.5pt"
    return f"""
@page {{
  size: {geometry.css_size};
  margin: {geometry.margin_top_mm}mm {geometry.margin_right_mm}mm
          {geometry.margin_bottom_mm}mm {geometry.margin_left_mm}mm;
}}

* {{ box-sizing: border-box; }}

html {{
  font-family: "DejaVu Sans Mono", "Liberation Mono", monospace;
  font-size: {base};
  line-height: 1.3;
  color: #000000;
}}

body {{ margin: 0; }}

.receipt {{ width: 100%; }}

.receipt__name {{
  margin: 0;
  font-size: {"10pt" if narrow else "11pt"};
  font-weight: 700;
  text-align: center;
  letter-spacing: 0.02em;
}}

.receipt__strapline,
.receipt__contact {{
  margin: 0;
  text-align: center;
  font-size: {"6.5pt" if narrow else "7pt"};
}}

.receipt__title {{
  margin: 2mm 0 1mm;
  text-align: center;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}}

.rule {{
  margin: 1.5mm 0;
  border: 0;
  border-top: 1px dashed #000000;
}}

.pair {{
  display: flex;
  justify-content: space-between;
  gap: 2mm;
}}

.pair span:last-child {{ text-align: right; white-space: nowrap; }}

.line {{ margin-bottom: 1mm; }}
.line__name {{ display: block; }}
.line__detail {{
  display: flex;
  justify-content: space-between;
  gap: 2mm;
}}

.total {{ font-weight: 700; font-size: {"9pt" if narrow else "10pt"}; }}

.receipt__footer {{
  margin-top: 2mm;
  text-align: center;
  font-size: {"6.5pt" if narrow else "7pt"};
}}

.receipt__words {{
  margin: 1mm 0 0;
  font-size: {"6.5pt" if narrow else "7pt"};
}}

/* The feed the cutter needs, so the last line is not sheared off. */
.receipt__feed {{ height: 10mm; }}
"""
