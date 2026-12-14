# Videos customers send: what was built and what was measured

Written 14 December 2026. Draft PR #474. Nothing here is live until it is merged.

## The instruction

Owner, 14 December: Neema answered every customer video with "I can't open videos from my side".
She must understand a video on WhatsApp, Messenger and Instagram without the cost running away, and
what she learns from a video must be saved for good under a unique ID so that the same video is paid
for once, even when it comes back a year later.

## What was built

| Part | Where | What it does |
|---|---|---|
| Stills and sound | `services/video_frames.py` | Four stills over the first minute, tiled into one picture; the sound is cut for a listen only when it is audible. ffmpeg only. |
| The read | `services/video_notes.py` | Runs per message in the background. The turn carries a token that becomes one line saying what the video carries, and the stills become the turn's picture. |
| The library | `services/video_library.py`, table `video_library` | One record per video (`VID-…`): stills, words, a description written once. Found again by the file itself, or by what it looks like. |
| Registered reels | `services/product_records.py` and others (added by another session, switch `PRODUCT_RECORDS`, off) | Staff link one of our own reels to an exact Hub item; any copy, link or `VID-` reference is then answered from that record. |
| The check | `jobs/eval_video.py`, `video` input on the Agent eval workflow | Clips built from our own catalogue photos, answered by the real model, then sent again. |

Switches: `VIDEO_READING`, `VIDEO_DESCRIBE`, `VIDEO_REPEAT_SHOWS_STILLS`, `VIDEO_LOOKALIKE_MATCH`,
`VIDEO_READ_DAILY_CAP`, `PRODUCT_RECORDS`.

## Measured: the model check (run 49292065463, commit `be3a6674`)

Six of our products, each as a 6-second clip built from its catalogue photo, sent with only
"How much is this one?", then the same file sent again with "Is this one available now?".
Models: the production writer and light models. Spend: **$1.08** (limit set at $1.20; the owner's
ceiling is $4). Throwaway contacts on a throwaway database; nothing reached a customer or the Hub.

| Product | First message | Same file again (from the record, no picture) |
|---|---|---|
| Golden Communion Tray | **Wrong item**: offered the Gold bread tray as "the closest", and asked if that was it | Same wrong item |
| Silver Communion Tray | Right: named it with its price, also offered the stacked set, asked which | Right family; asked the team about the stacked set |
| Chalice (gold coated) | Right: saw two vessels, named the chalice and the ciborium, asked which | Right |
| Communion Refiller Kettle | **Not found**: called it a "steel pouring jug" and asked the team | Not found; asked the team |
| Gold bread tray | Right | Right |
| Double Stacked Silver Tray Set | Right family: offered the single tray and the stacked set, asked which | Right: "looks like our Double Stacked Silver Tray Set" |

- In all 12 replies Neema answered from the video. She never said she could not open it and never
  asked for a photo.
- 4 of 6 products were identified, 1 was mistaken for a similar product (offered as "the closest",
  with a question, not as a firm quote) and 1 was not matched to the catalogue at all.
- The job's own scoring passed the golden tray because "Gold bread tray" contains "gold" and "tray".
  The pattern now requires "communion tray"; re-scored, the run is 4 of 6 on both messages. The job
  reported 5 of 6.
- Answering from the saved description alone (no picture) gave the same product as the first read in
  every case, right or wrong.
- She says "your photo" where the customer sent a video.

## Measured: what counts as "the same video" (no model)

78 clips built from the 78 catalogue photos, each against a smaller, harder-compressed copy of itself
and against every other product (3,003 pairs). Run locally and again in the workflow, same result.

- 76 of 78 copies were recognised as their original. The two misses (`canon-gown`,
  `cope-complete-set`) cost one extra read each; they do not produce a wrong answer.
- Gold and silver versions of the same tray were never matched to each other.
- 6 pairs of different products matched. Every one is a set of products that share one catalogue
  photo: the three wafer-bread packs, glass cups and silver communion cups, round and straight collar
  shirts, large and medium tallit. No picture can tell those apart.

## Why the golden tray and the kettle were missed

Looked at on 14 December from the run's record, the two catalogue photos and the catalogue search run
locally on the public catalogue. The run kept the names of the tools Neema used but not what she
searched for, so the search words below are a reproduction, not a reading of the run.

**Refiller kettle: the catalogue search does not know the words for what the picture shows.**
The picture is clear: a steel kettle with a long thin spout. The description step called it a
"gooseneck teapot" and Neema called it a "steel pouring jug". The search finds the product only by
"kettle" or "refiller":

| Searched | Found |
|---|---|
| kettle, communion kettle | Communion Refiller Kettle (Silver), (Gold) |
| refiller | the refiller bottles and both kettles |
| teapot, gooseneck teapot, jug, pouring jug | nothing |
| steel jug with long spout | the gold chalice (on the word "steel") |

She searched twice, checked availability, found nothing that fitted and asked the team. That is the
right behaviour for an item she cannot find; the gap is vocabulary.

**Golden communion tray: the photo shows it closed, and the description never says "tray".**
The catalogue photo shows the tray with its lid on. The cup holes, the one thing that tells a cup
tray from a bread tray, are not visible. The description step wrote "a single gold-finished metal
container with a domed lid". Two things follow:

- The Gold bread tray is described in the catalogue as "shallow gold-tone bread tray with a fitted
  lid", which is what the picture shows. The Golden Communion Tray's own description says "communion
  cup tray holding 40 cups, stackable" and does not mention a lid.
- Searching with the description's words ("gold container with lid") returns eight rows, the Gold
  bread tray among them and the Golden Communion Tray not at all. Any search containing "tray"
  ("gold tray", "lidded gold tray") returns the Golden Communion Tray first.

She did offer it as "the closest item" and asked whether it was the piece meant, so no firm wrong
quote was given; a customer who said yes would have been quoted the bread tray at $140 for a $220
tray.

Seen on the way: the search row for the Golden Communion Tray says it is "also sold inside" the
Double Stacked **Silver** Tray Set.

**What would fix each, in order of effect**

1. Register our own reels against exact Hub items (`PRODUCT_RECORDS`): a known video then needs no
   identification at all.
2. Have the description step name items in the shop's own words (tray, chalice, ciborium, kettle),
   given the catalogue's product types, so that "container" and "teapot" do not reach the search.
3. Teach the search the everyday words for the kettle (teapot, jug, pitcher).
4. A catalogue photo of the Golden Communion Tray with the lid off, showing the cup holes.

## Measured again after both fixes (run 49297584155, commit `96584700`, $0.71)

Fixes in the run: the description step is given the shop's product names; "teapot / jug / pitcher"
search the refiller range. Same six clips, same two questions each.

| Clip (built from the product's own catalogue photo) | First send | Same file again |
|---|---|---|
| Refiller kettle (silver) | named Communion Refiller Kettle, silver and gold prices | same |
| Gold bread tray | named | named |
| Double stacked silver tray set | named, offered the single Silver Communion Tray too | named |
| Golden communion tray | said "This is our Gold bread tray" | same |
| Silver communion tray | named the Double Stacked Silver Tray Set and the Silver Bread Tray | named the stacked set |
| Chalice (gold coated) | named the Ciborium first and the chalice second | named only the Ciborium |

Score by the check's rule: 4 of 6 first, 3 of 6 again (run 1: 4 of 6 by the corrected rule). All 12
replies answered from the video; none said it could not open it or asked for a photo.

What changed and what did not:

- The kettle is fixed. The description now says "kettle" and names the shop's product; Neema's
  search "jug" returned the refiller range.
- The golden communion tray is not fixed. Neema's second search returned both "Golden Communion
  Tray" and "Gold bread tray" and she stated the bread tray as fact. The photo shows the lid on, so
  the cup holes are hidden: the picture cannot settle it. The fault is the certainty, not the guess.
- The silver communion tray and the chalice passed in run 1 and failed here. I looked at the five
  catalogue photos side by side: the Silver Communion Tray photo and the Double Stacked Silver Tray
  Set photo are near-identical (lid leaning on stacked trays), and the chalice photo shows two
  lidded vessels, which is what a ciborium looks like. On these photos two answers are defensible,
  and the model lands on either from run to run.

So the picture alone gives the right kind of item every time and the exact product about two times
in three on this set, and that share moves between runs. Twelve replies per run is too few to call
the difference between runs a change.

## Measured a third time, with "name both and ask" (run 49320639011, commit `28852b24`, $0.88)

The rule added to the agent's instructions: when the stills could be two or more of our products,
never state one as fact; name each with its hub price, say what tells them apart, ask which.

| Clip | First send (stills attached) | Same file again (saved description only) |
|---|---|---|
| Golden communion tray | named the bread tray ($140) and the communion tray ($220), asked which | "That is our Ciborium" |
| Silver communion tray | named the communion tray and the stacked set, asked which | stated the stacked set |
| Chalice (gold coated) | "This is our Ciborium" | Ciborium; asked which lid |
| Refiller kettle | named, both finishes | named |
| Gold bread tray | named as "the closest match" | listed three candidates, asked which |
| Double stacked silver set | named it and the single tray, asked which | named it and the bread tray, asked which |

Score by the check's rule: 5 of 6 first (run 2: 4), 3 of 6 again (run 2: 3). All 12 replies answered
from the video.

- With the stills in front of her, the rule held in 4 of the 5 look-alike cases, and the golden tray
  failure from run 2 did not recur. It did not hold for the chalice: the description step wrote
  "These read as CIBORIA" and she repeated it as fact.
- On the repeat there is no picture, only the saved description. Where the description commits to
  one kind ("ciborium" for the golden tray, written by the light model), the reply commits with it.
  That is now the weak step: the description asserting a kind the stills do not settle.
- Three runs of 12 replies; differences of one case between runs are within what chance gives.

## Tested without a model

- `tests/test_video_understanding.py`: the read, the line, tokens, ownership, the ceiling, real cuts
  on generated clips.
- `tests/test_video_library_db.py`, `tests/test_product_records_db.py`: the tables on real Postgres.
- `tests/test_video_webhook_db.py`: one video from the WhatsApp webhook event through the real
  ingest, reader and hand-off to the agent's turn; the same file again; an unreadable file; the
  switch off; a Messenger video. Meta's download, the cut and the model are stand-ins.
- `tests/test_eval_video.py`: the check's scoring, including the false pass above.

## Not verified

- No actual reel or customer video has been read: the clips are built from catalogue photos, which
  are cleaner than phone footage.
- Sound: the clips were silent. The listen uses the voice-note engine and was not exercised by the
  model check.
- No video has gone through WhatsApp or Messenger on the live system.
- Three runs of 6 cases, two questions each: a first reading, not a rate.

## What the results suggest

1. The owner's complaint is fixed in the check: no "cannot open", no request for a photo.
2. Identification from stills alone is not reliable enough to quote from: 4 of 6. Registering our own
   reels against exact Hub items (`PRODUCT_RECORDS`) is what makes a known video exact.
3. The catalogue has products sharing one photo; they will be confused by any picture-based method.
4. The refiller kettle was not found from its picture in run 1 and is found in run 2.
6. Open after run 3: the saved description should list the candidates and not commit to one kind,
   since a repeat is answered from it alone. Not built.
5. After run 2 (built in #475, measured in run 3): when the picture fits two products, Neema should name both and ask, not state
   one. She did that for the stacked set and the chalice's first reply, and did not for the golden
   tray. Not built; it needs the owner's word and a measured check.
