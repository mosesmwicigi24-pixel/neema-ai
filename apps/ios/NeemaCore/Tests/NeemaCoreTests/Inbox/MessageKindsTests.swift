import XCTest
@testable import NeemaCore

/// apps/web/tests/messageKinds.test.mjs: every non-plain message kind reads as words.
final class MessageKindsTests: XCTestCase {
    private func meta(_ json: String) -> MessageMeta { MessageMeta(raw: JSONValue.parse(json))! }
    private func view(_ json: String) -> KindView? { MessageKinds.kindView(meta(json)) }

    func testLocationMapLinkOnlyFromTheCoordinates() {
        let v = view(#"{"kind":"location","lat":-1.2864,"lng":36.8172,"name":"Bethany House","address":"Moi Ave","url":"javascript:alert(1)"}"#)!
        XCTAssertEqual(v.title, "Shared a location")
        XCTAssertEqual(v.lines, ["Bethany House · Moi Ave"])
        XCTAssertEqual(v.link?.href, "https://www.google.com/maps/search/?api=1&query=-1.2864,36.8172")
        XCTAssertNil(MessageKinds.mapsHref(91, 0))
        // Strings never reach an href: a quoted "1" is not a coordinate.
        XCTAssertNil(view(#"{"kind":"location","lat":"1","lng":2}"#)?.link)
    }

    func testContactsNameNumberAndHowMany() {
        let v = view(#"{"kind":"contacts","contacts":[{"name":"Fr. Peter","phones":["+254 722 000 111"]},{"name":"Sr. Mary","phones":[]}]}"#)!
        XCTAssertEqual(v.title, "Shared 2 contacts")
        XCTAssertEqual(v.lines, ["Fr. Peter · +254 722 000 111", "Sr. Mary"])
    }

    func testReactionNamesWhatWasReactedTo() {
        XCTAssertEqual(view(#"{"kind":"reaction","emoji":"❤️","to_text":"The brass chalice is KES 12,000"}"#)?.title,
                       "Reacted ❤️ to “The brass chalice is KES 12,000”")
        XCTAssertEqual(view(#"{"kind":"reaction","emoji":"👍"}"#)?.title, "Reacted 👍 to your message")
        XCTAssertEqual(view(#"{"kind":"reaction","emoji":""}"#)?.title, "Removed their reaction")
    }

    func testCallPermissionCentredCallFamilyLine() {
        let yes = view(#"{"kind":"call_permission","response":"accept","permanent":true}"#)!
        XCTAssertEqual(yes.title, "Allowed WhatsApp calls — permanently")
        XCTAssertTrue(yes.centred)
        XCTAssertEqual(view(#"{"kind":"call_permission","response":"reject"}"#)?.title, "Declined WhatsApp calls")
        XCTAssertTrue(view(#"{"kind":"call_permission","response":"accept","expires_at":1760000000}"#)!.lines[0].hasPrefix("Until "))
    }

    func testOrderFormSystemWelcomeDeletedEdited() {
        XCTAssertEqual(view(#"{"kind":"order","count":3,"total":"KES 12,000","items":[{"sku":"ALB-01","qty":2},{"sku":"STO-RED","qty":1}]}"#)?.title,
                       "Sent a cart — 3 items · KES 12,000")
        XCTAssertEqual(view(#"{"kind":"form","name":"flow","fields":{"size":"XL"}}"#)?.lines, ["size: XL"])
        XCTAssertEqual(view(#"{"kind":"system","subtype":"user_changed_number","new_wa_id":"254711000222"}"#)?.lines.first, "New number: +254711000222")
        XCTAssertEqual(view(#"{"kind":"welcome"}"#)?.centred, true)
        XCTAssertEqual(view(#"{"kind":"deleted"}"#)?.title, "Deleted a message")
        XCTAssertEqual(view(#"{"kind":"edited"}"#)?.title, "Edited an earlier message")
    }

    func testUnsupportedNamesTheFeatureKeepsMetasReasonAsSmallPrint() {
        let v = view(#"{"kind":"unsupported","type":"unsupported","subtype":"view_once","label":"view-once photo or video","advice":"WhatsApp never delivers view-once media to businesses.","errors":[{"code":131051,"title":"Message type unknown"}]}"#)!
        XCTAssertEqual(v.title, "Sent something WhatsApp doesn't let us show here — a view-once photo or video.")
        XCTAssertEqual(v.details, "type “unsupported” · 131051 Message type unknown")
        XCTAssertFalse(v.title.contains("⚠️"))
        XCTAssertEqual(MessageKinds.unsupportedTitle(meta(#"{"kind":"unsupported","app":"Instagram"}"#)),
                       "Sent something Instagram doesn't let us show here.")
    }

    func testLegacyRowsBecomeTheCalmCard() {
        let native = MessageKinds.legacyMeta("⚠️ Sent a message we can't display here (unsupported type) — ask them to resend as text.", hasMedia: false)
        XCTAssertEqual(native, MessageMeta(kind: "unsupported", type: "unsupported", legacy: true))
        XCTAssertEqual(MessageKinds.kindView(native)?.title, "Sent something WhatsApp doesn't let us show here.")
        let poll = MessageKinds.legacyMeta("⚠️ Sent a message we can't display here (poll type) — ask them to resend as text.", hasMedia: false)
        XCTAssertEqual(MessageKinds.kindView(poll)?.title, "Sent something WhatsApp doesn't let us show here — a poll.")
        XCTAssertEqual(MessageKinds.legacyMeta("⚠️ Sent a message we can't display here — ask them to resend as text.", hasMedia: false),
                       MessageMeta(kind: "unsupported", legacy: true))
        XCTAssertEqual(MessageKinds.legacyMeta("[unsupported message]", hasMedia: false), MessageMeta(kind: "unsupported", legacy: true))
        let empty = MessageKinds.viewForRow(text: "", mediaType: nil, meta: nil, direction: nil)!
        XCTAssertEqual(empty.title, "Sent something WhatsApp doesn't let us show here.")
        XCTAssertEqual(empty.lines.first, "This came in before we recorded message types.")
    }

    func testOrdinaryRowsStayOrdinary() {
        XCTAssertNil(MessageKinds.viewForRow(text: "how much is the alb?", mediaType: nil, meta: nil, direction: nil))
        XCTAssertNil(MessageKinds.viewForRow(text: "", mediaType: "audio", meta: nil, direction: nil))
        XCTAssertNil(view(#"{"kind":"plain","errors":[{"code":131052}]}"#))
        XCTAssertNil(MessageKinds.kindView(nil))
        XCTAssertNil(MessageMeta(raw: nil))
    }

    func testCallNoticeCentredWithMetasTypeAsSmallPrint() {
        let v = view(#"{"kind":"call_notice","type":"unsupported","subtype":"missed_call","errors":[{"code":131051,"title":"Message type unknown"}]}"#)!
        XCTAssertEqual(v.title, "WhatsApp sent a notice about a call")
        XCTAssertTrue(v.centred)
        XCTAssertEqual(v.details, "type “unsupported” · 131051 Message type unknown")
    }

    func testAnEmptyRowOnOurSideIsNeverCalledSomethingWhatsAppWontShow() {
        XCTAssertEqual(MessageKinds.viewForRow(text: "", mediaType: nil, meta: nil, direction: "outbound")?.title, "(empty message)")
        XCTAssertNil(MessageKinds.viewForRow(text: "Karibu!", mediaType: nil, meta: nil, direction: "outbound"))
        XCTAssertEqual(MessageKinds.viewForRow(text: "", mediaType: nil, meta: nil, direction: "inbound")?.title,
                       "Sent something WhatsApp doesn't let us show here.")
    }

    func testExplicitWhatsAppAlbumMarkersAreInformational() {
        for subtype in ["album", "image_album", "media_album"] {
            let v = MessageKinds.viewForRow(text: nil, mediaType: nil, meta: meta(#"{"kind":"unsupported","type":"unsupported","subtype":"\#(subtype)","label":"album","errors":[{"code":131051,"title":"Message type unknown"}]}"#), direction: "inbound")!
            XCTAssertTrue(v.centred)
            XCTAssertTrue(v.title.contains("Photo album"))
            XCTAssertNil(v.details)
        }
        XCTAssertEqual(view(#"{"kind":"unsupported","errors":[{"code":131051}]}"#)?.centred, false)
        XCTAssertNil(MessageKinds.viewForRow(text: nil, mediaType: "image", meta: nil, direction: "inbound"))
    }

    func testADistinctMediaFailureStaysVisibleAndAnUnknownMessageNeverBecomesADownload() {
        let warning = view(#"{"kind":"unsupported","type":"unsupported","subtype":"album","errors":[{"code":131052}]}"#)!
        XCTAssertFalse(warning.centred)
        XCTAssertTrue(warning.details?.contains("131052") == true)
        let unknown = view(#"{"kind":"unsupported","type":"unsupported","label":"message","errors":[{"code":131051}],"payload":{"url":"https://untrusted.invalid/file"}}"#)!
        XCTAssertEqual(unknown.title, "WhatsApp message unavailable")
        XCTAssertTrue(unknown.details?.contains("131051") == true)
        XCTAssertNil(unknown.link)
    }

    func testTheThreadRowCarriesItsRecord() throws {
        let m = try NeemaJSON.decode(ThreadMsg.self, from: #"{"id":"m1","direction":"inbound","text":"","meta":{"kind":"unsupported","type":"unsupported","subtype":"album"}}"#)
        XCTAssertEqual(m.meta?.subtype, "album")
        let plain = try NeemaJSON.decode(ThreadMsg.self, from: #"{"id":"m2","text":"hi","meta":null}"#)
        XCTAssertNil(plain.meta)
    }

    func testAnAlbumNoticeIsACentredRowAndAStickerNeverJoinsAnAlbum() throws {
        let rows = try [
            #"{"id":"n","direction":"inbound","text":"","created_at":"2026-12-01T10:00:00Z","meta":{"kind":"unsupported","type":"unsupported","subtype":"album"}}"#,
            #"{"id":"p1","direction":"inbound","media_type":"image","media_url":"https://x/1.jpg","created_at":"2026-12-01T10:00:01Z"}"#,
            #"{"id":"s","direction":"inbound","media_type":"image","media_url":"https://x/s.webp","created_at":"2026-12-01T10:00:02Z","meta":{"kind":"sticker"}}"#,
        ].map { try NeemaJSON.decode(ThreadMsg.self, from: $0) }
        let built = ThreadRows.build(ThreadRows.sort(rows), unreadSnap: 0)
        guard case .kind(_, let v) = built[0] else { return XCTFail("expected the album notice as a centred row") }
        XCTAssertTrue(v.title.contains("Photo album"))
        XCTAssertTrue(built.dropFirst().allSatisfy { if case .bubble(_, let album) = $0 { return album == nil }; return false })
    }
}
