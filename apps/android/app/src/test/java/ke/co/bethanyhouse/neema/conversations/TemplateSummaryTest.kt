package ke.co.bethanyhouse.neema.conversations

import ke.co.bethanyhouse.neema.core.net.NeemaJson
import ke.co.bethanyhouse.neema.feature.conversations.MessageKinds
import ke.co.bethanyhouse.neema.feature.conversations.MessageMeta
import ke.co.bethanyhouse.neema.feature.conversations.TemplateSummary
import org.junit.Assert.*
import org.junit.Test

/** apps/web/tests/templateSummary.test.mjs: WhatsApp template rows show their saved facts, nothing guessed. */
class TemplateSummaryTest {
    private val header = "[WhatsApp template «order_update_category» sent] first_name: Grace"
    private val saved = "$header · order_number: your order · status: payment received — thank you! Production begins."
    private val receipt = "https://neema.bethanyhouse.co.ke/api/r/DEMA42"
    private fun outbound(text: String?) = MessageKinds.templateSummary(text, "outbound")
    private fun meta(json: String) = MessageMeta.of(NeemaJson.parseToJsonElement(json))

    @Test fun unmirroredTemplatesShowSavedFactsNeverAGuessedOrder() {
        assertEquals(
            TemplateSummary("order_update_category", "Grace", "your order", "Grace", null, "Payment received — thank you! Production begins.", null),
            outbound(saved),
        )
        assertEquals("WA-261208-ABCDE", outbound(saved.replace("your order", "WA-261208-ABCDE"))!!.order)
        assertNull(outbound(header.replace("Grace", "there"))!!.recipient)
        assertNull(outbound(header)!!.status)
        assertTrue(outbound("$saved · tracking soon")!!.status!!.endsWith(" · tracking soon"))
    }

    @Test fun onlyExactNeemaShortReceiptsBecomeLinks() {
        assertEquals(receipt, outbound("$saved Receipt: $receipt")!!.receipt)
        assertEquals("Payment received — thank you! Production begins. · Receipt",
            MessageKinds.templatePreview("$saved Receipt: $receipt", "outbound"))
        for (url in listOf("javascript:alert(1)", "$receipt?next=elsewhere", receipt.replace(".ke/", ".ke.example/"),
            receipt.replace("https:", "http:"), "$receipt/more", receipt.replace(".ke/", ".ke@evil.example/"))) {
            val result = outbound("$saved Receipt: $url")!!
            assertNull(result.receipt)
            assertTrue(result.status!!.endsWith(url))
        }
    }

    @Test fun neverReinterpretCustomerTextNormalMessagesOrMalformedRecords() {
        assertNull(MessageKinds.templateSummary(saved, "inbound"))
        assertEquals(saved, MessageKinds.templatePreview(saved, "inbound"))
        for (text in listOf(null, "Hello *Grace*.", "Example $saved", "$header · unknown: value", "$saved\n")) {
            assertNull(outbound(text))
            assertEquals(text, MessageKinds.templatePreview(text, "outbound"))
        }
    }

    @Test fun nestedLegacyAndMalformedTemplateMetadataCannotLeakObjectStrings() {
        for (template in listOf("\"order_update_category\"", """{"kind":"template","template":"order_update_category"}""", "{}")) {
            assertEquals("WhatsApp template · read",
                MessageKinds.outreachBadge(meta("""{"kind":"outreach","template":$template,"delivery":{"status":"read"}}"""))!!.label)
        }
        assertEquals("WhatsApp template", MessageKinds.outreachBadge(meta("""{"kind":"template","template":"invite"}"""))!!.label)
        assertNull(MessageKinds.outreachBadge(meta("""{"delivery":{"status":{}}}""")))
        assertEquals("follow-up", MessageKinds.outreachBadge(meta("""{"kind":"outreach","class":"routine"}"""))!!.label)
    }

    @Test fun failedAndUnknownDeliveryWarningsSurviveSummaryRendering() {
        for (status in listOf("unknown", "failed")) {
            val badge = MessageKinds.outreachBadge(meta("""{"template":{"template":"order_update_category"},"delivery":{"status":"$status"},"shadow":["held"]}"""))!!
            assertTrue(badge.warn)
            assertTrue(badge.label.contains(if (status == "unknown") "check before resending" else "not delivered"))
            assertTrue(badge.detail!!.contains("held"))
        }
    }

    @Test fun aSummaryKeepsOnlyTheDeliveryLabelAndAcceptsLongerCollisionRefs() {
        val base = """"kind":"outreach","template":{"template":"order_update_category"}"""
        assertNull(MessageKinds.outreachBadge(meta("{$base}"), summary = true))
        assertEquals("read", MessageKinds.outreachBadge(meta("""{$base,"delivery":{"status":"read"}}"""), summary = true)!!.label)
        assertTrue(MessageKinds.outreachBadge(meta("""{$base,"delivery":{"status":"failed"}}"""), summary = true)!!.warn)
        assertEquals(receipt + "ABCD", outbound("$saved Receipt: ${receipt}ABCD")!!.receipt)
    }

    @Test fun keepTheThankYouTogetherAndGiveProductionItsOwnLine() {
        for (text in listOf(saved.dropLast(1), saved, "$saved Receipt: $receipt")) {
            assertEquals(listOf("Payment received — thank you!", "Production begins"), MessageKinds.paymentUpdateLines(outbound(text)!!.status))
        }
        for (value in listOf(null, "Payment received — thank you! Production begins tomorrow.", "Shipped. Tracking: A.12", "Payment pending")) {
            assertNull(MessageKinds.paymentUpdateLines(value))
        }
    }
}
