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
- One run, one question per product: 6 cases is a first reading, not a rate.

## What the results suggest

1. The owner's complaint is fixed in the check: no "cannot open", no request for a photo.
2. Identification from stills alone is not reliable enough to quote from: 4 of 6. Registering our own
   reels against exact Hub items (`PRODUCT_RECORDS`) is what makes a known video exact.
3. The catalogue has products sharing one photo; they will be confused by any picture-based method.
4. The refiller kettle is not being found from its picture; its catalogue wording may not match what
   the picture shows.
