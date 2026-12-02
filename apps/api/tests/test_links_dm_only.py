"""Links live in DMs; the public square stays link-free (owner, 2026-08-08,
made ABSOLUTE 2026-08-10).

Meta suppresses the reach of posts AND comments that carry external links —
link posts lose roughly half their reach, and the Sept-2025 ranking change
extended that scoring to links dropped in comments. Neema was posting the
storefront link in every public comment reply, quietly taxing the reach of
exactly the posts that were selling.

The 2026-08-08 fix moved the link into the DM but kept three "the buyer would
otherwise be stranded" escape hatches, and production promptly proved they were
not edge cases: over-cap comment replies went out reading "Karibu SelfieAnne 🙏
You can see it and order here 👉 https://bethanyhouse.co.ke/product/refiller
?ref=E14E0D". So the hatches are closed:

  * When the private reply (DM) opens, the storefront link rides THERE —
    answer, "Order here 👉 <product page>", warm continue line.
  * The public comment carries the answer + an invitation to the inbox. No URL,
    in ANY branch — `_comment_public_reply` is not even given one to paste.
  * `meta_send.reply_to_comment` strips URLs at the send boundary, so a model
    slip or a future template cannot publish one either.
"""
import inspect

import app.main  # noqa: F401 — registers all SQLAlchemy models
import app.agent.runtime as rt


_LINK = "https://bethanyhouse.co.ke/product/aluminium-tray?ref=AB12CD"


# ── the DM carries the link ──────────────────────────────────────────────────

def test_dm_carries_the_product_link():
    dm = rt._dm_text("The Aluminium Tray is $70, cups included.", _LINK, "seedX")
    assert f"Order here 👉 {_LINK}" in dm
    assert dm.startswith("The Aluminium Tray is $70, cups included.")
    # …and ENDS on the link: the answer already closed on the order, and a
    # line after it ("tell me a little more…") was a second, aimless ask
    # (owner, 2026-09-16).
    assert dm.endswith(f"Order here 👉 {_LINK}")


def test_the_first_private_message_asks_where_they_are_and_for_a_whatsapp_number():
    """Owner, 2026-12-02: it is how the conversation continues and how we
    follow up. Asked in private, before the link, once."""
    dm = rt._dm_text("The Tallit is $60 in medium.", _LINK, "seedX", ask_contact=True)
    assert dm == ("The Tallit is $60 in medium.\n\n"
                  "So we can follow up with you: where are you writing from, and which "
                  "WhatsApp number can we reach you on?\n\n"
                  f"Order here 👉 {_LINK}")
    assert dm.endswith(f"Order here 👉 {_LINK}")              # still ends on the link
    # no link: the ask closes the message
    assert rt._dm_text("Karibu!", "", "s", ask_contact=True).endswith("can we reach you on?")
    # Swahili
    assert "nambari gani ya WhatsApp" in rt._dm_text("Tallit ni KES 6,000.", "", "s", swahili=True,
                                                     ask_contact=True)
    # an answer that already asks for the number is not followed by a second ask
    once = rt._dm_text("It is $60. Which WhatsApp number can we use?", "", "s", ask_contact=True)
    assert once == "It is $60. Which WhatsApp number can we use?\n\nWhere are you writing from?"
    # and without the flag nothing is added (a later reply, a campaign post)
    assert rt._dm_text("It is $60.", _LINK, "s") == f"It is $60.\n\nOrder here 👉 {_LINK}"


def test_the_public_reply_points_to_the_private_message_for_place_and_number():
    import inspect
    src = inspect.getsource(rt)
    assert "application adds the private" in src
    assert "never in public, and never to choose a currency" in src
    assert "never ask for a phone number, address or payment" in src      # the privacy rule stands
    assert "ask_contact=contact_claim" in src and 'if dm_sent and not campaign:' in src


def test_dm_without_a_product_stays_clean():
    dm = rt._dm_text("Karibu! What size do you need?", "", "seedX")
    assert "Order here" not in dm and "http" not in dm
    assert dm == "Karibu! What size do you need?"


# ── the public square stays link-free when the DM landed ─────────────────────

def test_public_reply_is_link_free_when_the_dm_landed():
    out = rt._comment_public_reply(
        "The Aluminium Tray is $70.", dm_sent=True, name_tag=" Grace", seed="g",
        product_known=True, product_name="Aluminium Tray")
    assert "http" not in out            # no storefront link, no wa.me fallback
    assert out == "The Aluminium Tray is $70."      # the answer IS the reply


def test_the_retired_nudge_and_invite_pools_are_gone():
    # Retired 2026-08-10 (the thread IS the shop), removed 2026-09-22: a residue
    # that says "send us a message" is a residue waiting to be used.
    assert not hasattr(rt, "_DM_NUDGE_POOL") and not hasattr(rt, "_COMMENT_INVITE_POOL")


def test_public_reply_is_link_free_when_the_dm_did_NOT_open():
    """The old escape hatch, closed. A DM failure is not a licence to publish a
    link — we answered them, so we invite them to write to us."""
    out = rt._comment_public_reply("The Aluminium Tray is $70.", dm_sent=False,
                                   name_tag="", seed="g",
                                   product_known=True, product_name="Aluminium Tray")
    assert "http" not in out and "bethanyhouse" not in out
    assert out == "The Aluminium Tray is $70."      # DM failure appends nothing

    # Over the per-post cap (no answer at all) → still no link, ever.
    over = rt._comment_public_reply("", dm_sent=False, name_tag=" Grace", seed="g",
                                    product_known=True, product_name="Aluminium Tray")
    assert "http" not in over and "bethanyhouse" not in over
    assert "Aluminium Tray" in over


def test_the_public_composer_cannot_be_handed_a_url_at_all():
    """Structural guarantee: no parameter of `_comment_public_reply` carries a
    URL, so no branch of it can paste one — a link has to be *invented* to leak,
    not merely forwarded."""
    params = set(inspect.signature(rt._comment_public_reply).parameters)
    assert not (params & {"link", "product_link", "url", "order_link"})


def test_no_public_comment_template_contains_a_link():
    """Every canned line that can reach the public square, swept in one place —
    the leak was a template, so templates are what this pins."""
    pools = (rt._OVER_CAP_POOL + rt._NEUTRAL_ACK_POOL + rt._THANKS_POOL + rt._GOODWILL_POOL
             + rt._OVER_CAP_SELL_POOL + rt._FIRST_SELL_POOL + rt._OVER_CAP_SELL_EACH_POOL
             + rt._REQUEST_ACK_POOL + rt._QUESTION_ACK_POOL
             + [rt._EMPATHY_SERIOUS, rt._EMPATHY_GRAVE, rt._EMPATHY_MIXED, rt._PRIVATE_COMPLAINT])
    for line in pools:
        low = line.lower()
        assert "http" not in low
        assert "{link}" not in low
        assert ".co.ke" not in low and ".com" not in low
        assert "wa.me" not in low
        assert "order here" not in low


def test_the_send_boundary_guard_backs_all_of_this_up():
    """Belt and braces: even if a template regressed, the wire strips it."""
    from app.services import meta_send
    out, removed = meta_send.sanitize_public_comment(
        f"The tray is $70. Order here 👉 {_LINK}")
    assert removed == [_LINK] and "http" not in out


# ── the flow: product resolved BEFORE the DM, so the link can ride it ────────

def test_comment_flow_builds_the_dm_after_the_product():
    src = inspect.getsource(rt._run_comment_engage)
    assert "_dm_text(private_answer, product_link, ext, swahili=swahili," in src
    # The product/link resolution must happen ABOVE the DM send — otherwise
    # there is no link to put in the message.
    dm_call = src.index("await send_for_comment(")   # the call, not the import
    assert src.index("_resolve_post_product") < dm_call
    assert src.index("_storefront_product_link") < dm_call


def test_multi_item_price_links_require_an_affirmative_selection():
    tray = {"name": "Golden Communion Tray", "slug": "golden-communion-tray"}
    chalice = {"name": "Golden Chalice Cup with Paten Set", "slug": "golden-chalice-cup-with-paten-set"}
    answer = "Golden Communion Tray: $220. Golden Chalice Cup with Paten Set: $650."
    for words in ("How much?", "What about the Golden Communion Tray?", "I do not want the Golden Communion Tray.",
                  "I want the Golden Communion Tray price before deciding",
                  "I need the Golden Communion Tray dimensions only"):
        assert rt._comment_order_product(words, answer, [tray, chalice], chalice) == ({}, True)
    assert rt._comment_order_product("Mình chọn Golden Communion Tray", answer, [tray, chalice], chalice) == (tray, True)
    assert rt._comment_order_product("How much?", answer + " Bạn muốn đặt món nào ạ?", [chalice], chalice) == ({}, True)
