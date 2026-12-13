import XCTest
@testable import NeemaCore

/// apps/web/tests/templateSummary.test.mjs: WhatsApp template rows show their saved facts, nothing guessed.
final class TemplateSummaryTests: XCTestCase {
    private let header = "[WhatsApp template «order_update_category» sent] first_name: Grace"
    private var saved: String { header + " · order_number: your order · status: payment received — thank you! Production begins." }
    private let receipt = "https://neema.bethanyhouse.co.ke/api/r/DEMA42"
    private func outbound(_ text: String?) -> TemplateSummary? { MessageKinds.templateSummary(text, direction: "outbound") }
    private func meta(_ json: String) -> MessageMeta? { MessageMeta(raw: JSONValue.parse(json)) }

    func testUnmirroredTemplatesShowSavedFactsNeverAGuessedOrder() {
        XCTAssertEqual(outbound(saved), TemplateSummary(template: "order_update_category", name: "Grace", fieldOrder: "your order", recipient: "Grace",
                                                        order: nil, status: "Payment received — thank you! Production begins.", receipt: nil))
        XCTAssertEqual(outbound(saved.replacingOccurrences(of: "your order", with: "WA-261208-ABCDE"))?.order, "WA-261208-ABCDE")
        XCTAssertNil(outbound(header.replacingOccurrences(of: "Grace", with: "there"))?.recipient)
        XCTAssertNotNil(outbound(header))
        XCTAssertNil(outbound(header)?.status)
        XCTAssertTrue(outbound(saved + " · tracking soon")?.status?.hasSuffix(" · tracking soon") == true)
    }

    func testOnlyExactNeemaShortReceiptsBecomeLinks() {
        XCTAssertEqual(outbound(saved + " Receipt: " + receipt)?.receipt, receipt)
        XCTAssertEqual(MessageKinds.templatePreview(saved + " Receipt: " + receipt, direction: "outbound"),
                       "Payment received — thank you! Production begins. · Receipt")
        for url in ["javascript:alert(1)", receipt + "?next=elsewhere", receipt.replacingOccurrences(of: ".ke/", with: ".ke.example/"),
                    receipt.replacingOccurrences(of: "https:", with: "http:"), receipt + "/more", receipt.replacingOccurrences(of: ".ke/", with: ".ke@evil.example/")] {
            let result = outbound(saved + " Receipt: " + url)
            XCTAssertNil(result?.receipt)
            XCTAssertTrue(result?.status?.hasSuffix(url) == true, url)
        }
    }

    func testNeverReinterpretCustomerTextNormalMessagesOrMalformedRecords() {
        XCTAssertNil(MessageKinds.templateSummary(saved, direction: "inbound"))
        XCTAssertEqual(MessageKinds.templatePreview(saved, direction: "inbound"), saved)
        for text in [nil, "Hello *Grace*.", "Example " + saved, header + " · unknown: value", saved + "\n"] as [String?] {
            XCTAssertNil(outbound(text))
            XCTAssertEqual(MessageKinds.templatePreview(text, direction: "outbound"), text)
        }
    }

    func testNestedLegacyAndMalformedTemplateMetadataCannotLeakObjectStrings() {
        for template in [#""order_update_category""#, #"{"kind":"template","template":"order_update_category"}"#, "{}"] {
            XCTAssertEqual(MessageKinds.outreachBadge(meta(#"{"kind":"outreach","template":\#(template),"delivery":{"status":"read"}}"#))?.label,
                           "WhatsApp template · read")
        }
        XCTAssertEqual(MessageKinds.outreachBadge(meta(#"{"kind":"template","template":"invite"}"#))?.label, "WhatsApp template")
        XCTAssertNil(MessageKinds.outreachBadge(meta(#"{"delivery":{"status":{}}}"#)))
        XCTAssertEqual(MessageKinds.outreachBadge(meta(#"{"kind":"outreach","class":"routine"}"#))?.label, "follow-up")
    }

    func testFailedAndUnknownDeliveryWarningsSurviveSummaryRendering() {
        for status in ["unknown", "failed"] {
            let badge = MessageKinds.outreachBadge(meta(#"{"template":{"template":"order_update_category"},"delivery":{"status":"\#(status)"},"shadow":["held"]}"#))!
            XCTAssertTrue(badge.warn)
            XCTAssertTrue(badge.label.contains(status == "unknown" ? "check before resending" : "not delivered"))
            XCTAssertTrue(badge.detail?.contains("held") == true)
        }
    }

    func testASummaryKeepsOnlyTheDeliveryLabelAndAcceptsLongerCollisionRefs() {
        let base = #""kind":"outreach","template":{"template":"order_update_category"}"#
        XCTAssertNil(MessageKinds.outreachBadge(meta("{\(base)}"), summary: true))
        XCTAssertEqual(MessageKinds.outreachBadge(meta(#"{\#(base),"delivery":{"status":"read"}}"#), summary: true)?.label, "read")
        XCTAssertEqual(MessageKinds.outreachBadge(meta(#"{\#(base),"delivery":{"status":"failed"}}"#), summary: true)?.warn, true)
        XCTAssertEqual(outbound(saved + " Receipt: " + receipt + "ABCD")?.receipt, receipt + "ABCD")
    }

    func testKeepTheThankYouTogetherAndGiveProductionItsOwnLine() {
        for text in [String(saved.dropLast()), saved, saved + " Receipt: " + receipt] {
            XCTAssertEqual(MessageKinds.paymentUpdateLines(outbound(text)?.status), ["Payment received — thank you!", "Production begins"])
        }
        for value in [nil, "Payment received — thank you! Production begins tomorrow.", "Shipped. Tracking: A.12", "Payment pending"] as [String?] {
            XCTAssertNil(MessageKinds.paymentUpdateLines(value))
        }
    }
}
