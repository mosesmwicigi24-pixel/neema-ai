"""The video library on real Postgres (owner, 2026-12-14): "every video …
should be saved in a database … a unique ID … even if it's 1 year down the
line". Generated pictures only; no model, no ffmpeg.
"""
import asyncio
import io
import os
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.models.video_record import VideoRecord
from app.services import video_library as lib, video_notes as vn
from tests import test_calls_db as _calls, test_security_db as _security

# The shared throwaway-database fixtures, and their "needs Postgres" skip.
pytestmark = _calls.pytestmark
fresh_db = _security.fresh_db
env = _calls.env


def _sheet(seed: int, *, tint=(0, 0, 0)) -> bytes:
    """A 2 x 2 stills sheet: four different patterned cells, as JPEG."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1024, 576), (30 + seed * 20 % 200, 60, 90))
    d = ImageDraw.Draw(img)
    for i, (x, y) in enumerate(((0, 0), (512, 0), (0, 288), (512, 288))):
        for k in range(6):
            d.rectangle([x + 30 + k * 70, y + 20 + (k * (seed + i + 1) * 17) % 180,
                         x + 80 + k * 70, y + 90 + (k * (seed + i + 1) * 17) % 180],
                        fill=((40 * k + seed * 30 + tint[0]) % 256, (200 - 25 * k + tint[1]) % 256,
                              (70 * i + tint[2]) % 256))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=88)
    return out.getvalue()


def _read(**kw):
    return {"status": "done", "frames": 4, "seconds": 12.0, "has_audio": True,
            "speech": "we need forty of these", "lang": "en",
            "description": "two round communion trays, one silver and one gold", **kw}


SHA_A, SHA_B, SHA_C = "a1" * 32, "b2" * 32, "c3" * 32


def test_a_video_is_saved_once_and_found_by_its_file_for_good(env, tmp_path):
    jpeg = _sheet(1)
    fp = lib.fingerprint(jpeg, 4)

    async def go():
        async with env.maker() as db:
            assert await lib.find_file(db, SHA_A) is None
            row = await lib.save(db, sha256=SHA_A, read=_read(sheet_name="video_stills_a.jpg"),
                                 sheet_jpeg=jpeg, fp=fp, channel="whatsapp", described_by="light-model")
            await db.commit()
            assert row.code == lib.code_for(SHA_A) and row.code.startswith("VID-")
        # "a year later": the row is aged; it is still the answer, and the
        # stills come back out of the row when the media folder has lost them
        async with env.maker() as db:
            row = (await db.execute(select(VideoRecord).where(VideoRecord.sha256 == SHA_A))).scalar_one()
            row.created_at -= timedelta(days=400)
            row.last_seen_at -= timedelta(days=400)
            await db.commit()
        async with env.maker() as db:
            found = await lib.find_file(db, SHA_A)
            await db.commit()
            assert found is not None and found.times_seen == 2
            read = lib.as_read(found, known="file")
            assert read["code"] == lib.code_for(SHA_A) and read["known"] == "file"
            assert read["description"].startswith("two round communion trays")
            assert read["speech"] == "we need forty of these" and read["seconds"] == 12.0
            assert not os.path.exists(tmp_path / "video_stills_a.jpg")
            assert lib.restore_sheet(found, str(tmp_path)) == "video_stills_a.jpg"
            assert (tmp_path / "video_stills_a.jpg").read_bytes() == jpeg
            assert (found.last_seen_at - found.created_at) > timedelta(days=399)
    asyncio.run(go())


def test_a_re_encoded_copy_points_at_the_original_and_is_then_known_by_its_own_file(env):
    jpeg = _sheet(1)
    fp = lib.fingerprint(jpeg, 4)
    # the same pictures after another round of compression
    from PIL import Image
    again = io.BytesIO()
    Image.open(io.BytesIO(jpeg)).resize((768, 432)).resize((1024, 576)).save(again, "JPEG", quality=55)
    fp_copy = lib.fingerprint(again.getvalue(), 4)
    assert fp_copy != fp and lib.same_look(fp, fp_copy)

    async def go():
        async with env.maker() as db:
            origin = await lib.find_look(db, fp_copy, 4, 12.2)
            assert origin is not None and origin.sha256 == SHA_A
            seen = origin.times_seen
            alias = await lib.save(db, sha256=SHA_B, read=_read(seconds=12.2, speech="", description=""),
                                   sheet_jpeg=None, fp=fp_copy, channel="messenger", same_as=origin)
            await db.commit()
            assert alias.same_as == origin.id and alias.description is None and alias.sheet_jpeg is None
            assert origin.times_seen == seen + 1
        async with env.maker() as db:
            found = await lib.find_file(db, SHA_B)          # the copy's own hash
            await db.commit()
            assert found.sha256 == SHA_A and found.description.startswith("two round")
            # a copy is never itself a candidate for the next look-alike
            assert (await lib.find_look(db, fp_copy, 4, 12.0)).sha256 == SHA_A
    asyncio.run(go())


def test_another_video_another_length_or_another_colour_is_not_that_video(env):
    fp = lib.fingerprint(_sheet(1), 4)

    async def go():
        async with env.maker() as db:
            assert await lib.find_look(db, lib.fingerprint(_sheet(2), 4), 4, 12.0) is None     # other pictures
            assert await lib.find_look(db, fp, 4, 14.0) is None                                 # other length
            assert await lib.find_look(db, fp, 1, 12.0) is None                                 # other still count
            assert await lib.find_look(db, lib.fingerprint(_sheet(1, tint=(90, 60, 0)), 4), 4, 12.0) is None  # recoloured
            assert await lib.find_look(db, None, 4, 12.0) is None
    asyncio.run(go())


def test_the_same_file_cannot_be_saved_twice(env):
    async def go():
        async with env.maker() as db:
            await lib.save(db, sha256=SHA_A, read=_read(), sheet_jpeg=None, fp=None)
            with pytest.raises(Exception):
                await db.commit()
    asyncio.run(go())


def test_the_readers_three_doors_use_the_table(env, tmp_path, monkeypatch):
    """video_notes' own library calls, against the real table: a first read is
    kept, the same file comes back from its record, a look-alike is linked."""
    import app.routers.media as media
    monkeypatch.setattr(media, "MEDIA_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "media_public_url", "")
    jpeg = _sheet(7)
    fp = lib.fingerprint(jpeg, 4)

    async def go():
        assert await vn._known_file(SHA_C) is None
        code = await vn._keep(SHA_C, _read(sheet_name="video_stills_c.jpg", seconds=9.0), jpeg, fp,
                              "instagram", "light-model")
        assert code == lib.code_for(SHA_C)
        known = await vn._known_file(SHA_C)
        assert known["known"] == "file" and known["code"] == code and known["times_seen"] == 2
        assert known["sheet_name"] == "video_stills_c.jpg" and (tmp_path / "video_stills_c.jpg").exists()
        alike = await vn._known_look("d4" * 32, fp, _read(seconds=9.3, speech="", description=""), "whatsapp")
        assert alike["known"] == "look" and alike["code"] == code
        # the look lends its description, never its soundtrack …
        assert alike["speech"] == "" and alike["description"] == _read()["description"]
        # … and the copy, saved with its OWN words, answers as the record
        await vn._keep("d4" * 32, _read(seconds=9.3, speech="sasa hii ni ngapi", description=""), None, fp,
                       "whatsapp", None, same_as=alike["candidate_of"])
        copy = await vn._known_file("d4" * 32)
        assert copy["code"] == code and copy["speech"] == "sasa hii ni ngapi"
        assert copy["description"] == _read()["description"]
        assert await vn._known_look("e5" * 32, lib.fingerprint(_sheet(8), 4), _read(seconds=9.0), "whatsapp") is None
        async with env.maker() as db:
            rows = (await db.execute(select(VideoRecord).where(VideoRecord.sha256.in_((SHA_C, "d4" * 32)))
                                     )).scalars().all()
            assert sorted(r.first_channel for r in rows) == ["instagram", "whatsapp"]
            assert [r.same_as is None for r in sorted(rows, key=lambda r: r.first_channel)] == [True, False]
    asyncio.run(go())
