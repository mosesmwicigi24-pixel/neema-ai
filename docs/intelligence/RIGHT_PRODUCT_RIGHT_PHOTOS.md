# The right product, the right photos

Built 14 December 2026 after the owner's screenshots of a Messenger chat. This is what was built
and what is known. The earlier options paper is `PHOTO_FINISH_FILTER_PROPOSAL.md`.

## The incident

A customer asked for the communion trays, was shown the range, pointed at the gold tray, agreed
one of it, and was then sent the Silver Communion Tray's photos "in the meantime". Two of those
photos were shelf pictures with gold trays in them.

## What the code showed

- All product photos leave through one tool, `send_product_cards`. One product named sends its
  card and then its gallery; several products send one card each.
- A single product sent up to six photos (the card and five more), not only the primary.
- The Hub already marks one photo primary and gives the rest a sort order. Neema keeps that order.
- The instructions already say "chosen means chosen" and "never silently substitute". Nothing
  checked them where the photos leave.
- The owner's standing rule is that stock is never a customer topic and everything is available.
  So telling him the gold tray was available followed the rule; the unnecessary step was offering
  silver.
- The existing photo check reads only vestment photos, for the kind of item. Tray photos were
  never read.
- The customer's order (the cart) is already a kept record that the model cannot quietly rewrite:
  a removal needs the customer's own words, quoted and found in the chat.

## What was built, as one unit

1. **Four photos of a product at most.** The Hub's primary, then the next three in the Hub's
   order. Staff choose the angles by ordering the photos in the Hub (for a tray: covered, half
   open, with its cups, lid off). The owner first said three, then four. Setting:
   `PRODUCT_PHOTOS_MAX` (4).
2. **A finish reading of catalogue photos.** For goods whose name states one finish (gold, silver,
   wooden; aluminium counts as silver), each photo is read once and asked two things: the finish of
   the main item, and any other finish on separate items in the picture. A photo whose main item is
   another finish, or that shows two finishes side by side, is recorded. Vestments are not judged:
   a fabric colour is not a finish. An unsure reading keeps the photo, and a product is never left
   with no photo by this check. Setting: `CATALOG_PHOTO_FINISH` = `shadow` (record, send as before,
   tell nobody), `live` (leave those photos out, tell staff once per photo), `off`.
3. **The item they chose stays theirs.** Once an item is on the customer's order, the same item in
   another finish or colour is sent only when the tool is given the customer's own words asking to
   see or compare it, and those words are found in the chat. This is the rule a removal from the
   order already follows. Setting: `CHOSEN_ITEM_GUARD` = `live`, `shadow` (count, send as before),
   `off`.

4. **A general question shows every one of the kind.** "Do you have trays?" sends one card for
   every tray, main photo each, cheapest first (the owner: "send the primary of every tray"). The
   card tool takes the kind (`all_of`) and gathers the products itself. A range the owner already
   declared ("communion trays", "golden trays", "communion cups") is used exactly as declared;
   otherwise it is every product whose name is of that kind. Up to `PRODUCT_RANGE_MAX` (10, what
   one Messenger carousel holds); beyond that the cheapest are shown and Neema is told how many
   were left out. Before this she showed two or three, six at most.

No new table and no staff approval screen. Her written instructions gain one sentence: the
exception to "never dump the menu" for a general question about one kind.

## How each situation comes out

| Situation | Result |
|---|---|
| "Do you have trays?", nothing chosen | One card for every tray, main photo each, cheapest first |
| Undecided | Same |
| One product with six photos | Its first four in the Hub's order |
| "Gold or silver?" before a choice | Both cards, as before |
| An item is on the order and its card is asked for | Sent, with up to two more angles |
| An item is on the order and another finish is sent unasked | Not sent; the tool says why and what to do |
| "Show me the silver too" after choosing gold | Sent, on the customer's words |
| A different product altogether | Sent, as before |
| A set, or a name with two finishes or none | Not judged for finish |
| The order cannot be read | Sent, as before |

## Tests

`apps/api/tests/test_right_product_right_photos.py` replays the conversation with the customer's
details removed and covers each row above, the finish reading and its judgement, the hourly read's
limit, shadow and live, and the Hub's photo order. No model is called in any test.

## Not verified

- Whether the gold tray was on the customer's order at the moment the silver photos went out. If
  it was only agreed in words and never put on the order, the chosen-item check would not have
  fired; the written rule would be all that stood.
- How well the vision model reads gold and silver on these photos. That is what shadow mode is
  for: `/api/health` → `catalog_photos.finish` lists what it would leave out.
- The galleries themselves were not inspected; that the shelf pictures belong to the silver tray
  is read from the screenshot.
- A model sending the other finish by quoting an unrelated sentence of the customer's: the check
  confirms the words are theirs, not what they mean.
- Whether Neema uses `all_of` for a general question in practice. No model check was run.
- Nine cards on WhatsApp are nine messages in a row; how that reads to a customer is not tested.

## Cost

Seventeen catalogue products state one finish. Their photos are read once, at most 20 an hour.
Estimated at well under one dollar in total, from the cost of the existing photo reads; not
measured.

## Switching on and off

- Finish filter: set `CATALOG_PHOTO_FINISH=live` after the shadow list has been checked.
- Roll back any part with its setting: `PRODUCT_PHOTOS_MAX=6`, `CATALOG_PHOTO_FINISH=off`,
  `CHOSEN_ITEM_GUARD=off`. The general-question path is used only when Neema passes `all_of`.
  No data migration either way.
