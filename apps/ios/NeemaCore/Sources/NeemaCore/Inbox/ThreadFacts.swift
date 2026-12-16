import Foundation

// The open thread's header facts — the chat-header half of
// apps/web/src/lib/customerFacts.ts and SunriseInbox.tsx (ThreadIdentity,
// CustomerFacts, SalesSummary), as pure data (Android's ThreadFacts.kt),
// tested in ThreadFactsTests. Namespaced so the inbox list's own port never collides.

// `Handling` (who is answering: You / a first name / Neema / Unassigned /
// Paused) is shared with the inbox list — see Sunrise.swift.

/// A Facebook comment's private Messenger reply (admin.py `private_reply`), as the staff see it.
public struct PrivateReply: Equatable, Hashable, Sendable {
    public let commentId: String
    public let text: String
    /// "accepted" | "failed" | "unknown"
    public let status: String
    public let translation: String?
    public let messengerConversationId: String?
    public let threadUrl: String?
    public let pageInboxUrl: String?

    public var statusLabel: String {
        switch status {
        case "accepted": return "Accepted by Messenger"
        case "failed": return "Send failed"
        default: return "Send unconfirmed"
        }
    }

    public init?(raw: JSONValue?) {
        guard let o = raw?.objectValue else { return nil }
        func s(_ k: String) -> String? { let v = o[k]?.content ?? ""; return v.isEmpty ? nil : v }
        guard let id = s("comment_id") else { return nil }
        commentId = id
        text = s("text") ?? ""
        let st = s("status") ?? ""
        status = st == "accepted" || st == "failed" ? st : "unknown"
        translation = s("translation")
        messengerConversationId = s("messenger_conversation_id")
        // Only web links leave the app.
        threadUrl = s("thread_url").flatMap { $0.hasPrefix("https://") ? $0 : nil }
        pageInboxUrl = s("page_inbox_url").flatMap { $0.hasPrefix("https://") ? $0 : nil }
    }
}

/// GET /admin/conversations/{id}/glance: the lead score and verified money collected.
public struct CustomerGlance: Equatable, Sendable {
    public struct Collected: Equatable, Sendable {
        public let currency: String
        public let amount: Double
        public let orders: Int
    }
    public let leadScore: Int?
    public let collected: [Collected]
    public struct Purchase: Equatable, Sendable, Decodable {
        public let number: String?
        public let at: String?
        public let amount: Double
        public let currency: String
    }
    public let purchases: [Purchase]?

    /// nil for the server's `null` (no existing profile to read).
    public init?(raw: JSONValue?) {
        guard let o = raw?.objectValue else { return nil }
        if let d = o["lead_score"]?.doubleValue, d.isFinite { leadScore = Int(d) } else { leadScore = nil }
        collected = (o["collected"]?.arrayValue ?? []).compactMap { m in
            guard let cur = m["currency"]?.stringValue, let amount = m["amount"]?.doubleValue else { return nil }
            return Collected(currency: cur, amount: amount, orders: Int(m["orders"]?.doubleValue ?? 0))
        }
        purchases = o["purchases"]?.arrayValue?.compactMap { try? NeemaJSON.decode(Purchase.self, from: $0.text) }
    }
}

/// A fresh picture of one of our posts (admin.py post_media).
public struct PostMedia: Equatable, Sendable {
    public let thumb: String
    public let mediaType: String?
    public let hasVideo: Bool
    public let permalink: String?

    public init?(raw: JSONValue?) {
        guard let o = raw?.objectValue, let t = o["thumb"]?.content, !t.isEmpty else { return nil }
        thumb = t
        let mt = o["media_type"]?.content ?? ""
        mediaType = mt.isEmpty ? nil : mt
        hasVideo = o["has_video"]?.boolValue == true
        let p = o["permalink"]?.content ?? ""
        permalink = p.isEmpty ? nil : p
    }
}

public enum ThreadFacts {
    public static func handling(_ c: Conversation, agent: String?) -> Handling {
        if c.interceptMode == "paused" { return Handling(label: "Paused", mine: false, assigned: false) }
        if c.interceptMode == "ai" { return Handling(label: "Neema", mine: false, assigned: true) }
        guard let holder = c.assignedAgentId else { return Handling(label: "Unassigned", mine: false, assigned: false) }
        let mine = holder == agent
        let first = (c.assignedAgentName ?? "").split(whereSeparator: { $0.isWhitespace }).first.map(String.init)
        return Handling(label: mine ? "You" : (first ?? "Agent"), mine: mine, assigned: true)
    }

    /// Never turn a numeric Messenger/Instagram handle into a phone number.
    public static func chatNumber(channel: String?, waId: String?) -> String {
        let v = (waId ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard channel == "whatsapp", v.range(of: "^\\+?[1-9][0-9]{6,14}$", options: .regularExpression) != nil else { return "" }
        return v
    }

    /// A linked channel may hold the only saved stage. Never borrow from a different
    /// customer, or choose a stage by channel order when linked records disagree ("Check stage").
    public static func withLeadStage(_ c: Conversation, rows: [Conversation]) -> Conversation {
        if !(c.leadStage ?? "").isEmpty { return c }
        guard let person = c.personId else { return c }
        var known: String? = nil
        for row in rows {
            guard row.personId == person, let st = row.leadStage, !st.isEmpty else { continue }
            if let k = known, k != st { var out = c; out.leadStage = "Check stage"; return out }
            known = st
        }
        guard let k = known else { return c }
        var out = c; out.leadStage = k; return out
    }

    /// The CRM starts unstaged leads at New.
    public static func stage(_ c: Conversation) -> String {
        let s = (c.leadStage ?? "").trimmingCharacters(in: .whitespaces)
        return s.isEmpty ? "new" : s
    }

    /// "negotiation" → "Negotiation", "Check stage" → "Check Stage" (CSS capitalize).
    public static func stageLabel(_ stage: String) -> String {
        stage.replacingOccurrences(of: "_", with: " ").split(separator: " ", omittingEmptySubsequences: false)
            .map { w -> String in String(w.prefix(1)).uppercased() + String(w.dropFirst()) }.joined(separator: " ")
    }

    static func validIso(_ iso: String?) -> String? {
        let code = (iso ?? "").trimmingCharacters(in: .whitespaces).uppercased()
        return code.range(of: "^[A-Z]{2}$", options: .regularExpression) != nil ? code : nil
    }

    /// The flag emoji for a two-letter country code, or nil.
    public static func flag(_ iso: String?) -> String? {
        guard let code = validIso(iso) else { return nil }
        var out = ""
        for u in code.unicodeScalars { if let f = Unicode.Scalar(127397 + u.value) { out.unicodeScalars.append(f) } }
        return out
    }

    /// The country's English name from its code, else the stored country words.
    public static func country(iso: String?, fallback: String?) -> String? {
        if let code = validIso(iso), let n = Locale(identifier: "en_US").localizedString(forRegionCode: code), !n.isEmpty, n != code { return n }
        let f = (fallback ?? "").trimmingCharacters(in: .whitespaces)
        return f.isEmpty ? nil : f
    }

    /// The phone line only when the name is not that same number again.
    public static func phoneIsName(_ name: String, phone: String) -> Bool {
        !phone.isEmpty && name.filter(\.isNumber) == phone.filter(\.isNumber) && !name.contains(where: \.isLetter)
    }

    /// Money the summary may show: a real ISO currency and a positive amount.
    public static func money(_ g: CustomerGlance) -> [CustomerGlance.Collected] {
        g.collected.filter { $0.currency.range(of: "^[A-Z]{3}$", options: .regularExpression) != nil && $0.amount.isFinite && $0.amount > 0 }
    }

    /// en-KE grouping, at most two decimals: 12,000 / 1,250.5.
    public static func amount(_ v: Double) -> String {
        let f = NumberFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.numberStyle = .decimal
        f.usesGroupingSeparator = true
        f.groupingSeparator = ","
        f.decimalSeparator = "."
        f.groupingSize = 3
        f.minimumFractionDigits = 0
        f.maximumFractionDigits = 2
        return f.string(from: NSNumber(value: v)) ?? String(v)
    }

    /// The same receipt can come with the source comment and with its public
    /// reply, even on different pages: it shows once, under the public reply when
    /// that is loaded, else under the comment.
    public static func privateReplyAnchors(_ items: [ThreadMsg]) -> [String: String] {
        var anchors: [String: String] = [:]
        for m in items {
            guard let r = m.privateReply else { continue }
            if m.direction == "outbound" || anchors[r.commentId] == nil { anchors[r.commentId] = m.id }
        }
        return anchors
    }
}
