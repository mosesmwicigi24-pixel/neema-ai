package ke.co.bethanyhouse.neema.conversations

import ke.co.bethanyhouse.neema.feature.conversations.MessageKinds.kindView
import ke.co.bethanyhouse.neema.feature.conversations.MessageKinds.legacyMeta
import ke.co.bethanyhouse.neema.feature.conversations.MessageKinds.mapsHref
import ke.co.bethanyhouse.neema.feature.conversations.MessageKinds.unsupportedTitle
import ke.co.bethanyhouse.neema.feature.conversations.MessageKinds.viewForRow
import ke.co.bethanyhouse.neema.feature.conversations.MessageMeta
import ke.co.bethanyhouse.neema.feature.conversations.ThreadMsg
import ke.co.bethanyhouse.neema.core.net.NeemaJson
import org.junit.Assert.*
import org.junit.Test

/** apps/web/tests/messageKinds.test.mjs: every non-plain message kind reads as words. */
class MessageKindsTest {
    private fun meta(json: String): MessageMeta = MessageMeta.of(NeemaJson.parseToJsonElement(json))!!
    private fun view(json: String) = kindView(meta(json))

    @Test fun location_mapLinkOnlyFromTheCoordinates() {
        val v = view("""{"kind":"location","lat":-1.2864,"lng":36.8172,"name":"Bethany House","address":"Moi Ave","url":"javascript:alert(1)"}""")!!
        assertEquals("Shared a location", v.title)
        assertEquals(listOf("Bethany House · Moi Ave"), v.lines)
        assertEquals("https://www.google.com/maps/search/?api=1&query=-1.2864,36.8172", v.link!!.href)
        assertNull(mapsHref(91.0, 0.0))
        // Strings never reach an href: a quoted "1" is not a coordinate.
        assertNull(view("""{"kind":"location","lat":"1","lng":2}""")!!.link)
    }

    @Test fun contacts_nameNumberAndHowMany() {
        val v = view("""{"kind":"contacts","contacts":[{"name":"Fr. Peter","phones":["+254 722 000 111"]},{"name":"Sr. Mary","phones":[]}]}""")!!
        assertEquals("Shared 2 contacts", v.title)
        assertEquals(listOf("Fr. Peter · +254 722 000 111", "Sr. Mary"), v.lines)
    }

    @Test fun reaction_namesWhatWasReactedTo() {
        assertEquals("Reacted ❤️ to “The brass chalice is KES 12,000”",
            view("""{"kind":"reaction","emoji":"❤️","to_text":"The brass chalice is KES 12,000"}""")!!.title)
        assertEquals("Reacted 👍 to your message", view("""{"kind":"reaction","emoji":"👍"}""")!!.title)
        assertEquals("Removed their reaction", view("""{"kind":"reaction","emoji":""}""")!!.title)
    }

    @Test fun callPermission_centredCallFamilyLine() {
        val yes = view("""{"kind":"call_permission","response":"accept","permanent":true}""")!!
        assertEquals("Allowed WhatsApp calls — permanently", yes.title)
        assertTrue(yes.centred)
        assertEquals("Declined WhatsApp calls", view("""{"kind":"call_permission","response":"reject"}""")!!.title)
        assertTrue(view("""{"kind":"call_permission","response":"accept","expires_at":1760000000}""")!!.lines[0].startsWith("Until "))
    }

    @Test fun orderFormSystemWelcomeDeletedEdited() {
        assertEquals("Sent a cart — 3 items · KES 12,000",
            view("""{"kind":"order","count":3,"total":"KES 12,000","items":[{"sku":"ALB-01","qty":2},{"sku":"STO-RED","qty":1}]}""")!!.title)
        assertEquals(listOf("size: XL"), view("""{"kind":"form","name":"flow","fields":{"size":"XL"}}""")!!.lines)
        assertEquals("New number: +254711000222", view("""{"kind":"system","subtype":"user_changed_number","new_wa_id":"254711000222"}""")!!.lines[0])
        assertTrue(view("""{"kind":"welcome"}""")!!.centred)
        assertEquals("Deleted a message", view("""{"kind":"deleted"}""")!!.title)
        assertEquals("Edited an earlier message", view("""{"kind":"edited"}""")!!.title)
    }

    @Test fun unsupported_namesTheFeatureKeepsMetasReasonAsSmallPrint() {
        val v = view("""{"kind":"unsupported","type":"unsupported","subtype":"view_once","label":"view-once photo or video",
            "advice":"WhatsApp never delivers view-once media to businesses.","errors":[{"code":131051,"title":"Message type unknown"}]}""")!!
        assertEquals("Sent something WhatsApp doesn't let us show here — a view-once photo or video.", v.title)
        assertEquals("type “unsupported” · 131051 Message type unknown", v.details)
        assertFalse(v.title.contains("⚠️"))
        assertEquals("Sent something Instagram doesn't let us show here.", unsupportedTitle(meta("""{"kind":"unsupported","app":"Instagram"}""")))
    }

    @Test fun legacyRows_becomeTheCalmCard() {
        val native = legacyMeta("⚠️ Sent a message we can't display here (unsupported type) — ask them to resend as text.", false)
        assertEquals(MessageMeta(kind = "unsupported", type = "unsupported", legacy = true), native)
        assertEquals("Sent something WhatsApp doesn't let us show here.", kindView(native)!!.title)
        val poll = legacyMeta("⚠️ Sent a message we can't display here (poll type) — ask them to resend as text.", false)
        assertEquals("Sent something WhatsApp doesn't let us show here — a poll.", kindView(poll)!!.title)
        assertEquals(MessageMeta(kind = "unsupported", legacy = true), legacyMeta("⚠️ Sent a message we can't display here — ask them to resend as text.", false))
        assertEquals(MessageMeta(kind = "unsupported", legacy = true), legacyMeta("[unsupported message]", false))
        val empty = viewForRow("", null, null, null)!!
        assertEquals("Sent something WhatsApp doesn't let us show here.", empty.title)
        assertEquals("This came in before we recorded message types.", empty.lines[0])
    }

    @Test fun ordinaryRowsStayOrdinary() {
        assertNull(viewForRow("how much is the alb?", null, null, null))
        assertNull(viewForRow("", "audio", null, null))
        assertNull(view("""{"kind":"plain","errors":[{"code":131052}]}"""))
        assertNull(kindView(null))
        // A row with no meta at all on the wire reads as no record.
        assertNull(MessageMeta.of(null))
    }

    @Test fun callNotice_centredWithMetasTypeAsSmallPrint() {
        val v = view("""{"kind":"call_notice","type":"unsupported","subtype":"missed_call","errors":[{"code":131051,"title":"Message type unknown"}]}""")!!
        assertEquals("WhatsApp sent a notice about a call", v.title)
        assertTrue(v.centred)
        assertEquals("type “unsupported” · 131051 Message type unknown", v.details)
    }

    @Test fun anEmptyRowOnOurSideIsNeverCalledSomethingWhatsAppWontShow() {
        assertEquals("(empty message)", viewForRow("", null, null, "outbound")!!.title)
        assertNull(viewForRow("Karibu!", null, null, "outbound"))
        assertEquals("Sent something WhatsApp doesn't let us show here.", viewForRow("", null, null, "inbound")!!.title)
    }

    @Test fun explicitWhatsAppAlbumMarkersAreInformational() {
        for (subtype in listOf("album", "image_album", "media_album")) {
            val v = viewForRow(null, null, meta("""{"kind":"unsupported","type":"unsupported","subtype":"$subtype","label":"album",
                "errors":[{"code":131051,"title":"Message type unknown"}]}"""), "inbound")!!
            assertTrue(v.centred)
            assertTrue(v.title.contains("Photo album"))
            assertNull(v.details)
        }
        assertFalse(view("""{"kind":"unsupported","errors":[{"code":131051}]}""")!!.centred)
        assertNull(viewForRow(null, "image", null, "inbound"))
    }

    @Test fun aDistinctMediaFailureStaysVisible_andAnUnknownMessageNeverBecomesADownload() {
        val warning = view("""{"kind":"unsupported","type":"unsupported","subtype":"album","errors":[{"code":131052}]}""")!!
        assertFalse(warning.centred)
        assertTrue(warning.details!!.contains("131052"))
        val unknown = view("""{"kind":"unsupported","type":"unsupported","label":"message","errors":[{"code":131051}],
            "payload":{"url":"https://untrusted.invalid/file"}}""")!!
        assertEquals("WhatsApp message unavailable", unknown.title)
        assertTrue(unknown.details!!.contains("131051"))
        assertNull(unknown.link)
    }

    @Test fun theThreadRowCarriesItsRecord() {
        val m = NeemaJson.decodeFromString(ThreadMsg.serializer(),
            """{"id":"m1","direction":"inbound","text":"","meta":{"kind":"unsupported","type":"unsupported","subtype":"album"}}""")
        assertEquals("album", m.meta!!.subtype)
        val plain = NeemaJson.decodeFromString(ThreadMsg.serializer(), """{"id":"m2","text":"hi","meta":null}""")
        assertNull(plain.meta)
    }

    @Test fun anAlbumNoticeIsACentredRow_andAStickerNeverJoinsAnAlbum() {
        val rows = listOf(
            """{"id":"n","direction":"inbound","text":"","created_at":"2026-12-01T10:00:00Z","meta":{"kind":"unsupported","type":"unsupported","subtype":"album"}}""",
            """{"id":"p1","direction":"inbound","media_type":"image","media_url":"https://x/1.jpg","created_at":"2026-12-01T10:00:01Z"}""",
            """{"id":"s","direction":"inbound","media_type":"image","media_url":"https://x/s.webp","created_at":"2026-12-01T10:00:02Z","meta":{"kind":"sticker"}}""",
        ).map { NeemaJson.decodeFromString(ThreadMsg.serializer(), it) }
        val built = ke.co.bethanyhouse.neema.feature.conversations.buildThreadRows(ke.co.bethanyhouse.neema.feature.conversations.sortThread(rows), 0)
        val first = built[0] as ke.co.bethanyhouse.neema.feature.conversations.TKind
        assertTrue(first.view.title.contains("Photo album"))
        assertTrue(built.drop(1).all { it is ke.co.bethanyhouse.neema.feature.conversations.TBubble && it.album == null })
    }
}
