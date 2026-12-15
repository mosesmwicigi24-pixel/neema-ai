import Foundation

/// One of the Sunrise inbox's visible queues: the web's `tabs` table, in order.
public struct SunriseQueue: Equatable, Sendable {
    public let key: String
    public let short: String
    public let label: String
    public let hint: String
}

/// The Sunrise staff inbox's rules (apps/web SunriseInbox.tsx, ConversationsView.tsx
/// and lib/customerFacts.ts) — Android's `Sunrise` object, one for one.
public enum Sunrise {
    public static let QUEUES: [SunriseQueue] = [
        SunriseQueue(key: "all", short: "Chats", label: "Chats", hint: "All chats, everyone"),
        SunriseQueue(key: "returning", short: "Repeat", label: "Repeat customers", hint: "Previous Hub buyers · read and unread chats"),
        SunriseQueue(key: "attention", short: "Action", label: "Action needed", hint: "Unread chats that need you and follow-ups due"),
        SunriseQueue(key: "pending", short: "Pending", label: "Pending payment confirmation", hint: "Customer reported payment · awaiting Hub confirmation"),
        SunriseQueue(key: "paid", short: "Paid", label: "Paid", hint: "Payments confirmed in Hub"),
    ]

    public static let MINE = SunriseQueue(key: "yours", short: "Me", label: "Me", hint: "Assigned to me")

    /// Who handles the chat — the segmented control. A second tap returns to "all".
    public static let HANDLERS: [(key: String, label: String, hint: String)] = [
        ("ai", "Neema", "Handled by Neema"),
        ("yours", "Me", "Assigned to me"),
        ("team", "Team", "Assigned to another staff member"),
        ("waiting", "Wait", "In human mode, awaiting assignment"),
    ]

    /// Repeat needs inbox AND order access; Pending and Paid also need the payment desk.
    public static func visibleQueues(canSeePayments: Bool, deskAvailable: Bool, includeMine: Bool = false) -> [SunriseQueue] {
        var queues = QUEUES.filter { q in
            switch q.key {
            case "returning": return canSeePayments
            case "pending", "paid": return canSeePayments && deskAvailable
            default: return true
            }
        }
        if includeMine { queues.insert(MINE, at: 1) }
        return queues
    }

    /// The queue the server filters show: Repeat is `tab=returning`, Action is `queue=attention`.
    public static func queueOf(_ f: InboxQuery) -> String {
        if f.tab == "returning" { return "returning" }
        if f.queue == "attention" { return "attention" }
        return "all"
    }

    /// The handler the segmented control shows: Neema is mode=ai, the rest are `owner`.
    public static func handlerOf(_ f: InboxQuery) -> String { f.mode == "ai" && f.owner == "all" ? "ai" : f.owner }

    /// The filters for `queue`. A different queue (or Chats again) starts clean — ConversationsView `choose`.
    public static func chooseQueue(_ f: InboxQuery, _ queue: String) -> InboxQuery {
        let fresh = queue != queueOf(f) || queue == "all"
        var out = fresh ? InboxQuery() : f
        switch queue {
        case "returning": out.tab = "returning"; out.queue = "all"
        case "attention": out.tab = "all"; out.queue = "attention"
        case "yours": out.owner = "yours"
        default: out.tab = "all"; out.queue = "all"
        }
        return out
    }

    /// Tapping a handler: Neema means mode=ai; Me/Team/Wait are the server's `owner`.
    public static func chooseHandler(_ f: InboxQuery, _ handler: String) -> InboxQuery {
        let next = handlerOf(f) == handler ? "all" : handler
        var out = f
        out.owner = next == "ai" ? "all" : next
        out.mode = next == "ai" ? "ai" : "all"
        return out
    }

    /// A queue's count as its tab shows it: "–" while unknown, "999+" past 999, "N+" for a partial paid list.
    public static func countLabel(_ n: Int?, more: Bool = false) -> String {
        guard let n = n else { return "–" }
        if n > 999 { return "999+" }
        return more ? "\(n)+" : String(n)
    }

    /// The server's count for a list queue (nil until it answers, or from a server that doesn't count it).
    public static func countOf(_ queue: String, _ s: InboxSummary?) -> Int? {
        switch queue {
        case "all": return s?.total
        case "returning": return s?.returning
        case "attention": return s?.attention
        case "yours": return s?.yours
        default: return nil
        }
    }

    /// The client's own check of one conversation against the filters (filteredConvs).
    public static func matches(_ c: Conversation, _ f: InboxQuery, me: String?, summary: InboxSummary?) -> Bool {
        if f.channel != "all" && c.channel != f.channel { return false }
        if let t = f.tag, !c.tags.contains(t) { return false }
        if f.mode != "all" && c.interceptMode != f.mode { return false }
        let held = c.interceptMode == "human"
        switch f.tab {
        case "unread": if c.unread <= 0 { return false }
        case "read": if c.unread > 0 { return false }
        case "human": if !held { return false }
        case "yours": if !held || c.assignedAgentId != me { return false }
        default: break
        }
        if f.owner != "all" && !held { return false }
        switch f.owner {
        case "yours": if c.assignedAgentId != me { return false }
        case "team": if c.assignedAgentId == nil || c.assignedAgentId == me { return false }
        case "waiting": if c.assignedAgentId != nil { return false }
        default: break
        }
        if f.queue == "attention" {
            // An older server ignores `queue`: show nothing rather than everything.
            if let s = summary, s.attention == nil { return false }
            // A read can clear a request for help while a follow-up stays due.
            let needsReply = c.unread > 0 && held && (c.assignedAgentId == nil || c.assignedAgentId == me)
            if !needsReply && !c.followUpDue { return false }
        }
        return true
    }

    /// What they last said about buying, in the row's words (lib/messageKinds CUSTOMER_STATE_WORD).
    public static let CUSTOMER_STATE_WORD: [String: String] = [
        "needs_time": "asked for time", "comparing": "comparing prices", "consulting": "consulting someone",
        "paid_claim": "says they paid", "ready": "ready to buy", "complaint": "complaint", "stop": "opted out",
    ]
}

/// Who handles a chat, as the inbox says it (customerFacts.ts handlingLabel).
public struct Handling: Equatable, Sendable {
    public let label: String
    public let mine: Bool
    public let assigned: Bool
}

public enum CustomerFacts {
    public static func handlingLabel(_ c: Conversation, agent: String?) -> Handling {
        if c.interceptMode == "paused" { return Handling(label: "Paused", mine: false, assigned: false) }
        if c.interceptMode == "ai" { return Handling(label: "Neema", mine: false, assigned: true) }
        guard let id = c.assignedAgentId, !id.isEmpty else { return Handling(label: "Unassigned", mine: false, assigned: false) }
        let mine = id == agent
        let first = (c.assignedAgentName ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            .split(whereSeparator: { $0.isWhitespace }).first.map(String.init) ?? ""
        return Handling(label: mine ? "You" : (first.isEmpty ? "Agent" : first), mine: mine, assigned: true)
    }

    /// Never turn a numeric Messenger/Instagram handle into a phone number.
    public static func chatNumber(channel: String, waId: String?) -> String {
        let v = (waId ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard channel == "whatsapp" else { return "" }
        return v.range(of: "^\\+?[1-9][0-9]{6,14}$", options: .regularExpression) != nil ? v : ""
    }

    /// A linked channel may hold the only saved stage. Never borrow from a different
    /// customer, nor pick one by channel order when linked records disagree.
    public static func withLeadStage(_ c: Conversation, _ rows: [Conversation]) -> Conversation {
        if !(c.leadStage ?? "").isEmpty { return c }
        guard let pid = c.personId, !pid.isEmpty else { return c }
        var known: String? = nil
        for row in rows {
            guard row.personId == pid, let st = row.leadStage, !st.isEmpty else { continue }
            if let k = known, k != st { var out = c; out.leadStage = "Check stage"; return out }
            known = st
        }
        guard let k = known else { return c }
        var out = c
        out.leadStage = k
        return out
    }

    /// The CRM starts unstaged leads at New.
    public static func stageOf(_ c: Conversation) -> String {
        let s = (c.leadStage ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return s.isEmpty ? "new" : s
    }

    /// "closed_won" → "Closed won".
    public static func stageLabel(_ stage: String) -> String {
        let spaced = stage.replacingOccurrences(of: "_", with: " ")
        return spaced.prefix(1).uppercased() + spaced.dropFirst()
    }

    /// The regional-indicator flag for an ISO code, or nil for anything that isn't one.
    public static func flagOf(_ iso: String?) -> String? {
        let code = (iso ?? "").trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard code.count == 2, code.unicodeScalars.allSatisfy({ $0.value >= 65 && $0.value <= 90 }) else { return nil }
        var out = ""
        for u in code.unicodeScalars { if let s = Unicode.Scalar(127397 + u.value) { out.unicodeScalars.append(s) } }
        return out
    }
}

/// The staff alert tray's rules (lib/alertTray.ts).
public enum AlertTray {
    /// The bell keeps the newest 60.
    public static let MAX = 60

    /// When an alert happened, in ms: the frame's `ts` in seconds or milliseconds, or an
    /// ISO time; never in the future and never missing (arrival time).
    public static func alertTime(_ ts: String?, now: Int64) -> Int64 {
        let raw = (ts ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        var at: Int64 = 0
        if let stamp = Double(raw) {
            if stamp > 0 { at = Int64(stamp < 1e12 ? stamp * 1000 : stamp) }
        } else if let ms = Fmt.millis(raw) {
            at = ms
        }
        return at > 0 && at <= now ? at : now
    }

    /// The conversation an alert names, whichever key the frame used.
    public static func conversationOf(_ conversationId: String?, _ convId: String?, _ convIdCamel: String?) -> String? {
        for v in [conversationId, convId, convIdCamel] { if let v = v, !v.isEmpty { return v } }
        return nil
    }

    /// Newest first, capped at `MAX`.
    public static func add<T>(_ items: [T], _ item: T) -> [T] { Array(([item] + items).prefix(MAX)) }

    /// Whether a muted tray stays quiet for an alert of `type`: muted until `until`
    /// (-1 = until switched back on, 0 = not muted). Calls always ring.
    public static func silent(_ type: String, until: Int64, now: Int64) -> Bool {
        type.range(of: "call", options: .caseInsensitive) == nil && (until == -1 || until > now)
    }
}

/// Avatar.tsx's placeholder portraits: the palette (as 0xRRGGBB) and the seed hash,
/// so the web and the apps pick the same portrait for a customer.
public enum Portraits {
    public static let PALETTE: [(sky: UInt32, base: UInt32, ink: UInt32)] = [
        (0xE1F4EB, 0xB5DFCE, 0x398471),
        (0xFEF0DA, 0xFFD799, 0xB56B22),
        (0xE3EEFF, 0xC1D9FA, 0x5078B4),
        (0xEEE9FC, 0xD7C9F6, 0x8063B5),
        (0xFBE9EC, 0xF3C8D0, 0xBB6078),
        (0xE3F4F6, 0xBCE1E8, 0x328294),
    ]

    /// `hash = (Math.imul(31, hash) + char.charCodeAt(0)) >>> 0` over the seed's code points.
    public static func index(_ seed: String) -> Int {
        var hash: UInt32 = 0
        for scalar in seed.unicodeScalars {
            // charCodeAt(0) of a code point: its first UTF-16 unit.
            let unit = UInt32(String(scalar).utf16.first ?? 0)
            hash = hash &* 31 &+ unit
        }
        return Int(hash % UInt32(PALETTE.count))
    }
}
