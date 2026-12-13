import SwiftUI
import NeemaCore

/// Settings → Call audio reports (admins; the web's CallAudioReportsCard.tsx,
/// Android `CallAudioReportsCard`). When a call is answered but the audio never
/// connects, the device sends what it saw: how far the connection got, which
/// network paths it found, whether our own relay was offered
/// (GET /admin/calls-diagnostics). Whether our relay is on, a count per
/// plain-language reading, and each report — tap for the full text — with
/// Copy all. No customer number, no audio.
struct CallAudioReportsCard: View {
    @EnvironmentObject private var app: AppModel
    @Environment(\.neema) private var c
    @State private var data: CallAudioReports? = nil
    @State private var loading = false
    @State private var error: String? = nil
    @State private var open: Int? = nil

    var body: some View {
        SettingsCard(title: "Call audio reports",
                     description: "When a call is answered but the audio never connects, the device sends why. No numbers, no audio.") {
            HStack(spacing: 16) {
                if let d = data, !d.items.isEmpty {
                    TextLink(label: "Copy all", size: 13) {
                        UIPasteboard.general.string = callAudioReportsText(d)
                        app.toast("Call audio reports copied")
                    }
                }
                TextLink(label: "Refresh", size: 13) { load() }.disabled(loading)
            }
            .padding(.top, 8)
            if let e = error {
                Text(e).font(NeemaFont.manrope(13)).foregroundColor(c.red).fixedSize(horizontal: false, vertical: true).padding(.top, 8)
            }
            if error == nil && data == nil {
                Text("Loading…").font(NeemaFont.manrope(13)).foregroundColor(c.textDim).padding(.top, 8)
            }
            if let d = data {
                relay(d).padding(.top, 12)
                if d.items.isEmpty {
                    Text("No failed-audio reports.").font(NeemaFont.manrope(13)).foregroundColor(c.textDim).padding(.top, 12)
                } else {
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(Array(d.byReading.enumerated()), id: \.offset) { _, pair in
                            HStack(alignment: .top, spacing: 8) {
                                Text("\(pair.1)×").font(NeemaFont.manrope(13, .semibold)).monospacedDigit().foregroundColor(c.text)
                                Text(pair.0).font(NeemaFont.manrope(13)).foregroundColor(c.text).fixedSize(horizontal: false, vertical: true)
                            }
                        }
                    }
                    .padding(.top, 12)
                    VStack(alignment: .leading, spacing: 0) {
                        ForEach(Array(d.items.enumerated()), id: \.offset) { i, r in
                            if i > 0 { Rectangle().fill(c.hairline).frame(height: 1) }
                            Button { open = open == i ? nil : i } label: {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("\(audioStage(r.stage)) · \(r.at.map { Fmt.dateTime($0) } ?? "")")
                                        .font(NeemaFont.manrope(13, .medium)).foregroundColor(c.text)
                                    Text(audioReportLine(r)).font(NeemaFont.manrope(12)).foregroundColor(c.textDim)
                                }
                                .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                                .padding(.vertical, 8)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .accessibilityHint(open == i ? "Hides the report" : "Shows the report")
                            if open == i {
                                ScrollView {
                                    Text(callAudioReportText(r)).font(.system(size: 11, design: .monospaced)).foregroundColor(c.textDim)
                                        .textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading).padding(12)
                                }
                                .frame(maxHeight: 320)
                                .background(RoundedRectangle(cornerRadius: 8).fill(c.bg))
                                .overlay(RoundedRectangle(cornerRadius: 8).stroke(c.hairline, lineWidth: 1))
                                .padding(.bottom, 8)
                            }
                        }
                    }
                    .padding(.top, 12)
                }
            }
        }
        .onAppear { if data == nil { load() } }
    }

    private func relay(_ d: CallAudioReports) -> some View {
        let bg = c.isDark ? Color(hex: d.relay ? 0x273A2B : 0x362C20) : Color(hex: d.relay ? 0xEEF8E4 : 0xFFF4E5)
        let fg = c.isDark ? Color(hex: d.relay ? 0xCDFAAA : 0xFFBF70) : Color(hex: d.relay ? 0x1F4D0C : 0x7A4B00)
        return (Text("Our own call relay is \(d.relay ? "on" : "off"). ").bold()
                + Text(d.relay ? "Devices are offered it first."
                       : "Devices only have a free public relay to fall back on, so calls on mobile data and many Wi‑Fi networks may not connect."))
            .font(NeemaFont.manrope(13)).foregroundColor(fg).fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 12).padding(.vertical, 10)
            .background(RoundedRectangle(cornerRadius: 12).fill(bg))
    }

    private func load() {
        if loading { return }
        loading = true
        let api = app.container.api
        Task { @MainActor in
            do {
                data = try await api.calls.audioReports()
                error = nil
            } catch {
                if !SalesErrors.isCancellation(error) { self.error = "Couldn't load the call audio reports." }
            }
            loading = false
        }
    }
}
