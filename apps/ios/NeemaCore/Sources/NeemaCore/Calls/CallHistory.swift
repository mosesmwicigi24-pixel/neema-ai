import Foundation

// Pure logic behind the Calls history and details (web lib/callHistory.ts,
// lib/callCard.ts, lib/callStatus.ts and CallsView.tsx's row / timeline rules).
// Foundation only, so `swift test` proves it the way apps/web/tests does.
// Android `feature/calls/CallHistory.kt`.

// ── lib/callCard.ts: handles ──────────────────────────────────────────────

private let accountIdPattern = try! NSRegularExpression(pattern: #"^[A-Z]{2}\.[A-Za-z0-9]{1,128}$"#)

/// A WhatsApp account ID ("KE.Ab12…"): a customer WhatsApp reaches without a phone number.
public func isWhatsAppAccountId(_ value: String?) -> Bool {
    guard let v = value, !v.isEmpty else { return false }
    return accountIdPattern.firstMatch(in: v, range: NSRange(v.startIndex..., in: v)) != nil
}

/// The handle a call back dials: the number (or account ID) on WhatsApp, the PSID on Messenger.
public func callBackHandle(_ c: Call) -> String {
    if c.channel.lowercased() == CallWords.MESSENGER { return c.externalId ?? "" }
    if let w = c.waId, !w.isEmpty { return w }
    return c.externalId ?? ""
}

/// CallsView.tsx `canCallBack`: a call back goes out on the call's own app —
/// Messenger only while it can call, WhatsApp to a number or an account ID.
public func canCallBackOn(_ c: Call, messengerOutbound: Bool) -> Bool {
    if channelOf(c.channel) == CallWords.MESSENGER { return !(c.externalId ?? "").isEmpty && messengerOutbound }
    return !(c.waId ?? "").isEmpty || isWhatsAppAccountId(c.externalId)
}

// ── lib/callCard.ts: the card's words ─────────────────────────────────────

public enum CardTone: Equatable, Sendable { case good, bad, warn, muted, live }

public struct CallCardView: Equatable, Sendable {
    public let title: String
    public let outcome: String
    public let tone: CardTone
    public let who: String?
    public let duration: String?
    public let live: Bool
    public let owed: Bool
    public let returned: Bool
    public let app: String
}

/// "1:16" / "1:02:05" — nil for a call with no talk time.
public func fmtDuration(_ s: Int?) -> String? {
    guard let s = s, s > 0 else { return nil }
    let h = s / 3600, m = (s % 3600) / 60, sec = s % 60
    return h > 0 ? "\(h):" + String(format: "%02d:%02d", m, sec) : "\(m):" + String(format: "%02d", sec)
}

/// One rule per line, so a call reads the same for every outcome the log can hold.
public func callCardView(_ c: Call) -> CallCardView {
    let out = c.direction == "outbound"
    let agent = agentFirst(c.agentName)
    let app = c.channel.lowercased() == CallWords.MESSENGER ? "Messenger" : "WhatsApp"
    let status = c.status == "ended" ? "completed" : c.status
    let dir = out ? "Outgoing call" : "Incoming call"
    let took = agent.map { out ? "Called by \($0)" : "Answered by \($0)" }
    let called = agent.map { "Called by \($0)" }
    func v(_ title: String, _ outcome: String, _ tone: CardTone, _ who: String?, duration: String? = nil, live: Bool = false, owed: Bool = false, returned: Bool = false) -> CallCardView {
        CallCardView(title: title, outcome: outcome, tone: tone, who: who, duration: duration, live: live, owed: owed, returned: returned, app: app)
    }
    if c.audioFailed { return v(dir, "Audio failed", .bad, took) }
    switch status {
    case "ringing": return v(out ? "Calling…" : "Incoming call", out ? "Ringing" : "Ringing now", .live, out ? called : nil, live: true)
    case "answered": return v(dir, "On the call now", .live, took, live: true)
    case "completed": return v(dir, "Answered", .good, took, duration: fmtDuration(c.duration))
    case "missed", "callback":
        let owed = c.followUpOpen && c.followUpDoneAt == nil
        return v("Missed call", status == "callback" ? "Callback requested" : "Missed", .bad,
                 status == "callback" ? agent.map { "\($0) chose to call back" } : nil, owed: owed, returned: !owed)
    case "declined": return v("Incoming call", "Declined", .warn, agent.map { "Declined by \($0)" })
    case "no_answer": return v("Outgoing call", "No answer", .bad, called)
    case "rejected": return v("Outgoing call", "Declined by customer", .bad, called)
    case "cancelled": return v("Outgoing call", "Cancelled", .muted, called)
    case "failed": return v("Outgoing call", "Didn't go through", .bad, called)
    default: return v(dir, "Call", .muted, nil)
    }
}

/// callCard.ts `canCallBack`: offered only on a call owed to the customer, on
/// an app that can place calls now (Messenger only while the server says it can).
public func canCallBack(_ c: Call, messengerOutbound: Bool) -> Bool {
    if !callCardView(c).owed { return false }
    let handle = callBackHandle(c)
    if c.channel.lowercased() == CallWords.MESSENGER { return handle.contains(where: { $0.isNumber }) && messengerOutbound }
    return isWhatsAppAccountId(handle) || handle.filter({ $0.isNumber }).count >= 7
}

// ── lib/callHistory.ts ────────────────────────────────────────────────────

/// A missed call and the attempt that returned it (or, unanswered, the newest try).
public struct CallBack: Equatable, Sendable {
    public let original: Call
    public let attempt: Call
    public let answered: Bool
    public init(original: Call, attempt: Call, answered: Bool) { self.original = original; self.attempt = attempt; self.answered = answered }
}

private let connectedStatuses: Set<String> = ["answered", "completed", "ended"]

/// Relate recent attempts only when the recorded channel, handle and outcome agree.
public func callBackHistory(_ rows: [Call]) -> [String: CallBack] {
    var callbacks: [String: CallBack] = [:]
    var missed: [String: (Call, Int64)] = [:]
    let ordered = rows.compactMap { r in Fmt.millis(r.startedAt).map { (r, $0) } }
        .enumerated().sorted { a, b in a.element.1 != b.element.1 ? a.element.1 < b.element.1 : a.offset < b.offset }.map { $0.element }
    for (row, timestamp) in ordered {
        let channel = row.channel.isEmpty ? CallWords.WHATSAPP : row.channel
        let handle: String? = channel == CallWords.MESSENGER ? row.externalId : ((row.waId?.isEmpty == false) ? row.waId : row.externalId)
        guard let h = handle, !h.isEmpty else { continue }
        let key = "\(channel):\(h)"
        if row.status == "missed" || row.status == "callback" {
            if row.followUpDoneAt != nil { missed[key] = nil } else { missed[key] = (row, timestamp) }
            continue
        }
        guard let previous = missed[key], timestamp > previous.1 else { continue }
        let original = previous.0
        let connected = !row.audioFailed && connectedStatuses.contains(row.status)
        let answered = row.status != "answered" && connected && (row.answeredAt != nil || (row.duration ?? 0) > 0)
        if row.direction == "outbound" && answered && !original.followUpOpen {
            let cb = CallBack(original: original, attempt: row, answered: true)
            callbacks[original.callId] = cb
            callbacks[row.callId] = cb
        } else if row.direction == "outbound" && row.status == "no_answer" && original.followUpOpen {
            callbacks[original.callId] = CallBack(original: original, attempt: row, answered: false)
        }
        if connected { missed[key] = nil }
    }
    return callbacks
}

// ── CallsView.tsx: a row ──────────────────────────────────────────────────

/// The row's colour family: its icon tile and outcome word.
public enum RowTone: Equatable, Sendable { case missed, answered, other }

/// The row's glyph: the Figma's missed / incoming handsets, a plain phone, or the answered-callback handset.
public enum RowGlyph: Equatable, Sendable { case missed, incoming, phone, returned }

public struct CallRowView: Equatable, Sendable {
    public let label: String
    public let tone: RowTone
    public let glyph: RowGlyph
    /// This row is the attempt that answered a missed call.
    public let returned: Bool
    /// A call back to this missed call went unanswered (the attempt).
    public let retry: CallBack?
    /// The missed call this attempt returned.
    public let original: Call?
}

public func callRowView(_ c: Call, _ callback: CallBack?) -> CallRowView {
    let w = callRowWords(c)
    let returned = callback?.answered == true && callback?.attempt.callId == c.callId
    let retry = callback.flatMap { $0.answered ? nil : $0 }
    let label: String
    if returned { label = "Callback answered" }
    else if retry != nil { label = "No answer" }
    else if c.status == "missed" { label = "Missed call" }
    else { label = w.label }
    let tone: RowTone
    if c.audioFailed || c.followUpOpen || ["missed", "no_answer", "failed", "rejected"].contains(c.status) { tone = .missed }
    else if w.tone == .live || returned || c.answeredAt != nil || c.status == "completed" || c.status == "ended" { tone = .answered }
    else { tone = .other }
    let glyph: RowGlyph = tone == .missed ? .missed : (returned ? .returned : (c.direction == "outbound" ? .phone : .incoming))
    return CallRowView(label: label, tone: tone, glyph: glyph, returned: returned, retry: retry, original: returned ? callback?.original : nil)
}

/// One day of the history: follow-ups first, then answered calls, audio failures, and the rest folded away.
public struct DayGroup: Equatable, Sendable {
    public let label: String
    public let pending: [Call]
    public let answered: [Call]
    public let audioFailed: [Call]
    public let other: [Call]
    /// "Other calls (n)" folds away only when something above it is featured.
    public var otherFolded: Bool { !pending.isEmpty || !answered.isEmpty || !audioFailed.isEmpty }
}

public func dayGroups(_ rows: [Call], dayOf: (String?) -> String = { let d = Fmt.dayLabel($0); return d.isEmpty ? "Earlier" : d }) -> [DayGroup] {
    var days: [(String, [Call])] = []
    for c in rows {
        let label = dayOf(c.startedAt)
        if let last = days.last, last.0 == label { days[days.count - 1].1.append(c) } else { days.append((label, [c])) }
    }
    return days.map { day in
        let label = day.0, list = day.1
        let pending = list.filter { $0.followUpOpen }
        let answered = list.filter { !$0.followUpOpen && !$0.audioFailed && ($0.answeredAt != nil || connectedStatuses.contains($0.status)) }
        let failed = list.filter { $0.audioFailed && !$0.followUpOpen }
        let featured = Set((pending + answered + failed).map { $0.callId })
        return DayGroup(label: label, pending: pending, answered: answered, audioFailed: failed, other: list.filter { !featured.contains($0.callId) })
    }
}

/// The newest call that is an answered callback: the tablet shows it above the open call.
public func latestAnsweredCallback(_ rows: [Call], _ callbacks: [String: CallBack]) -> Call? {
    rows.first { r in callbacks[r.callId].map { $0.answered && $0.attempt.callId == r.callId } ?? false }
}

/// What opens first on a tablet: the newest follow-up, else the newest call that isn't the recent callback.
public func firstToOpen(_ shown: [Call], _ recentCallback: Call?) -> Call? {
    shown.first { $0.followUpOpen } ?? shown.first { $0.callId != recentCallback?.callId }
}

// ── CallsView.tsx: the details ────────────────────────────────────────────

/// The audio connected (a talk happened), as the details' recording line reads it.
public func callConnected(_ c: Call) -> Bool {
    !c.audioFailed && (c.answeredAt != nil || c.status == "completed" || c.status == "ended")
}

/// The status badge: "Missed call" or the status word; green only for a live call or one we answered.
public func statusBadge(_ c: Call) -> (word: String, positive: Bool) {
    let w = callRowWords(c)
    let positive = !c.audioFailed && (w.tone == .live || (c.direction != "outbound" && c.answeredAt != nil && c.status != "missed" && c.status != "callback"))
    return (c.status == "missed" ? "Missed call" : w.label, positive)
}

/// The detail's line under the recording heading when there is nothing to play.
public func noRecordingLine(_ c: Call) -> String {
    if callRowWords(c).tone == .live { return "The call is still going." }
    if callConnected(c) { return "No recording was captured for this call." }
    return "The call didn’t connect. There’s no recording."
}

public enum StepTone: Equatable, Sendable { case information, positive, danger }
public struct TimelineStep: Equatable, Sendable {
    public let label: String
    public let at: String?
    public let tone: StepTone
    public init(_ label: String, _ at: String?, _ tone: StepTone) { self.label = label; self.at = at; self.tone = tone }
}

/// "4:12", "" for none (lib/callStatus.ts fmtCallDuration).
public func fmtCallDuration(_ s: Int?) -> String {
    guard let s = s, s != 0 else { return "" }
    return "\(s / 60):" + String(format: "%02d", s % 60)
}

/// Rang → answered by → ended, with the waits and the talk time.
public func timelineSteps(_ c: Call) -> [TimelineStep] {
    let out = c.direction == "outbound"
    let w = callRowWords(c)
    func secs(_ a: String?, _ b: String?) -> Int? {
        guard let x = Fmt.millis(a), let y = Fmt.millis(b) else { return nil }
        return max(0, Int((Double(y - x) / 1000).rounded()))
    }
    let rang = secs(c.startedAt, c.answeredAt ?? c.endedAt)
    let agent = (c.agentName ?? "").isEmpty ? nil : c.agentName
    var steps = [TimelineStep(out ? "Called\(agent.map { " by \($0)" } ?? "")" : "Rang the team", c.startedAt, .information)]
    if let a = c.answeredAt {
        steps.append(TimelineStep((out ? "Customer answered" : "Answered\(agent.map { " by \($0)" } ?? "")") + (rang.map { " · after \($0)s" } ?? ""), a, .positive))
    }
    if w.tone == .live {
        steps.append(TimelineStep(w.label, nil, .positive))
    } else {
        let talk = c.duration ?? secs(c.answeredAt, c.endedAt)
        let words: String
        if c.audioFailed { words = w.label }
        else if c.answeredAt != nil || c.status == "completed" || c.status == "ended" {
            let t = fmtCallDuration(talk)
            words = "Ended" + (t.isEmpty ? "" : " · \(t) talk time")
        } else {
            words = w.label + (rang.map { " · rang \($0)s" } ?? "")
                + ((agent != nil && ["declined", "callback", "cancelled"].contains(c.status)) ? " · \(agent!)" : "")
        }
        let missedIcon = c.status == "missed" || c.status == "callback"
        steps.append(TimelineStep(words, c.endedAt, c.audioFailed || missedIcon ? .danger : .positive))
    }
    return steps
}

/// The prices the call's brief names (insights.prices): read straight from the row, blanks dropped.
public func callPrices(_ raw: JSONValue?) -> [String] {
    func text(_ e: JSONValue?) -> String? {
        guard let e else { return nil }
        if let o = e.objectValue { return text(o["name"] ?? o["text"] ?? o["title"]) }
        if e.arrayValue != nil { return nil }
        let t = (e.content ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return t.isEmpty || t == "null" ? nil : t
    }
    // Never a string spread into letters (callFacts).
    guard let items = raw?.objectValue?["prices"]?.arrayValue else { return [] }
    return items.compactMap(text)
}

/// The transcript's state in one word: the server's folded `state` when it
/// sends one, else `status` folded here (legacy pending → queued, failed:<why> → failed).
public func transcriptState(_ t: CallTranscript) -> String {
    if let s = t.state?.trimmingCharacters(in: .whitespaces), !s.isEmpty { return s }
    let s = t.status.trimmingCharacters(in: .whitespaces)
    if s == "pending" { return "queued" }
    if s == "failed" || s.hasPrefix("failed:") { return "failed" }
    return s
}

/// Why the transcript failed, in words: the server's, else the reason code made readable.
public func transcriptFailureText(_ t: CallTranscript) -> String? {
    if let f = t.failure, !f.trimmingCharacters(in: .whitespaces).isEmpty { return f }
    let s = t.status.trimmingCharacters(in: .whitespaces)
    guard s.hasPrefix("failed:") else { return nil }
    let why = String(s.dropFirst(7)).replacingOccurrences(of: "_", with: " ")
    return why.trimmingCharacters(in: .whitespaces).isEmpty ? nil : why
}

/// The details have recording notes to show (a recording, a summary, insights or a transcript job).
public func hasCallNotes(_ c: Call) -> Bool {
    c.hasRecording || !(c.summary ?? "").isEmpty || c.insightsRaw?.objectValue != nil || (c.transcriptStatus != nil && c.transcriptStatus != "none")
}

// ── Settings → Call audio reports (CallAudioReportsCard.tsx) ──────────────

/// POST /admin/calls/{id}/conversation.
public struct CallConversation: Equatable, Sendable, Decodable {
    public var conversationId: String
    public init(conversationId: String = "") { self.conversationId = conversationId }
    enum K: String, CodingKey { case conversation_id }
    public init(from decoder: Decoder) throws {
        self.init(conversationId: (try decoder.lenient(K.self)).string(.conversation_id, default: ""))
    }
}

/// One device report of a call whose audio did not connect. No customer number, no audio.
public struct CallAudioReport: Equatable, Sendable, Decodable {
    public var at: String?
    public var call: String?
    public var agent: String?
    public var stage: String?
    public var direction: String?
    public var connection: String?
    public var ice: String?
    public var gathering: String?
    public var local: [String: Int]
    public var remote: [String: Int]
    public var pair: String?
    public var relayOffered: Bool
    public var relayErrors: Int
    public var seconds: Int
    public var client: String?
    public var platform: String?
    public var network: String?
    public var reading: String?

    public init(at: String? = nil, call: String? = nil, agent: String? = nil, stage: String? = nil, direction: String? = nil,
                connection: String? = nil, ice: String? = nil, gathering: String? = nil, local: [String: Int] = [:], remote: [String: Int] = [:],
                pair: String? = nil, relayOffered: Bool = false, relayErrors: Int = 0, seconds: Int = 0, client: String? = nil,
                platform: String? = nil, network: String? = nil, reading: String? = nil) {
        self.at = at; self.call = call; self.agent = agent; self.stage = stage; self.direction = direction
        self.connection = connection; self.ice = ice; self.gathering = gathering; self.local = local; self.remote = remote
        self.pair = pair; self.relayOffered = relayOffered; self.relayErrors = relayErrors; self.seconds = seconds; self.client = client
        self.platform = platform; self.network = network; self.reading = reading
    }

    enum K: String, CodingKey {
        case at, call, agent, stage, direction, connection, ice, gathering, local, remote, pair, relay_offered, relay_errors, seconds, client, platform, network, reading
    }
    public init(from decoder: Decoder) throws {
        let c = try decoder.lenient(K.self)
        func counts(_ v: JSONValue?) -> [String: Int] {
            var out: [String: Int] = [:]
            for (k, n) in v?.objectValue ?? [:] { if let i = n.content.flatMap({ Double($0) }) { out[k] = Int(i) } }
            return out
        }
        self.init(at: c.string(.at), call: c.string(.call), agent: c.string(.agent), stage: c.string(.stage), direction: c.string(.direction),
                  connection: c.string(.connection), ice: c.string(.ice), gathering: c.string(.gathering), local: counts(c.value(.local)),
                  remote: counts(c.value(.remote)), pair: c.string(.pair), relayOffered: c.bool(.relay_offered, default: false),
                  relayErrors: c.int(.relay_errors, default: 0), seconds: c.int(.seconds, default: 0), client: c.string(.client),
                  platform: c.string(.platform), network: c.string(.network), reading: c.string(.reading))
    }
}

/// GET /admin/calls-diagnostics.
public struct CallAudioReports: Equatable, Sendable, Decodable {
    public var count: Int
    /// The count per plain-language reading, most first.
    public var byReading: [(String, Int)] { byReadingMap.sorted { $0.value != $1.value ? $0.value > $1.value : $0.key < $1.key }.map { ($0.key, $0.value) } }
    public var byReadingMap: [String: Int]
    public var items: [CallAudioReport]
    public var relay: Bool
    public init(count: Int = 0, byReading: [String: Int] = [:], items: [CallAudioReport] = [], relay: Bool = false) {
        self.count = count; self.byReadingMap = byReading; self.items = items; self.relay = relay
    }
    public static func == (a: CallAudioReports, b: CallAudioReports) -> Bool {
        a.count == b.count && a.byReadingMap == b.byReadingMap && a.items == b.items && a.relay == b.relay
    }
    enum K: String, CodingKey { case count, by_reading, items, relay }
    public init(from decoder: Decoder) throws {
        let c = try decoder.lenient(K.self)
        var by: [String: Int] = [:]
        for (k, n) in c.value(.by_reading)?.objectValue ?? [:] { if let i = n.content.flatMap({ Double($0) }) { by[k] = Int(i) } }
        let items = (c.value(.items)?.arrayValue ?? []).compactMap { try? NeemaJSON.decode(CallAudioReport.self, from: $0) }
        self.init(count: c.int(.count, default: items.count), byReading: by, items: items, relay: c.bool(.relay, default: false))
    }
}

public let AUDIO_STAGE: [String: String] = [
    "connect_guard": "Answered, no audio after 20 seconds",
    "ended_before_audio": "Call ended before audio connected",
    "ice_failed": "No network path could be opened",
    "ice_lost": "Connected, then the path was lost",
    "no_answer_sdp": "WhatsApp's answer never arrived",
    "mic": "Microphone could not be opened",
    "signalling": "Call setup failed",
    "other": "Other",
]
private let PATH_KIND: [String: String] = ["host": "direct", "srflx": "via STUN", "prflx": "peer", "relay": "via relay"]

public func audioStage(_ stage: String?) -> String { AUDIO_STAGE[stage ?? ""] ?? stage ?? "?" }

private func paths(_ c: [String: Int]) -> String {
    // The server writes host, srflx, prflx, relay in that order; keep it.
    let order = ["host", "srflx", "prflx", "relay"]
    let keys = order.filter { c[$0] != nil } + c.keys.filter { !order.contains($0) }.sorted()
    let parts = keys.compactMap { k -> String? in
        guard let n = c[k], n > 0 else { return nil }
        return "\(n) \(PATH_KIND[k] ?? k)"
    }
    return parts.isEmpty ? "none" : parts.joined(separator: ", ")
}

private func orElse(_ s: String?, _ d: String) -> String { (s ?? "").isEmpty ? d : s! }

/// One report as text, the web's exact lines (`when` is the device's local time).
public func callAudioReportText(_ r: CallAudioReport, when: (String?) -> String = { $0.map { Fmt.dateTime($0) } ?? "" }) -> String {
    let pair = (r.pair ?? "").isEmpty || r.pair == "none" ? "none" : (PATH_KIND[r.pair!] ?? r.pair!)
    return [
        "\(audioStage(r.stage)) · \(when(r.at))",
        r.reading ?? "",
        "\(r.direction ?? "?") call · \(r.client ?? "?") · \(orElse(r.platform, "device unknown")) · network \(orElse(r.network, "unknown"))\(r.agent.map { " · \($0)" } ?? "")",
        "Paths this device found: \(paths(r.local))",
        "Paths WhatsApp offered: \(paths(r.remote))",
        "Path chosen: \(pair)",
        "Our relay offered: \(r.relayOffered ? "yes" : "no") · relay errors: \(r.relayErrors)",
        "States: connection \(orElse(r.connection, "?")), ice \(orElse(r.ice, "?")), gathering \(orElse(r.gathering, "?")) · \(r.seconds)s",
    ].filter { !$0.isEmpty }.joined(separator: "\n")
}

/// "Copy all": the relay, the counts per reading, then every report.
public func callAudioReportsText(_ d: CallAudioReports, when: (String?) -> String = { $0.map { Fmt.dateTime($0) } ?? "" }) -> String {
    var lines = ["Our own relay: \(d.relay ? "ON" : "OFF")", "Reports: \(d.count)"]
    lines += d.byReading.map { "\($0.1) × \($0.0)" }
    lines.append("")
    for r in d.items { lines.append(callAudioReportText(r, when: when)); lines.append("") }
    return lines.joined(separator: "\n")
}

/// The device's line under a report's title.
public func audioReportLine(_ r: CallAudioReport) -> String {
    "\(r.direction == "outbound" ? "Outgoing" : "Incoming") · \(r.client ?? "?") · \(orElse(r.platform, "device unknown")) · \(orElse(r.network, "network unknown"))"
        + (r.agent.map { " · \($0)" } ?? "")
}
