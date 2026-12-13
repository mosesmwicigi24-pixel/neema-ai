import Foundation

// Read-only Hub payment evidence (GET /admin/conversations/payment-review,
// services/inbox_payments.py) — lib/api.ts PaymentEvidence / PaymentReport;
// Android core/model/PaymentEvidence.kt. Nothing here confirms a payment: a
// "paid" row is an order staff confirmed in the Hub; a "pending" row is what
// a customer said in a chat.

/// A Hub record id exactly as the web accepts one (`Number.isSafeInteger(id) && id >= 1`):
/// a JSON number that is a whole, safe, positive integer; anything else — text
/// ("177", "12/other"), a fraction, 0, a negative, an unsafe integer — is nil.
public enum HubId {
    /// JavaScript's Number.MAX_SAFE_INTEGER.
    public static let maxSafeInteger: Int64 = 9_007_199_254_740_991

    public static func read(_ v: JSONValue?) -> Int64? {
        guard case .number(let d)? = v, d.rounded() == d, d >= 1, d <= Double(maxSafeInteger) else { return nil }
        return Int64(d)
    }
}

/// One customer message that reported a payment, linked to the order it names.
public struct PaymentReport: Equatable, Hashable, Sendable, Decodable {
    public var claimId: String
    public var conversationId: String
    public var at: String
    public var quote: String?
    public var linkedByStaff: Bool
    public init(claimId: String = "", conversationId: String = "", at: String = "", quote: String? = nil, linkedByStaff: Bool = false) {
        self.claimId = claimId; self.conversationId = conversationId; self.at = at; self.quote = quote; self.linkedByStaff = linkedByStaff
    }
    enum K: String, CodingKey { case claim_id, conversation_id, at, quote, linked_by_staff }
    public init(from decoder: Decoder) throws {
        let c = try decoder.lenient(K.self)
        self.init(claimId: c.string(.claim_id, default: ""), conversationId: c.string(.conversation_id, default: ""), at: c.string(.at, default: ""),
                  quote: c.string(.quote), linkedByStaff: c.bool(.linked_by_staff, default: false))
    }
}

public struct OrderSuggestion: Equatable, Hashable, Sendable, Decodable {
    public var id: Int64
    public var number: String
    public init(id: Int64 = 0, number: String = "") { self.id = id; self.number = number }
    enum K: String, CodingKey { case id, number }
    public init(from decoder: Decoder) throws {
        let c = try decoder.lenient(K.self)
        self.init(id: c.int64(.id) ?? 0, number: c.string(.number, default: ""))
    }
}

public struct PaymentEvidence: Equatable, Hashable, Sendable, Decodable {
    /// The Hub order's numeric id — the only thing a Hub link is ever built from.
    public var hubId: Int64?
    /// Set on a customer's report (a claim); absent on a staff-confirmed order.
    public var claimId: String?
    public var reports: [PaymentReport]?
    public var linkedByStaff: Bool
    public var suggestions: [OrderSuggestion]?
    /// "awaiting" | "partial" | "cancelled" | "refunded" | "unavailable" — nil when fully paid.
    public var reviewState: String?
    public var balance: String?
    public var confirmedAt: String?
    public var person: String
    public var conversationId: String
    public var channel: String
    public var name: String?
    public var avatarUrl: String?
    public var countryIso: String?
    public var at: String
    public var products: [String]?
    public var methods: [String]?
    public var confirmedAmount: String?
    public var fulfillment: String?
    /// The customer's own words reporting the payment.
    public var quote: String?
    /// The order number the customer named.
    public var reference: String?
    /// The staff-confirmed Hub order number — set only on a confirmed order.
    public var order: String?
    /// The Hub's exact decimal, as text (never a float).
    public var amount: String?
    public var currency: String?

    public init(hubId: Int64? = nil, claimId: String? = nil, reports: [PaymentReport]? = nil, linkedByStaff: Bool = false,
                suggestions: [OrderSuggestion]? = nil, reviewState: String? = nil, balance: String? = nil, confirmedAt: String? = nil,
                person: String = "", conversationId: String = "", channel: String = "", name: String? = nil, avatarUrl: String? = nil,
                countryIso: String? = nil, at: String = "", products: [String]? = nil, methods: [String]? = nil, confirmedAmount: String? = nil,
                fulfillment: String? = nil, quote: String? = nil, reference: String? = nil, order: String? = nil, amount: String? = nil,
                currency: String? = nil) {
        self.hubId = hubId; self.claimId = claimId; self.reports = reports; self.linkedByStaff = linkedByStaff; self.suggestions = suggestions
        self.reviewState = reviewState; self.balance = balance; self.confirmedAt = confirmedAt; self.person = person
        self.conversationId = conversationId; self.channel = channel; self.name = name; self.avatarUrl = avatarUrl; self.countryIso = countryIso
        self.at = at; self.products = products; self.methods = methods; self.confirmedAmount = confirmedAmount; self.fulfillment = fulfillment
        self.quote = quote; self.reference = reference; self.order = order; self.amount = amount; self.currency = currency
    }

    enum K: String, CodingKey {
        case hub_id, claim_id, reports, linked_by_staff, suggestions, review_state, balance, confirmed_at, person, conversation_id, channel
        case name, avatar_url, country_iso, at, products, methods, confirmed_amount, fulfillment, quote, reference, order, amount, currency
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.lenient(K.self)
        self.init(
            hubId: HubId.read(c.value(.hub_id)), claimId: c.string(.claim_id),
            reports: c.value(.reports).map { _ in c.list(.reports) }, linkedByStaff: c.bool(.linked_by_staff, default: false),
            suggestions: c.value(.suggestions).map { _ in c.list(.suggestions) }, reviewState: c.string(.review_state),
            balance: c.string(.balance), confirmedAt: c.string(.confirmed_at), person: c.string(.person, default: ""),
            conversationId: c.string(.conversation_id, default: ""), channel: c.string(.channel, default: ""), name: c.string(.name),
            avatarUrl: c.string(.avatar_url), countryIso: c.string(.country_iso), at: c.string(.at, default: ""),
            products: c.value(.products).map { _ in c.stringList(.products) }, methods: c.value(.methods).map { _ in c.stringList(.methods) },
            confirmedAmount: c.string(.confirmed_amount), fulfillment: c.string(.fulfillment), quote: c.string(.quote),
            reference: c.string(.reference), order: c.string(.order), amount: c.string(.amount), currency: c.string(.currency)
        )
    }
}

/// One page of the payment review desk.
public struct PaymentReviewPage: Equatable, Sendable, Decodable {
    public var items: [PaymentEvidence]
    public var incomplete: Bool
    /// Hub orders still to check (the server's discovery backlog).
    public var unchecked: Int?
    /// The cursor of the next older page; nil on the last.
    public var before: Int64?
    public init(items: [PaymentEvidence] = [], incomplete: Bool = false, unchecked: Int? = nil, before: Int64? = nil) {
        self.items = items; self.incomplete = incomplete; self.unchecked = unchecked; self.before = before
    }
    enum K: String, CodingKey { case items, incomplete, unchecked, before }
    public init(from decoder: Decoder) throws {
        let c = try decoder.lenient(K.self)
        self.init(items: c.list(.items), incomplete: c.bool(.incomplete, default: false), unchecked: c.int(.unchecked), before: c.int64(.before))
    }
}
