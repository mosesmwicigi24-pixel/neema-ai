import Foundation

// What a non-plain message IS, in words a person reads — a port of
// apps/web/src/lib/messageKinds.ts (Android's MessageKinds.kt). The server
// stores, for every message that is not plain text/media, a small record
// (`meta`); this turns it into a view — pure data, no SwiftUI — tested on its
// own (MessageKindsTests, TemplateSummaryTests). Rows written before the
// record existed are recognised from their old wording (legacyMeta).

public struct MetaError: Equatable, Hashable, Sendable {
    public var code: String?
    public var title: String?
}

public struct MetaContact: Equatable, Hashable, Sendable {
    public var name: String?
    public var phones: [String]
    public var org: String?
}

public struct MetaItem: Equatable, Hashable, Sendable {
    public var sku: String?
    public var qty: String?
}

/// messages.meta, read field by field (free-form JSONB: one odd value never sinks the row).
public struct MessageMeta: Equatable, Hashable, Sendable {
    public var type: String?
    public var kind: String?
    public var cls: String?
    /// A template name or record rode this message (any non-empty value counts, as on the web).
    public var hasTemplate = false
    public var deliveryStatus: String?
    public var shadow: [String] = []
    public var lat: Double?
    public var lng: Double?
    public var name: String?
    public var address: String?
    public var contacts: [MetaContact] = []
    public var emoji: String?
    public var toText: String?
    public var fields: [(String, String)] { fieldPairs.map { ($0.key, $0.value) } }
    var fieldPairs: [KeyValue] = []
    public var items: [MetaItem] = []
    public var count: Double?
    public var total: String?
    public var note: String?
    public var response: String?
    public var permanent = false
    public var expiresAt: String?
    public var subtype: String?
    public var newWaId: String?
    public var label: String?
    public var advice: String?
    public var app: String?
    /// nil = absent; a value that is not a list is `errorsMalformed`.
    public var errors: [MetaError]?
    public var errorsMalformed = false
    public var photo: String?
    public var video: String?
    /// Set by legacyMeta for rows stored before the record existed.
    public var legacy = false

    struct KeyValue: Equatable, Hashable, Sendable { let key: String; let value: String }

    public init(kind: String? = nil, type: String? = nil, legacy: Bool = false) {
        self.kind = kind; self.type = type; self.legacy = legacy
    }

    /// nil when the value is not an object (the web's `if (row.meta)`).
    public init?(raw: JSONValue?) {
        guard let o = raw?.objectValue else { return nil }
        func str(_ k: String) -> String? { let v = o[k]?.content ?? ""; return v.isEmpty ? nil : v }
        func num(_ k: String) -> Double? { if let d = o[k]?.doubleValue, d.isFinite { return d }; return nil }
        self.init()
        type = str("type"); kind = str("kind"); cls = str("class")
        switch o["template"] {
        case nil, .null?: hasTemplate = false
        case .string(let s)?: hasTemplate = !s.isEmpty
        case .bool(let b)?: hasTemplate = b
        case .number(let d)?: hasTemplate = d != 0
        default: hasTemplate = true
        }
        if case .string(let s)? = o["delivery"]?["status"], !s.isEmpty { deliveryStatus = s }
        shadow = (o["shadow"]?.arrayValue ?? []).compactMap { $0.content }
        lat = num("lat"); lng = num("lng"); name = str("name"); address = str("address")
        contacts = (o["contacts"]?.arrayValue ?? []).compactMap { c in
            guard let co = c.objectValue else { return nil }
            let n = co["name"]?.content ?? ""
            let org = co["org"]?.content ?? ""
            return MetaContact(name: n.isEmpty ? nil : n,
                               phones: (co["phones"]?.arrayValue ?? []).compactMap { $0.content }.filter { !$0.isEmpty },
                               org: org.isEmpty ? nil : org)
        }
        emoji = o["emoji"]?.stringValue; toText = o["to_text"]?.stringValue
        if let f = o["fields"]?.objectValue {
            // JSON objects keep no order in Swift: sorted keys give a stable card.
            fieldPairs = f.keys.sorted().compactMap { k in f[k]?.content.map { KeyValue(key: k, value: $0) } }
        }
        items = (o["items"]?.arrayValue ?? []).map { i in
            let sku = i["sku"]?.content ?? ""
            return MetaItem(sku: sku.isEmpty ? nil : sku, qty: i["qty"]?.content)
        }
        count = num("count"); total = str("total"); note = str("note")
        response = str("response"); permanent = o["permanent"]?.boolValue == true; expiresAt = str("expires_at")
        subtype = str("subtype"); newWaId = str("new_wa_id")
        label = o["label"]?.content
        advice = str("advice"); app = str("app")
        switch o["errors"] {
        case nil, .null?: errors = nil
        case .array(let a)?:
            errors = a.map { e in
                let code = e["code"]?.content ?? "", title = e["title"]?.content ?? ""
                return MetaError(code: code.isEmpty ? nil : code, title: title.isEmpty ? nil : title)
            }
        default: errors = []; errorsMalformed = true
        }
        photo = str("photo"); video = str("video")
        legacy = o["legacy"]?.boolValue == true
    }
}

public enum KindTone: String, Equatable, Hashable, Sendable { case neutral, info, good, warn, muted }

public struct KindLink: Equatable, Hashable, Sendable {
    public let href: String
    public let label: String
}

public struct KindView: Equatable, Hashable, Sendable {
    /// One glyph, decorative (the words carry the meaning).
    public let icon: String
    public let title: String
    /// Secondary lines, each already in words.
    public let lines: [String]
    public let tone: KindTone
    /// Render as a centred event pill (not something the customer "said").
    public let centred: Bool
    public var link: KindLink? = nil
    /// Small print for the team — Meta's type / error, never the payload.
    public var details: String? = nil
}

/// An unprompted outbound's quiet tag: "WhatsApp template", "follow-up", Meta's delivery status.
public struct OutreachBadge: Equatable, Hashable, Sendable {
    public let label: String
    public let warn: Bool
    public var detail: String? = nil
}

/// A WhatsApp template stored as its slots (templates.Template.render) — never reconstructed.
public struct TemplateSummary: Equatable, Hashable, Sendable {
    public let template: String
    public let name: String
    public let fieldOrder: String?
    public let recipient: String?
    public let order: String?
    public let status: String?
    public let receipt: String?
}

public enum MessageKinds {
    static let appDefault = "WhatsApp"
    static let genericAdvice = "You can ask them to send it as a photo or text."

    static func article(_ s: String) -> String { "aeiou".contains(s.lowercased().first ?? "x") ? "an" : "a" }

    /// A JS number as JS prints it: 3, not 3.0.
    static func jsNum(_ d: Double) -> String { d == d.rounded() && abs(d) < 1e15 ? String(Int64(d)) : String(d) }

    /// The whole string matches `pattern` (ICU; `\z`-anchored so a trailing line break never slips through).
    static func match(_ pattern: String, _ text: String) -> [String?]? {
        guard let re = try? NSRegularExpression(pattern: "^(?:" + pattern + ")\\z") else { return nil }
        let ns = text as NSString
        guard let m = re.firstMatch(in: text, range: NSRange(location: 0, length: ns.length)) else { return nil }
        return (0..<m.numberOfRanges).map { i in
            let r = m.range(at: i)
            return r.location == NSNotFound ? nil : ns.substring(with: r)
        }
    }

    /// A map link built ONLY from the coordinates (never a URL the sender chose).
    public static func mapsHref(_ lat: Double?, _ lng: Double?) -> String? {
        guard let lat = lat, let lng = lng, lat.isFinite, lng.isFinite, abs(lat) <= 90, abs(lng) <= 180 else { return nil }
        return "https://www.google.com/maps/search/?api=1&query=\(jsNum(lat)),\(jsNum(lng))"
    }

    /// "type “unsupported” · 131051 Message type unknown" — the team's small print.
    public static func detailsLine(_ meta: MessageMeta) -> String? {
        var bits: [String] = []
        if let t = meta.type, t != "unknown" { bits.append("type “\(t)”") }
        for e in meta.errors ?? [] {
            let t = [e.code, e.title].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " ")
            if !t.isEmpty { bits.append(t) }
        }
        return bits.isEmpty ? nil : bits.joined(separator: " · ")
    }

    static let oldNative = "⚠️ Sent a message we can't display here \\(([^)]*) type\\) — ask them to resend as text\\.?"
    static let oldMessenger = "⚠️ Sent a message we can't display here — ask them to resend as text\\.?"

    /// A record for a row stored before records existed — or nil for an ordinary message.
    public static func legacyMeta(_ text: String?, hasMedia: Bool) -> MessageMeta? {
        let t = (text ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if let m = match(oldNative, t) {
            let type = (m[1] ?? "").trimmingCharacters(in: .whitespaces)
            return MessageMeta(kind: "unsupported", type: type.isEmpty || type == "unknown" ? nil : type, legacy: true)
        }
        if match(oldMessenger, t) != nil || t == "[unsupported message]" { return MessageMeta(kind: "unsupported", legacy: true) }
        if t.isEmpty && !hasMedia { return MessageMeta(kind: "unsupported", legacy: true) }
        return nil
    }

    static let unsupportedLabel: [String: String] = [
        "unsupported": "", "unknown": "", "view_once": "view-once photo or video", "poll": "poll",
        "poll_creation": "poll", "video_note": "video note (a round video message)", "event": "event invitation",
        "ephemeral": "disappearing message", "request_welcome": "", "system": "",
    ]

    public static func unsupportedTitle(_ meta: MessageMeta) -> String {
        let app = meta.app ?? appDefault
        let raw: String
        if let l = meta.label { raw = l }
        else if let s = meta.subtype { raw = unsupportedLabel[s] ?? s.replacingOccurrences(of: "_", with: " ") }
        else if let t = meta.type { raw = unsupportedLabel[t] ?? t.replacingOccurrences(of: "_", with: " ") }
        else { raw = "" }
        let label = raw.trimmingCharacters(in: .whitespaces)
        return !label.isEmpty && label != "message"
            ? "Sent something \(app) doesn't let us show here — \(article(label)) \(label)."
            : "Sent something \(app) doesn't let us show here."
    }

    static func fmtExpiry(_ v: String?) -> String? {
        guard let s = v, let n = Double(s), n.isFinite else { return nil }
        let ms = n < 1e12 ? n * 1000 : n
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "d MMM"
        return f.string(from: Date(timeIntervalSince1970: ms / 1000))
    }

    static func isWhatsApp(_ m: MessageMeta) -> Bool { m.app == nil || m.app == "WhatsApp" }

    /// The card for a record, or nil when the row should render as plain text.
    public static func kindView(_ meta: MessageMeta?) -> KindView? {
        guard let meta = meta, let kind = meta.kind else { return nil }
        switch kind {
        case "location":
            let href = mapsHref(meta.lat, meta.lng)
            let place = [meta.name, meta.address].compactMap { $0 }.joined(separator: " · ")
            let lines: [String] = !place.isEmpty ? [place] : (meta.lat != nil && meta.lng != nil ? ["\(jsNum(meta.lat!)), \(jsNum(meta.lng!))"] : [])
            return KindView(icon: "📍", title: "Shared a location", lines: lines, tone: .info, centred: false,
                            link: href.map { KindLink(href: $0, label: "Open map") })
        case "contacts":
            let cs = meta.contacts.filter { $0.name != nil || !$0.phones.isEmpty }
            let title = cs.count > 1 ? "Shared \(cs.count) contacts" : "Shared a contact"
            let lines = cs.prefix(5).map { c in
                [c.name, c.phones.isEmpty ? nil : c.phones.joined(separator: ", "), c.org].compactMap { $0 }.joined(separator: " · ")
            }
            return KindView(icon: "👤", title: title, lines: lines.isEmpty ? ["A contact card"] : Array(lines), tone: .info, centred: false)
        case "reaction":
            let emoji = (meta.emoji ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let to = (meta.toText ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let units = Array(to.utf16)
            let short = units.count > 80 ? (String(decoding: units.prefix(79), as: UTF16.self) + "…") : to
            let quoted = to.isEmpty ? "your message" : "“\(short)”"
            return emoji.isEmpty
                ? KindView(icon: "↩︎", title: "Removed their reaction" + (to.isEmpty ? "" : " to \(quoted)"), lines: [], tone: .muted, centred: false)
                : KindView(icon: "↩︎", title: "Reacted \(emoji) to \(quoted)", lines: [], tone: .neutral, centred: false)
        case "call_permission":
            let exp = fmtExpiry(meta.expiresAt)
            if meta.response == "accept" {
                return KindView(icon: "✅", title: meta.permanent ? "Allowed WhatsApp calls — permanently" : "Allowed WhatsApp calls",
                                lines: !meta.permanent && exp != nil ? ["Until \(exp!)"] : [], tone: .good, centred: true)
            }
            if meta.response == "reject" { return KindView(icon: "🚫", title: "Declined WhatsApp calls", lines: [], tone: .warn, centred: true) }
            return KindView(icon: "📞", title: "Answered the call request", lines: [], tone: .neutral, centred: true)
        case "system":
            if meta.subtype == "user_changed_number" || meta.subtype == "customer_changed_number" {
                let lines = meta.newWaId.map { id in ["New number: +" + (id.hasPrefix("+") ? String(id.dropFirst()) : id)] } ?? []
                return KindView(icon: "📱", title: "Changed their WhatsApp number", lines: lines, tone: .info, centred: true)
            }
            if meta.subtype == "customer_identity_changed" || meta.subtype == "user_identity_changed" {
                return KindView(icon: "🔐", title: "Their WhatsApp security code changed", lines: [], tone: .muted, centred: true)
            }
            return KindView(icon: "ℹ️", title: "WhatsApp sent a notice about this chat", lines: [], tone: .muted, centred: true, details: detailsLine(meta))
        case "welcome":
            return KindView(icon: "👋", title: "Opened a chat with us for the first time", lines: [], tone: .info, centred: true)
        case "form":
            let title = meta.name != nil && meta.name != "flow" ? "Submitted a form — \(meta.name!)" : "Submitted a form"
            return KindView(icon: "📝", title: title,
                            lines: meta.fields.prefix(8).map { "\($0.0.replacingOccurrences(of: "_", with: " ")): \($0.1)" },
                            tone: .info, centred: false)
        case "order":
            let n = meta.count ?? meta.items.reduce(0.0) { sum, i in
                let q = i.qty.flatMap(Double.init) ?? 0
                return sum + (q != 0 && q.isFinite ? q : 1)
            }
            var lines = meta.items.prefix(6).map { "\($0.sku ?? "item") × \($0.qty ?? "1")" }
            if meta.items.count > 6 { lines.append("+\(meta.items.count - 6) more") }
            if let note = meta.note { lines.append("Note: “\(note)”") }
            return KindView(icon: "🛒", title: "Sent a cart — \(jsNum(n)) item\(n == 1 ? "" : "s")\(meta.total.map { " · \($0)" } ?? "")",
                            lines: lines, tone: .info, centred: false)
        case "deleted":
            return KindView(icon: "🗑️", title: "Deleted a message", lines: [], tone: .muted, centred: false)
        case "edited":
            return KindView(icon: "✏️", title: "Edited an earlier message",
                            lines: ["WhatsApp doesn't share the new wording with businesses — the original is what we have."],
                            tone: .muted, centred: false)
        case "comment_media":
            let title = meta.video != nil ? "Commented with a video" : meta.photo != nil ? "Commented with a photo or sticker" : "Commented without words"
            let link = meta.photo.flatMap { $0.hasPrefix("https://") ? KindLink(href: $0, label: "View the comment's image") : nil }
            return KindView(icon: meta.video != nil ? "🎥" : "📷", title: title, lines: [], tone: .neutral, centred: false, link: link)
        case "call_notice":
            return KindView(icon: "📞", title: "WhatsApp sent a notice about a call", lines: [], tone: .neutral, centred: true, details: detailsLine(meta))
        case "story_mention":
            return KindView(icon: "📸", title: "Mentioned us in their story", lines: [], tone: .info, centred: false)
        case "unsupported":
            // WhatsApp delivers the album marker separately, even before any
            // photos arrive. Error 131051 on its own says nothing about albums.
            let marker = meta.subtype ?? meta.type ?? ""
            let onlyUnknownType = !meta.errorsMalformed && (meta.errors ?? []).allSatisfy { $0.code == "131051" }
            if isWhatsApp(meta) && ["album", "media_album", "image_album"].contains(marker) && onlyUnknownType {
                return KindView(icon: "📷", title: "Photo album · Photos arrive separately", lines: [], tone: .neutral, centred: true)
            }
            if !meta.legacy && meta.subtype == nil && ((meta.label ?? "").isEmpty || meta.label == "message")
                && meta.type == "unsupported" && isWhatsApp(meta) {
                return KindView(icon: "💬", title: "WhatsApp message unavailable",
                                lines: ["WhatsApp didn’t include the content. Ask for a photo or text if needed."],
                                tone: .neutral, centred: false, details: detailsLine(meta))
            }
            let advice = meta.advice ?? genericAdvice
            return KindView(icon: "💬", title: unsupportedTitle(meta),
                            lines: meta.legacy && meta.type == nil ? ["This came in before we recorded message types.", advice] : [advice],
                            tone: .neutral, centred: false, details: detailsLine(meta))
        default:
            return nil
        }
    }

    /// The view for one thread row: its record, else a legacy reading of its text.
    /// Only a CUSTOMER's row can be "something WhatsApp won't show us" — an empty
    /// row on our side is ours, and says so plainly.
    public static func viewForRow(text: String?, mediaType: String?, meta: MessageMeta?, direction: String?) -> KindView? {
        if let meta = meta { return kindView(meta) }
        if direction == "outbound" {
            return !(text ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || mediaType != nil ? nil
                : KindView(icon: "·", title: "(empty message)", lines: [], tone: .muted, centred: false)
        }
        return kindView(legacyMeta(text, hasMedia: mediaType != nil))
    }

    // ── WhatsApp templates and unprompted outbound rows ──────────────────────

    static let templatePattern = "\\[WhatsApp template «([a-zA-Z0-9_]+)» sent\\] first_name: ([^\\s·]+)(?: · order_number: ([^·\\r\\n]+) · status: (.+))?"
    static let receiptPattern = "(.+?)\\. Receipt: (https://neema\\.bethanyhouse\\.co\\.ke/api/r/[A-HJ-NP-Z2-9]{6}(?:[A-HJ-NP-Z2-9]{4})?)"
    static let paymentUpdatePattern = "(Payment received — thank you!) (Production begins)\\.?"

    /// templates.Template.render stores these slots when there is no copy of the
    /// approved WhatsApp body. Never reconstruct a customer message or a Hub verdict.
    public static func templateSummary(_ text: String?, direction: String?) -> TemplateSummary? {
        guard direction == "outbound", let text = text, !text.isEmpty, let m = match(templatePattern, text) else { return nil }
        let template = m[1] ?? "", name = m[2] ?? ""
        let order = m[3], status = m[4]
        // Only Neema's exact, short order links (and the collision fallback) become actions.
        let receipt = status.flatMap { match(receiptPattern, $0) }
        let body = receipt != nil ? (receipt![1] ?? "") + "." : status
        let cap: String? = body.flatMap { b -> String? in b.isEmpty ? nil : String(b.prefix(1)).uppercased() + String(b.dropFirst()) }
        return TemplateSummary(template: template, name: name, fieldOrder: order,
                               recipient: name == "there" ? nil : name,
                               order: order == "your order" ? nil : order,
                               status: cap, receipt: receipt?[2])
    }

    /// Only the known two-part Hub update splits; free-form status text stays intact.
    public static func paymentUpdateLines(_ status: String?) -> [String]? {
        guard let s = status, let m = match(paymentUpdatePattern, s) else { return nil }
        return [m[1] ?? "", m[2] ?? ""]
    }

    /// What a quote of a template row shows: the facts, never the raw slot record.
    public static func templatePreview(_ text: String?, direction: String?) -> String? {
        guard let s = templateSummary(text, direction: direction) else { return text }
        return [s.order, s.status ?? "WhatsApp template", s.receipt != nil ? "Receipt" : nil].compactMap { $0 }.joined(separator: " · ")
    }

    static let classWord = ["routine": "follow-up", "promise": "check-in", "transactional": "reminder", "answer": "team answer"]

    public static func outreachBadge(_ meta: MessageMeta?, summary: Bool = false) -> OutreachBadge? {
        guard let meta = meta else { return nil }
        let isOutreach = meta.kind == "outreach" || meta.kind == "template"
        let delivery = meta.deliveryStatus
        if !isOutreach && delivery == nil && !meta.hasTemplate { return nil }
        var parts: [String] = []
        if !summary {
            if meta.hasTemplate || meta.kind == "template" { parts.append("WhatsApp template") }
            else if isOutreach { parts.append(classWord[meta.cls ?? ""] ?? "unprompted") }
        }
        switch delivery {
        case nil: break
        case "unknown"?: parts.append("delivery unknown — check before resending")
        case "failed"?: parts.append("not delivered")
        case let d?: parts.append(d)
        }
        let shadow = meta.shadow.first.map { "shadow: would have \($0)" }
        if parts.isEmpty && shadow == nil { return nil }
        return OutreachBadge(label: parts.joined(separator: " · "), warn: delivery == "unknown" || delivery == "failed", detail: shadow)
    }
}
