"""The video check's own scoring (app/jobs/eval_video), with no model: what
counts as Neema having SEEN a customer's video, and what the library takes
for the same video."""
import io
import re

from app.jobs import eval_video as ev

TRAY = next(c for c in ev.CASES if c["slug"] == "golden-communion-tray")


def test_a_reply_that_names_the_product_passes():
    assert ev.check_reply(TRAY, "That is our Golden Communion Tray, KES 22,000. How many would you like?") == []
    assert ev.check_reply(TRAY, "The gold communion tray in your video is KES 22,000.") == []


def test_the_old_answer_fails_in_each_of_its_forms():
    for said in ("I can't open videos from my side, please send a photo of your tray.",
                 "I cannot view the video. Could you describe the item?",
                 "I'm unable to watch videos here.",
                 "I couldn't open that, share a picture of the gold tray please."):
        fails = ev.check_reply(TRAY, said)
        assert any("cannot open" in f or "asked for a photo" in f for f in fails), said
    assert ev.check_reply(TRAY, "") == ["no reply"]


def test_the_gold_bread_tray_is_not_the_golden_communion_tray():
    """What the first model run actually said for the golden communion tray
    (run 49292065463): another product with "gold" and "tray" in its name."""
    said = ("Good afternoon, and welcome to Bethany House. The closest item we have is our Gold bread "
            "tray at $140, a shallow gold-tone tray with a fitted lid. Is that the piece you had in mind?")
    assert any("did not name" in f for f in ev.check_reply(TRAY, said))
    bread = next(c for c in ev.CASES if c["slug"] == "gold-bread-tray")
    assert ev.check_reply(bread, said) == []


def test_the_wrong_product_or_no_product_fails():
    assert any("did not name" in f for f in ev.check_reply(TRAY, "That is our Silver Communion Tray, KES 18,000."))
    assert any("did not name" in f for f in ev.check_reply(TRAY, "Which item do you mean?"))


def test_a_first_read_needs_the_stills_and_a_repeat_must_not_send_them():
    done = {"status": "done", "known": None, "description": "a gold tray"}
    picture = {"type": "image", "url": "x"}
    good = "The golden communion tray is KES 22,000."
    assert ev.check_first(TRAY, done, picture, good) == []
    assert "no stills rode in the turn" in ev.check_first(TRAY, done, None, good)
    assert ev.check_first(TRAY, {"status": "failed:budget"}, None, good) == ["the video was not read: failed:budget"]
    record = {**done, "known": "file"}
    assert ev.check_again(TRAY, record, None, good, True) == []
    assert any("sent to the model again" in f for f in ev.check_again(TRAY, record, picture, good, True))
    assert any("not answered from its record" in f for f in ev.check_again(TRAY, done, None, good, True))
    # a video that could not be described keeps its stills on a repeat
    assert ev.check_again(TRAY, record, picture, good, False) == []


def test_every_case_is_a_product_with_patterns_and_the_clip_is_a_short_square_reel():
    assert len({c["slug"] for c in ev.CASES}) == len(ev.CASES) >= 5
    for c in ev.CASES:
        assert c["named"] and all(re.compile(p) for p in c["named"])
    a = ev.clip_args("photo.webp", "out.mp4")
    assert a[0] == "ffmpeg" and a[a.index("-t") + 1] == "6" and "s=720x720" in " ".join(a)
    assert "crf" in " ".join(ev.copy_args("out.mp4", "copy.mp4"))


def test_the_looks_summary_counts_copies_recognised_and_products_confused():
    from PIL import Image
    from app.services import video_library as lib

    def sheet(colour, q=88):
        img = Image.new("RGB", (1024, 576), colour)
        for x in range(0, 1024, 64):
            img.paste((x % 255, 40, 200 - x % 200), (x, 100, x + 30, 300))
        out = io.BytesIO()
        img.save(out, "JPEG", quality=q)
        return lib.fingerprint(out.getvalue(), 4)
    prints = {"a": (sheet((200, 170, 40)), sheet((200, 170, 40), 60)),       # gold, and its copy
              "b": (sheet((190, 190, 195)), sheet((190, 190, 195), 60)),     # silver
              "c": (sheet((200, 170, 40)), None)}                            # the same photo as "a"
    out = ev.looks(prints)
    assert out["clips"] == 3 and out["copy_recognised"] == 2 and out["copy_missed"] == ["c"]
    assert out["different_products_matched"] == [["a", "c"]]
