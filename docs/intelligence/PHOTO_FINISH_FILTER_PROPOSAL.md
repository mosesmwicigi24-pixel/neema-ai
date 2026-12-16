# Sending the right photos: gold, silver and other finishes

Status: proposal, 14 December 2026. Nothing in this document is built.
Written for review by a second reader. The questions for the reviewer are in section 9.

## 1. What this is about

Bethany House sells church goods (communion trays, chalices, vestments). Neema is the AI sales
assistant that answers customers on WhatsApp, Messenger and Instagram. She can send product
cards and photos from the shop's catalogue.

The owner saw a chat where a customer clearly chose a gold tray and was then sent photos that
mixed silver and gold trays. He wants a strong filter so that a gold request gets gold photos and
a silver request gets silver photos, and the same for other products. He also wants the filter not
to close off general enquiries, undecided customers, or gold-versus-silver comparisons.

## 2. What happened in the chat (from the owner's screenshots)

A customer in Côte d'Ivoire, on Messenger, writing in French. In order:

1. He asks for "the price", then names the communion tray.
2. Neema lists five trays with prices: small wooden ($30), wooden ($50), aluminium ($70),
   silver ($180), golden ($220).
3. He asks her to show the different trays. She sends one album of four photos, silver and gold
   together. This is what he asked for.
4. He sends a photo of a phone screen showing a gold tray and writes "we want that".
5. Neema names the Golden Communion Tray, $220, with its 40 cups, and says it is available.
6. He confirms one tray. She confirms the order line and asks for his city.
7. He asks the price in CFA francs. She says there is no CFA price and the order is billed in
   dollars. He replies that he is in Côte d'Ivoire.
8. Neema sends an album of four photos: a silver tray, two shelf photos showing stacks of gold and
   silver trays together, and another silver tray. Her text says the team is confirming the Golden
   Communion Tray and "in the meantime, here is the Silver Communion Tray".

Step 8 is the complaint. He chose gold at step 4 and received silver photos, some of them with
gold trays also in the picture.

## 3. How photo sending works today (read from the code)

- Neema sends photos by calling a tool with exact product names. The tool, not the model, picks
  the photos.
- One product named: its card is sent, followed by the rest of that product's gallery from the
  shop's catalogue, up to five more photos.
- Several products named: one card each, primary photo only, no galleries.
- A photo check is already live (since 7 December). Each catalogue photo is read once by a vision
  model and asked what kind of item it shows. A photo that shows a different kind from its
  product's name (a chasuble on a cassock) is left out and staff are told. It checks kind only. It
  does not check finish or colour.
- The public catalogue lists the Golden Communion Tray as out of stock and the Silver Communion
  Tray as in stock.

## 4. Why step 8 happened

Two separate causes.

**Cause 1: she sent a different product from the one chosen.** She named the Silver Communion
Tray in the tool call, most likely because the golden one is out of stock. She did not tell the
customer it was a substitute or why. Evidence: her own text in step 8 and the stock flags.

**Cause 2: the silver tray's gallery contains photos that show gold trays.** The shelf photos in
step 8 came from the silver product's own gallery. This is read from the screenshot; the galleries
themselves were not inspected.

A third problem, outside the photo question: in step 5 she said the golden tray was available
while the catalogue says out of stock.

## 5. Scenarios the design must handle

| # | Situation | What the customer should get | Risk if handled badly |
|---|---|---|---|
| 1 | General enquiry: "your communion trays?" | One card per tray in the family, each finish shown | Blocked by an over-strict filter; customer sees only one |
| 2 | Looking, not chosen yet | Same as 1, then a question: which one? | Pushed to one finish too early |
| 3 | Comparison: "gold or silver?", "what is the difference?" | The two products side by side, each named and priced | A filter that forbids showing two finishes kills the comparison |
| 4 | Chosen by name: "the golden one" | Only the golden product's photos | Silver photos, or mixed photos, arrive |
| 5 | Chosen by picture or video: he sends a photo of the gold tray | Same as 4 | Same as 4; also a wrong identification of his picture |
| 6 | Chosen, but out of stock | The chosen one first; a substitute only if labelled as a substitute, with the reason | Silent switch to another finish (what happened) |
| 7 | Chosen, then asks to see others | Back to 1 or 3 | A "lock" that refuses to show alternatives |
| 8 | A set that contains both finishes | The set's photos, which rightly show both | The filter removes the set's correct photos |
| 9 | Finish not in the product name (garments by colour, items with one finish) | Photos unchanged, or filtered by colour where the name states one | Photos removed because the reader could not classify them |
| 10 | The photo cannot be read with confidence | Photo is kept | Good photos disappear from galleries |
| 11 | Customer asks for a finish we do not sell | She says so and offers what exists, labelled | An invented product or a wrong photo |

## 6. Options

### A. Check every catalogue photo for finish or colour

Extend the existing photo check. When a photo is read, also record the finish or colour of the
main item and whether another finish is prominent in the frame. A product whose name states a
finish (gold, silver, wooden, aluminium; white, black, red for garments) sends only photos read as
that finish. Mixed photos are left out of single-product galleries. Staff get a list of photos to
fix in the catalogue.

- For: works for every product, not only trays. Uses a mechanism that is already live and tested.
  Read once per photo, so the cost is small and paid once. Applies in every scenario, including
  general enquiries and comparisons. Produces the clean-up list for option C.
- Against: depends on a vision model reading metal finishes correctly; polished gold and silver
  under coloured light can be misread. A wrong reading removes a good photo. Needs a rule for
  low-confidence readings (scenario 10) and for sets (scenario 8). A product could be left with no
  photo.

### B. Stay on the chosen item

Record the product the customer has chosen. While a choice stands, the photo tool will not send a
different finish of the same kind unless the customer asked for alternatives, or Neema's reply
states that it is a substitute and why. The customer's latest request always wins.

- For: fixes cause 1 directly. No model cost. Does not affect scenarios 1, 2 and 3.
- Against: "chosen" has to be detected, and detection can be wrong in both directions: a choice
  missed (no protection) or a choice assumed (alternatives withheld). Needs a clear rule for when
  the choice lifts (scenario 7). Adds state to the conversation.

### C. Clean the galleries in the catalogue

Remove shelf photos from single-product galleries so each finish has only its own photos.

- For: removes cause 2 at the source. No code. Helps the website as well.
- Against: manual; relies on staff; new photos can reintroduce the problem. Does nothing for
  cause 1.

### D. Model the tray family explicitly

Define families with finishes (communion tray: gold, silver, wooden, aluminium). A general
question combines one photo per finish; a named finish separates to that one.

- For: makes "separate versus combine" an explicit rule.
- Against: mostly what already happens (several products give one card each). New data to
  maintain. Does not by itself stop a wrong photo inside a gallery.

## 7. Recommendation and reasons

Build A and B together, then use A's list to do C. Leave D.

1. The two causes are independent. A alone would still let her send the silver product to a
   customer who chose gold. B alone would still let gold trays appear in the silver gallery.
2. A is the only option that protects every scenario, because it acts on the photo, not on the
   conversation. General enquiries and comparisons stay open; they simply use checked photos.
3. B is narrow by design. It only acts in scenarios 4 to 6 and lifts in scenario 7, so it cannot
   close a sale that depends on showing alternatives.
4. Both sit in code, not in the model's instructions. The tool decides which photos leave, so the
   result does not depend on the model remembering a rule.
5. C is the permanent cure for cause 2 but cannot be relied on alone.

Proposed safeguards:

- A low-confidence reading keeps the photo (scenario 10).
- A product is never left without a photo because of the finish check; the primary photo stays.
- Sets whose name or description includes both finishes are exempt (scenario 8).
- Photos showing two finishes are allowed in a comparison reply, and kept out of single-product
  galleries. This is an open decision for the owner.
- Start in "shadow" mode: record what would be removed for a few days, review the list, then
  switch on.

## 8. What is not known

- The galleries were not inspected; cause 2 is inferred from one screenshot.
- How accurately a vision model reads gold versus silver on these photos has not been measured.
  An earlier check on six product videos identified the exact tray product about two times in
  three, and confused gold and silver lidded trays when the lid hid the cups.
- How often customers are sent a different finish from the one they chose is not measured.

## 9. Questions for the reviewer

1. Are any customer scenarios missing from section 5?
2. Is "chosen" detectable reliably enough for option B, and what should lift it?
3. Should photos that show two finishes ever be sent, and if so only in comparisons?
4. Is reading finish from a photo the right mechanism, or should finish be a field set by staff on
   each photo in the catalogue?
5. What would you measure first to know whether this worked?
6. Is there a simpler design that covers scenarios 1 to 11?
