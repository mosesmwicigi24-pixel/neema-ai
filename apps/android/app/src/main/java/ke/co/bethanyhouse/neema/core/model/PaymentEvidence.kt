package ke.co.bethanyhouse.neema.core.model

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

// Read-only Hub payment evidence (GET /admin/conversations/payment-review,
// services/inbox_payments.py) — lib/api.ts PaymentEvidence / PaymentReport.
// Nothing here confirms a payment: a "paid" row is an order staff confirmed in
// the Hub; a "pending" row is what a customer said in a chat.

/** One customer message that reported a payment, linked to the order it names. */
@Serializable
data class PaymentReport(
    @SerialName("claim_id") val claimId: String = "",
    @SerialName("conversation_id") val conversationId: String = "",
    val at: String = "",
    val quote: String? = null,
    @SerialName("linked_by_staff") val linkedByStaff: Boolean = false,
)

@Serializable
data class OrderSuggestion(val id: Long = 0, val number: String = "")

@Serializable
data class PaymentEvidence(
    /** The Hub order's numeric id — the only thing a Hub link is ever built from. */
    @Serializable(with = HubIdSerializer::class) @SerialName("hub_id") val hubId: Long? = null,
    /** Set on a customer's report (a claim); absent on a staff-confirmed order. */
    @SerialName("claim_id") val claimId: String? = null,
    val reports: List<PaymentReport>? = null,
    @SerialName("linked_by_staff") val linkedByStaff: Boolean = false,
    val suggestions: List<OrderSuggestion>? = null,
    /** "awaiting" | "partial" | "cancelled" | "refunded" | "unavailable" — absent when fully paid. */
    @SerialName("review_state") val reviewState: String? = null,
    val balance: String? = null,
    @SerialName("confirmed_at") val confirmedAt: String? = null,
    val person: String = "",
    @SerialName("conversation_id") val conversationId: String = "",
    val channel: String = "",
    val name: String? = null,
    @SerialName("avatar_url") val avatarUrl: String? = null,
    @SerialName("country_iso") val countryIso: String? = null,
    val at: String = "",
    val products: List<String>? = null,
    val methods: List<String>? = null,
    @SerialName("confirmed_amount") val confirmedAmount: String? = null,
    val fulfillment: String? = null,
    /** The customer's own words reporting the payment. */
    val quote: String? = null,
    /** The order number the customer named. */
    val reference: String? = null,
    /** The staff-confirmed Hub order number — set only on a confirmed order. */
    val order: String? = null,
    /** The Hub's exact decimal, as a string (never a float). */
    val amount: String? = null,
    val currency: String? = null,
)

/** One page of the payment review desk. */
@Serializable
data class PaymentReviewPage(
    val items: List<PaymentEvidence> = emptyList(),
    val incomplete: Boolean = false,
    /** Hub orders still to check (the server's discovery backlog). */
    val unchecked: Int? = null,
    /** The cursor of the next older page; null on the last. */
    val before: Long? = null,
)
