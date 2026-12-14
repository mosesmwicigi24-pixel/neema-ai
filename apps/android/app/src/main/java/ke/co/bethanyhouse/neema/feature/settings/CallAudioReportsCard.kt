package ke.co.bethanyhouse.neema.feature.settings

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import ke.co.bethanyhouse.neema.app.DashboardViewModel
import ke.co.bethanyhouse.neema.app.ToastType
import ke.co.bethanyhouse.neema.core.ui.theme.Neema
import ke.co.bethanyhouse.neema.core.util.Fmt
import ke.co.bethanyhouse.neema.feature.calls.CallAudioReports
import ke.co.bethanyhouse.neema.feature.calls.audioReportLine
import ke.co.bethanyhouse.neema.feature.calls.audioStage
import ke.co.bethanyhouse.neema.feature.calls.callAudioReportText
import ke.co.bethanyhouse.neema.feature.calls.callAudioReportsText
import kotlinx.coroutines.launch

/**
 * Settings → Call audio reports (admins; the web's CallAudioReportsCard.tsx).
 * When a call is answered but the audio never connects, the device sends what
 * it saw: how far the connection got, which network paths it found, whether
 * our own relay was offered (GET /admin/calls-diagnostics). Whether our relay
 * is on, a count per plain-language reading, and each report — tap for the
 * full text — with Copy all. No customer number, no audio.
 */
@Composable
internal fun CallAudioReportsCard(dash: DashboardViewModel) {
    val c = Neema.colors
    val scope = rememberCoroutineScope()
    var data by remember { mutableStateOf<CallAudioReports?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(false) }
    var open by rememberSaveable { mutableStateOf<Int?>(null) }
    val clipboard = LocalClipboardManager.current

    fun load() {
        if (loading) return
        loading = true
        scope.launch {
            try {
                data = dash.api.calls.audioReports()
                error = null
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (e: Exception) {
                error = "Couldn't load the call audio reports."
            } finally { loading = false }
        }
    }
    LaunchedEffect(Unit) { load() }

    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).background(c.bg2)
            .border(1.dp, if (c.isDark) c.hairline else c.bg4, RoundedCornerShape(16.dp)).padding(20.dp),
    ) {
        Row(verticalAlignment = Alignment.Top) {
            Column(Modifier.weight(1f)) {
                Text("Call audio reports", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = c.text, modifier = Modifier.semantics { heading() })
                Text(
                    "When a call is answered but the audio never connects, the device sends why. No numbers, no audio.",
                    fontSize = 10.sp, color = c.textDim, lineHeight = 16.sp, modifier = Modifier.padding(top = 2.dp),
                )
            }
            Spacer(Modifier.width(8.dp))
            val d = data
            if (d != null && d.items.isNotEmpty()) TextButton(onClick = {
                clipboard.setText(AnnotatedString(callAudioReportsText(d)))
                dash.toast("Call audio reports copied", ToastType.Success)
            }) { Text("Copy all", fontSize = 10.sp, fontWeight = FontWeight.SemiBold) }
            TextButton(onClick = ::load, enabled = !loading) { Text("Refresh", fontSize = 10.sp, fontWeight = FontWeight.SemiBold) }
        }
        error?.let { Text(it, fontSize = 11.sp, color = c.red, modifier = Modifier.padding(top = 12.dp).semantics { liveRegion = LiveRegionMode.Polite }) }
        val d = data
        if (error == null && d == null) Text("Loading…", fontSize = 11.sp, color = c.textDim, modifier = Modifier.padding(top = 12.dp))
        if (d != null) {
            val relayBg = if (c.isDark) (if (d.relay) Color(0xFF273A2B) else Color(0xFF362C20)) else (if (d.relay) Color(0xFFEEF8E4) else Color(0xFFFFF4E5))
            val relayFg = if (c.isDark) (if (d.relay) Color(0xFFCDFAAA) else Color(0xFFFFBF70)) else (if (d.relay) Color(0xFF1F4D0C) else Color(0xFF7A4B00))
            Text(
                AnnotatedString.Builder().apply {
                    pushStyle(androidx.compose.ui.text.SpanStyle(fontWeight = FontWeight.SemiBold))
                    append("Our own call relay is ${if (d.relay) "on" else "off"}.")
                    pop()
                    append(
                        if (d.relay) " Devices are offered it first."
                        else " Devices only have a free public relay to fall back on, so calls on mobile data and many Wi‑Fi networks may not connect.",
                    )
                }.toAnnotatedString(),
                fontSize = 11.sp, color = relayFg, lineHeight = 17.sp,
                modifier = Modifier.padding(top = 12.dp).fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(relayBg)
                    .padding(horizontal = 12.dp, vertical = 10.dp),
            )
            if (d.items.isEmpty()) Text("No failed-audio reports.", fontSize = 11.sp, color = c.textDim, modifier = Modifier.padding(top = 12.dp))
            else {
                Column(Modifier.padding(top = 12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    d.byReading.entries.sortedByDescending { it.value }.forEach { (reading, n) ->
                        Row {
                            Text("$n×", fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = c.text)
                            Spacer(Modifier.width(8.dp))
                            Text(reading, fontSize = 11.sp, color = c.text)
                        }
                    }
                }
                Column(Modifier.padding(top = 12.dp)) {
                    d.items.forEachIndexed { i, r ->
                        if (i > 0) Box(Modifier.fillMaxWidth().height(1.dp).background(c.hairline))
                        val expanded = open == i
                        Column(
                            Modifier.fillMaxWidth().clickable(role = Role.Button, onClickLabel = if (expanded) "Hide report" else "Show report") {
                                open = if (expanded) null else i
                            }.heightIn(min = 48.dp).padding(vertical = 8.dp),
                        ) {
                            Text(
                                "${audioStage(r.stage)} · ${r.at?.let(Fmt::dateTime).orEmpty()}",
                                fontSize = 11.sp, fontWeight = FontWeight.Medium, color = c.text,
                            )
                            Text(audioReportLine(r), fontSize = 10.sp, color = c.textDim)
                        }
                        if (expanded) SelectionContainer {
                            Text(
                                callAudioReportText(r), fontSize = 10.sp, fontFamily = FontFamily.Monospace, color = c.textDim, lineHeight = 13.sp,
                                modifier = Modifier.padding(bottom = 8.dp).fillMaxWidth().clip(RoundedCornerShape(8.dp)).background(c.bg)
                                    .border(1.dp, c.hairline, RoundedCornerShape(8.dp)).heightIn(max = 320.dp)
                                    .verticalScroll(rememberScrollState()).padding(12.dp),
                            )
                        }
                    }
                }
            }
        }
    }
}
