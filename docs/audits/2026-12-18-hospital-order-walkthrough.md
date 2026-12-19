# Hospital order walkthrough — 18 December 2026

Goal: a hospital asks for a quote on items the business does not stock, and the order runs
to the end without the operator getting stuck or hunting for the next screen. The stages are:

1. Record the request.
2. Get the seller's prices.
3. Quote with a markup and send the pro forma.
4. Record the hospital's acceptance.
5. Take the payment, or don't.
6. Order from the seller.
7. Receive and inspect the goods.
8. Pack and dispatch with the waybill.
9. File the signed waybill the hospital sends back.
10. Invoice and collect payment, which closes the order.

Method: scripted on a fresh install and run in two scenarios. In A, Korle Bu Teaching
Hospital pays up front. In B, Ridge Regional Hospital pays after delivery. Each stage was run
on its own, every point of friction was fixed where it appeared, and the stage was run again
before moving on. Both scenarios were then recorded end to end as one captioned video.

## What was found and fixed

| Stage | Friction | Fix |
| --- | --- | --- |
| Request | Products added from a request or quotation were *procured on demand*, so the order later said it had nothing to ship | They are added as stocked items |
| Sourcing | The order list's *Fulfilled* meant only that the goods had been bought | Sourcing states renamed: *To source*, *Part sourced*, *Sourced* |
| Receiving | Goods held for inspection left the order with no next step | The order offers *Inspect goods* and opens the inspection over the order |
| Receiving | The receipt form squeezed each line into a narrow grid | Lines wrap to the width available |
| Dispatch | Dispatch was refused because the customer had no address, and there was nowhere to record one | Customers and suppliers keep an address, entered with them or later; dispatch fills it in |
| Dispatch | *Deliver to* suggested a hard-coded hospital | It shows the customer's own address |
| Dispatch | The waybill had to be found and opened by hand | Dispatching opens the waybill for printing |
| Dispatch | Preparing, dispatching and recording the delivery each moved the operator to *Deliveries*, away from the order | All three open over the order |
| Delivery | The signed copy could only be drawn on screen | A photo or scan of the signed waybill can be filed, with a preview |
| Waybill | The dispatch details printed twice, and the payment details were squeezed one word per line | Dispatch details print once; payment details print in two columns |
| Quotation PDF | It took a new number from the document sequence instead of the quotation's own | It carries the quotation's number, and asking again returns the same copy |
| Invoice | Tax lines read *covid at 0%* | Each tax prints under its own name and rate |
| Invoicing | For an order with no stock items, the progress bar waited for a dispatch that would never come | Such orders skip shipping and are invoiced on what was ordered |
| Payment | Amounts on the order were added up in the browser, against the architecture rule | The server reports what has been paid, what is left and what the invoices owe |
| Payment | The amount owed pre-filled as *16005.4700* | Pre-filled to the pesewa |
| Close | A finished order still read *Sourced*, so nothing showed that it had closed | The list shows each order's stage, ending in *Completed* |

## Links between records

Checked while the walkthrough ran, and fixed:

| Where | Friction | Fix |
| --- | --- | --- |
| Product › Suppliers | After *Link supplier* and adding a new supplier, the operator came back to the product's details with the link form gone | Coming back reopens the link form on the Suppliers tab with the new supplier in it |
| Purchase order for stock | The supplier was a fixed list; a supplier not on file meant abandoning the order | The supplier is searched for, and a new one can be added and brought back; so can a product not in the catalogue |
| Supplier › New purchase order | The supplier was not carried into the form | The form opens with the supplier chosen |
| Every page | Two changes to the address made one after the other undid each other, so a cleared instruction could come back | Changes start from the address as it stands, so they stack |
| Record a receipt, Take a deposit | The payer was a bare search with no way to add someone not on file | The customer is searched for as everywhere else; a new one can be added and the payment comes back as it was left |
| Point of sale › Customer | A buyer not on file could not be put on the sale | *Add as a new customer* returns to the till with them on the open sale |
| Stock › Add stock | An item not yet in the catalogue meant closing the form | *Add as a new product* returns to the form with the item on the line it was added for |
| Order, quotation, request, invoice, purchase order, shipment | Each named the others as plain text, so the operator had to find them by hand | Each names the records it is tied to across its top, and each name opens that record |
| Customer or supplier record | Nothing showed what had been done with them | The record lists their quotations, orders and invoices, or purchase orders, each opening its record |
| Lists | Customer, supplier and order names were plain text | They open the customer, supplier or order |

## Result

Both scenarios ran from request to *Completed* unaided, with the next step always a button
on the order:

- Scenario A: deposit, then invoice settled by the deposit.
- Scenario B: invoice, then the payment pre-filled with the amount owed.

The pro forma, quotation, purchase order and waybill all printed the payment details chosen
for them. In scenario B the quotation printed GCB Bank and Ecobank, with MTN mobile money
left off.
