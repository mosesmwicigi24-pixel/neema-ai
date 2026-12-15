package ke.co.bethanyhouse.neema.conversations

import ke.co.bethanyhouse.neema.core.util.AppClock

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Shader
import android.graphics.drawable.BitmapDrawable
import android.net.Uri
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.ViewModelStore
import androidx.lifecycle.ViewModelStoreOwner
import androidx.lifecycle.viewmodel.compose.LocalViewModelStoreOwner
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import app.cash.paparazzi.DeviceConfig
import app.cash.paparazzi.Paparazzi
import coil.Coil
import coil.ImageLoader
import com.android.resources.ScreenOrientation
import ke.co.bethanyhouse.neema.app.DashboardViewModel
import ke.co.bethanyhouse.neema.feature.conversations.*
import ke.co.bethanyhouse.neema.testing.AppFrame
import ke.co.bethanyhouse.neema.testing.FakeNeema
import ke.co.bethanyhouse.neema.testing.Fixtures
import ke.co.bethanyhouse.neema.testing.dashboard
import ke.co.bethanyhouse.neema.testing.fixtures.InboxFixtures
import ke.co.bethanyhouse.neema.testing.fixtures.InboxPersonaFixtures
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.TestCoroutineScheduler
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test

/**
 * The inbox and the thread in every state the web draws: tabs and filters,
 * empty / loading, bulk select, every bubble and media type, system pills,
 * notes, quotes, comment cards, translations, the composer in each window
 * state, AI drafts, attachments, the lock banner, dialogs, dark mode and the
 * tablet two-pane layout.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class ConversationsScreenshotTest {
    @get:Rule
    val paparazzi = Paparazzi(deviceConfig = DeviceConfig.PIXEL_6, showSystemUi = false, maxPercentDifference = 0.1)

    private val sched = TestCoroutineScheduler()

    @Before fun setUp() {
        Dispatchers.setMain(UnconfinedTestDispatcher(sched))
        // Photos have no network here: every image paints as a soft "photo" gradient.
        val img = photo()
        Coil.setImageLoader(
            ImageLoader.Builder(paparazzi.context)
                .components { add(coil.intercept.Interceptor { chain -> coil.request.SuccessResult(img, chain.request, coil.decode.DataSource.MEMORY) }) }
                .placeholder(img).build(),
        )
    }

    @After fun tearDown() = Dispatchers.resetMain()

    private fun photo(): BitmapDrawable {
        val b = Bitmap.createBitmap(800, 600, Bitmap.Config.ARGB_8888)
        Canvas(b).drawRect(0f, 0f, 800f, 600f, Paint().apply {
            shader = LinearGradient(0f, 0f, 800f, 600f, 0xFFB9C7AE.toInt(), 0xFF6F8566.toInt(), Shader.TileMode.CLAMP)
        })
        return BitmapDrawable(paparazzi.context.resources, b)
    }

    private class Owner : ViewModelStoreOwner { override val viewModelStore = ViewModelStore() }

    private class Screen(val fake: FakeNeema, val dash: DashboardViewModel, val vm: ConversationsViewModel, val owner: ViewModelStoreOwner)

    private fun screen(role: String = "admin", superuser: Boolean = true, setup: FakeNeema.() -> Unit = {}): Screen {
        val fake = FakeNeema.withFixtures().also(InboxFixtures::install).apply(setup)
        val dash = dashboard(paparazzi.context, fake, role, superuser)
        val owner = Owner()
        // The same instance the screen's viewModel { } call will find in this store.
        val vm = ViewModelProvider.create(owner, viewModelFactory { initializer { ConversationsViewModel(dash) } })[ConversationsViewModel::class]
        return Screen(fake, dash, vm, owner)
    }

    /**
     * The rows are computed in place when I/O is synchronous (as here), so the
     * list is ready the moment the ViewModel is — no polling. Asserting it (not
     * waiting for it) is what keeps these screenshots from ever being flaky.
     */
    private fun Screen.settle(rowCount: Int? = null): Screen {
        val n = vm.rows.value.size
        check(if (rowCount != null) n == rowCount else n > 0) { "rows not ready on the first frame: $n" }
        return this
    }

    private fun Screen.snap(dark: Boolean = false, extra: @Composable () -> Unit = {}) = paparazzi.snapshot {
        AppFrame(dark) {
            CompositionLocalProvider(LocalViewModelStoreOwner provides owner) {
                ConversationsScreen(dash)
                extra()
            }
        }
    }

    // A Galaxy Tab S9 Ultra upright: 924 × 1480 dp.
    private val tabletPortrait = DeviceConfig.NEXUS_10.copy(orientation = ScreenOrientation.PORTRAIT, screenWidth = 1848, screenHeight = 2960)

    // ═══════════════ The list ═══════════════

    @Test fun inbox_all() = screen().settle(6).snap()

    @Test fun inbox_all_dark() = screen().settle(6).snap(dark = true)

    // ═══════════════ Payment review desk and Activity (#439 / #446 / #455 / #459) ═══════════════

    private fun FakeNeema.paymentDesk() {
        on("GET", "/admin/conversations/payment-review", body = """{"items":[
          {"person":"p1","conversation_id":"c1","channel":"whatsapp","name":"Fr. Peter Kamau","country_iso":"KE","at":"${Fixtures.ago(40)}",
           "claim_id":"cl1","quote":"I have sent KES 7,000 via M-Pesa, code SKL4H2XQ9P","reference":"SKL4H2XQ9P","amount":"7000","currency":"KES",
           "methods":["M-Pesa"],"products":["Clergy Shirt — Black, 16 inch ×2"],
           "reports":[{"claim_id":"cl1","conversation_id":"c1","at":"${Fixtures.ago(40)}","quote":"I have sent KES 7,000 via M-Pesa"}]},
          {"person":"p9","conversation_id":"c6","channel":"whatsapp","name":"Deacon James Mwangi","country_iso":"KE","at":"${Fixtures.ago(300)}",
           "hub_id":1042,"order":"BH-1042","confirmed_amount":"12500.00","currency":"KES","confirmed_at":"${Fixtures.ago(290)}",
           "fulfillment":"Ready","methods":["M-Pesa"],"products":["Deacon Stole — Green","Alb — size M"]}
        ],"incomplete":false,"unchecked":0}""")
    }

    @Test fun desk_pending() = screen { paymentDesk() }.apply { vm.chooseQueue("pending") }.snap()

    @Test fun desk_paid_dark() = screen { paymentDesk() }.apply { vm.chooseQueue("paid") }.snap(dark = true)

    @Test fun thread_paymentReportedStrip() = screen {
        paymentDesk()
        on("GET", "/admin/conversations/[^/]+/activity", body = """{"orders_visible":true,"events":[
          {"id":"j1","kind":"enquiry","label":"Website enquiry verified","detail":"Clergy shirts for the parish","at":"${Fixtures.ago(60 * 26)}","actor":"neema","level":"customer"},
          {"id":"j2","kind":"order","label":"Hub order BH-1042 confirmed","detail":"KES 12,500 · M-Pesa","at":"${Fixtures.ago(60 * 25)}","hub_order_id":1042,"hub_order_number":"BH-1042","hub_customer_id":311,"level":"customer"},
          {"id":"j3","kind":"intercept","label":"Picked up by Moses Mwicigi","at":"${Fixtures.ago(50)}","actor":"staff","level":"customer"},
          {"id":"j4","kind":"chat","label":"Messaged on Facebook","detail":"Beautiful stoles! 🙏","at":"${Fixtures.ago(45)}","source_conversation_id":"c5","level":"customer"}
        ]}""")
    }.apply { vm.select("c1"); vm.setActivityOpen(true) }.snap()

    @Test fun inbox_unreadTab_filtersOpen() = screen {
        on("GET", "/admin/conversations", body = """{"items":[${InboxFixtures.conversations.filter { it.contains("\"unread\":0").not() }.joinToString(",")}],"next_cursor":null}""")
    }.apply { vm.setTab("unread"); vm.toggleFilters(); vm.setTag("vip") }.settle().snap()

    @Test fun inbox_channelTab_whatsapp() = screen {
        on("GET", "/admin/conversations", body = """{"items":[${InboxFixtures.conversations.filter { it.contains("\"channel\":\"whatsapp\"") }.joinToString(",")}],"next_cursor":null}""")
    }.apply { vm.setChannel("whatsapp") }.settle().snap()

    @Test fun inbox_empty() = screen {
        on("GET", "/admin/conversations", body = """{"items":[],"next_cursor":null}""")
        on("GET", "/admin/conversations/summary", body = """{"unread":0,"human":0,"yours":0,"unread_messages":{},"tags":[]}""")
    }.snap()

    /** The list could not load: never a false "none", and never "Loading…" forever — a quiet Retry. */
    @Test fun inbox_error() = screen {
        on("GET", "/admin/conversations", code = 500, body = """{"detail":"down"}""")
    }.snap()

    @Test fun inbox_error_dark() = screen {
        on("GET", "/admin/conversations", code = 500, body = """{"detail":"down"}""")
    }.snap(dark = true)
    @Test fun inbox_bulkSelect() = screen().settle(6).apply {
        vm.enterSelect("p1"); vm.toggleRow("c6"); vm.toggleRow("c2")
    }.snap()

    @Test fun inbox_bulkSelect_dark() = screen().settle(6).apply { vm.enterSelect("p1") }.snap(dark = true)

    // ═══════════════ The thread ═══════════════

    /** Human-held by me, reply window open: the composer with the AI draft button. */
    @Test fun thread_humanMine_windowOpen() = screen().settle().apply { vm.select("c1") }.snap()

    @Test fun thread_humanMine_windowOpen_dark() = screen().settle().apply { vm.select("c1") }.snap(dark = true)

    /** The rich thread in screen-sized slices (a 7000px image is unreadable once scaled). */
    private fun richSlice(from: String, to: String): String {
        val all = kotlinx.serialization.json.Json.parseToJsonElement(InboxFixtures.richThread) as kotlinx.serialization.json.JsonArray
        val ids = all.map { (it as kotlinx.serialization.json.JsonObject)["id"].toString().trim('"') }
        return kotlinx.serialization.json.JsonArray(all.subList(ids.indexOf(from), ids.indexOf(to) + 1)).toString()
    }

    private fun bubbles(from: String, to: String, dark: Boolean) =
        screen { on("GET", "/admin/conversations/[^/]+/messages", body = richSlice(from, to)) }
            .settle().apply { vm.select("c2") }.snap(dark = dark)

    /** Formatting, translations both ways, the escalation card, flag and generic pills. */
    @Test fun bubbles_textPillsTranslations() = bubbles("r1", "e4", false)
    @Test fun bubbles_textPillsTranslations_dark() = bubbles("r1", "e4", true)

    /** A three-photo album, a text, and our photo with its AI analysis. */
    @Test fun bubbles_photos() = bubbles("i1", "i4", false)
    @Test fun bubbles_photos_dark() = bubbles("i1", "i4", true)

    /** Video, voice notes (transcript toggle, the AI's cart line), a document. */
    @Test fun bubbles_videoAudioDocument() = bubbles("v1", "d1", false)
    @Test fun bubbles_videoAudioDocument_dark() = bubbles("v1", "d1", true)

    /** Lost media, an unsupported row, a comment run under its post card, our threaded public reply. */
    @Test fun bubbles_fallbacksAndComments() = bubbles("x1", "k3", false)
    @Test fun bubbles_fallbacksAndComments_dark() = bubbles("x1", "k3", true)

    @Test fun bubbles_privateReply_smallPhoneLargeText() {
        paparazzi.unsafeUpdateConfig(deviceConfig = DeviceConfig.NEXUS_5.copy(fontScale = 2f))
        val reply = PrivateReply(
            commentId = "k1", text = "Here is the product link.", status = "accepted",
            translation = null, messengerConversationId = "c1", threadUrl = null,
            pageInboxUrl = "https://business.facebook.com/latest/inbox",
        )
        paparazzi.snapshot {
            AppFrame(dark = true) {
                Box(Modifier.width(224.dp)) {
                    PrivateCommentReplyCard(reply, onOpenThread = {})
                }
            }
        }
    }

    /** A note, reply quotes (text and photo). */
    @Test fun bubbles_noteAndQuotes() = bubbles("n1", "m7", false)
    @Test fun bubbles_noteAndQuotes_dark() = bubbles("n1", "m7", true)

    @Test fun thread_windowHumanAgent() = screen {
        on("GET", "/admin/conversations/[^/]+/window", body = InboxFixtures.windowHumanAgent())
    }.settle().apply { vm.select("c1") }.snap()

    @Test fun thread_windowClosed() = screen {
        on("GET", "/admin/conversations/[^/]+/window", body = InboxFixtures.windowClosed())
    }.settle().apply { vm.select("c1"); vm.setReplyText("Are you still there?") }.snap()

    /** An AI thread (no composer — the web shows none until someone takes it). */
    @Test fun thread_aiMode() = screen().settle().apply { vm.select("c2") }.snap()

    @Test fun thread_loadError() = screen {
        on("GET", "/admin/conversations/[^/]+/messages", code = 500, body = """{"detail":"boom"}""")
    }.settle().apply { vm.select("c2") }.snap()

    @Test fun thread_empty() = screen {
        on("GET", "/admin/conversations/[^/]+/messages", body = "[]")
    }.settle().apply { vm.select("c3") }.snap()

    @Test fun thread_webVisitor() = screen {
        on("GET", "/admin/conversations/[^/]+/messages", body = """[{"id":"w1","type":"message","direction":"inbound","sender":"user","text":"Do you ship to Kampala?","created_at":"${Fixtures.ago(20)}"},
          {"id":"w2","type":"message","direction":"outbound","sender":"ai","text":"Yes! We ship across East Africa — Kampala takes 3–5 days.","created_at":"${Fixtures.ago(19)}"}]""")
    }.settle().apply { vm.select("c7") }.snap()

    /** Inviting a web-chat visitor: the phone field starts EMPTY — never the hash's digits. */
    @Test fun dialog_invite_webVisitor() = screen().settle().apply { vm.select("c7") }.let { s ->
        s.snap { InviteDialog(s.dash, s.vm, s.vm.activeConv()!!, inviteTarget(s.vm.thread.value.reach, "c7")) {} }
    }

    /**
     * Round 3: a Messenger thread exactly as the server sends it — a null
     * wa_id (the PSID is the key), "+00:00" microsecond timestamps, a French
     * customer with the gray English line under a dashed rule, a human reply
     * quoting them, a note and a comment.
     */
    @Test fun thread_messenger_realContract() = screen {
        on("GET", "/admin/conversations", body = InboxFixtures.Contract.page(InboxFixtures.Contract.peterWa, InboxFixtures.Contract.maryMsgr.replace("\"intercept_mode\":\"ai\"", "\"intercept_mode\":\"human\"").replace("\"assigned_agent_id\":null", "\"assigned_agent_id\":\"${Fixtures.ME_ID}\""), InboxFixtures.Contract.peterFb))
        on("GET", "/admin/conversations/[^/]+/messages", body = InboxFixtures.Contract.thread())
        on("GET", "/admin/conversations/[^/]+/window", body = InboxFixtures.windowHumanAgent())
    }.settle().apply { vm.select("k2") }.snap()

    @Test fun thread_messenger_realContract_dark() = screen {
        on("GET", "/admin/conversations", body = InboxFixtures.Contract.page(InboxFixtures.Contract.peterWa, InboxFixtures.Contract.maryMsgr, InboxFixtures.Contract.peterFb))
        on("GET", "/admin/conversations/[^/]+/messages", body = InboxFixtures.Contract.thread())
    }.settle().apply { vm.select("k2") }.snap(dark = true)

    /** The invite, from the thread menu, to the phone captured on a Messenger customer's profile. */
    @Test fun dialog_invite_profilePhone() = screen().settle().apply { vm.select("c2") }.let { s ->
        s.snap { InviteDialog(s.dash, s.vm, s.vm.activeConv()!!, "+250 788 123 456") {} }
    }

    @Test fun dialog_note_dark() = screen().settle().apply { vm.select("c1") }.snap(dark = true) {
        NoteDialog("Repeat buyer — offer free delivery to Nyeri", {}, {}) {}
    }

    /** An admin on a paused thread: Resume (amber primary), Transfer, Note, Clear as the web's Btn variants. */
    @Test fun thread_paused_tablet() {
        paparazzi.unsafeUpdateConfig(deviceConfig = tabletPortrait)
        screen().settle(6).apply { vm.select("c3") }.snap()
    }

    /** A regular agent on a thread Grace holds: the lock badge and banner, no composer. */
    @Test fun thread_lockedByAnotherAgent() = persona(InboxPersonaFixtures.Persona.Agent).settle().apply { vm.select("c6") }.snap()

    // ═══════════════ Personas (round 6: permissions and roles) ═══════════════

    private fun persona(p: InboxPersonaFixtures.Persona) = screen(role = p.role, superuser = p.superuser) { InboxPersonaFixtures.install(this, p) }

    /** An admin on Grace's thread: locked like everyone but the super admin (note and clear only). */
    @Test fun persona_admin_heldByAnotherAgent() = persona(InboxPersonaFixtures.Persona.Admin).settle().apply { vm.select("c6") }.snap()
    /** Only the super admin may take over a chat someone else holds (owner, 2026-11-04). */
    @Test fun persona_superuser_heldByAnotherAgent_canTakeOver() = persona(InboxPersonaFixtures.Persona.Superuser).settle().apply { vm.select("c6") }.snap()

    /** Readonly on an AI thread: no Intercept, no Pause, no Transfer, no note — the thread reads only. */
    @Test fun persona_readonly_aiThread() = persona(InboxPersonaFixtures.Persona.Readonly).settle().apply { vm.select("c2") }.snap()

    @Test fun persona_readonly_heldByAnotherAgent_dark() =
        persona(InboxPersonaFixtures.Persona.Readonly).settle().apply { vm.select("c6") }.snap(dark = true)

    /**
     * A custom role without reply / intercept permissions on the agent enum:
     * the web gates on the role, so Intercept and the rest are all there.
     */
    @Test fun persona_customRoleWithoutReply_aiThread() = persona(InboxPersonaFixtures.Persona.Viewer).settle().apply { vm.select("c2") }.snap()

    /**
     * Readonly on a tablet, on a thread they still hold (demoted after taking
     * it): the web keys Release and the reply box on ownership alone, so both
     * stay; no Pause / Transfer / note / Clear. The call shortcut and the whole
     * editable customer panel are there, as on the web.
     */
    @Test fun persona_readonly_ownThread_tablet_customerPanel() {
        paparazzi.unsafeUpdateConfig(deviceConfig = DeviceConfig.PIXEL_C)
        screen(role = "readonly", superuser = false) {
            InboxPersonaFixtures.install(this, InboxPersonaFixtures.Persona.Readonly)
            ke.co.bethanyhouse.neema.testing.fixtures.CustomerFixtures.install(this)
        }.settle(6).apply { vm.select("c1") }.snap()
    }

    // ═══════════════ The composer ═══════════════

    @Test fun composer_draftPill() = screen {
        on("GET", "/admin/conversations/[^/]+/latest-draft", body = """{"draft":"Hello Father 🙏 Yes — Nyeri by Friday works."}""")
    }.settle().apply { vm.select("c1") }.snap()

    @Test fun composer_draftExpanded() = screen().settle().apply { vm.select("c1"); vm.generateDraft() }.snap()

    @Test fun composer_draftEditing() = screen().settle().apply { vm.select("c1"); vm.generateDraft(); vm.toggleDraftEditing() }.snap()

    @Test fun composer_quoteAndTranslation() = screen {
        on("GET", "/admin/conversations/[^/]+/messages", body = """[{"id":"t1","type":"message","direction":"inbound","sender":"user","text":"Mnaweza kufikisha Nyeri Ijumaa?","created_at":"${Fixtures.ago(3)}","translation":"Can you deliver to Nyeri on Friday?","translated_from":"sw"}]""")
    }.settle().apply {
        vm.select("c1")
        vm.beginReplyTo(vm.thread.value.messages["c1"]!!.first())
        vm.setReplyText("Yes, we will deliver on Friday.")
        sched.advanceTimeBy(701); sched.runCurrent()
    }.snap()

    @Test fun composer_attachments() = screen().settle().apply {
        vm.select("c1")
        // What the pickers hand back: names and types come from the URIs here.
        vm.addMedia(listOf("photo1.jpg", "Measurements.pdf", "fit.mp4").map { Uri.parse("content://media/$it") })
        val end = AppClock.now() + 3000
        while (vm.composer.value.media.size < 3 && AppClock.now() < end) Thread.sleep(5)
        vm.setMediaCaption(vm.composer.value.media.first().id, "The black one, 16 inch")
    }.snap()

    // ═══════════════ Dialogs ═══════════════

    @Test fun dialog_transfer() = screen().settle().apply { vm.select("c1") }.let { s ->
        s.snap { TransferDialog(s.dash, s.vm.activeConv(), false, { _, _ -> }) {} }
    }

    @Test fun dialog_note() = screen().settle().apply { vm.select("c1") }.snap {
        NoteDialog("Repeat buyer — offer free delivery to Nyeri", {}, {}) {}
    }

    @Test fun dialog_clearHistory() = screen().settle().apply { vm.select("c1"); vm.showClear(true) }.snap()

    @Test fun dialog_askNeema() = screen().settle().apply { vm.select("c1") }.let { s ->
        s.snap { AskNeemaDialog(s.vm, "What were his sizes?", "Collar 16 inch, chest 42 — from his order BH-1042 in March.") {} }
    }

    @Test fun dialog_answerViaNeema() = screen().settle().apply { vm.select("c2") }.let { s ->
        s.snap { AnswerViaNeemaDialog(s.vm, "", "Neema sent: “Yes, Reverend — the purple cassock is KES 12,500 and ready in 5 days 🙏”") {} }
    }

    @Test fun dialog_answerViaNeema_dark() = screen().settle().apply { vm.select("c2") }.let { s ->
        s.snap(dark = true) { AnswerViaNeemaDialog(s.vm, "", "Outside the messaging window — reply yourself when they next write.") {} }
    }

    // ═══════════════ Tablet ═══════════════

    @Test fun tablet_twoPane() {
        paparazzi.unsafeUpdateConfig(deviceConfig = tabletPortrait)
        screen().settle(6).apply { vm.select("c1") }.snap()
    }

    @Test fun tablet_landscape_sidePanes() {
        paparazzi.unsafeUpdateConfig(deviceConfig = DeviceConfig.PIXEL_C)
        screen().settle(6).apply { vm.select("c1"); vm.setActivityOpen(true) }.snap()
    }

    @Test fun tablet_twoPane_dark_bulkSelect() {
        paparazzi.unsafeUpdateConfig(deviceConfig = tabletPortrait)
        screen().settle(6).apply { vm.select("c2"); vm.enterSelect("p1"); vm.toggleRow("c6") }.snap(dark = true)
    }

    // ═══════════════ Live (round 4) ═══════════════

    /** Page two is empty, so the list's auto "load more" doesn't re-serve page one's rows over the live ones. */
    private val lastPage: FakeNeema.() -> Unit = {
        on("GET", "/admin/conversations") { r, _ ->
            200 to if (r.url.queryParameter("cursor") != null) """{"items":[],"next_cursor":null}""" else InboxFixtures.page
        }
    }

    @Suppress("UNCHECKED_CAST")
    private fun Screen.frame(json: String): Screen {
        val f = ke.co.bethanyhouse.neema.core.ws.LiveSocket::class.java.getDeclaredField("_events").apply { isAccessible = true }
        (f.get(dash.container.socket) as kotlinx.coroutines.flow.MutableSharedFlow<kotlinx.serialization.json.JsonObject>)
            .tryEmit(kotlinx.serialization.json.Json.parseToJsonElement(json) as kotlinx.serialization.json.JsonObject)
        sched.runCurrent()
        return this
    }

    /**
     * Frames as they land, before any refetch: a web-chat line (the older
     * `message` frame) lifts the visitor to the top with its badge, Grace
     * picks up Mary on another device (the row's mode flips, the lock shows),
     * and the open thread paints a customer line, the Tier-2 agent's reply and
     * a draft pill live.
     */
    @Test fun live_framesMoveRowsAndPaintTheThread_tablet() {
        paparazzi.unsafeUpdateConfig(deviceConfig = tabletPortrait)
        screen(setup = lastPage).settle(6).apply { vm.select("c1") }
            .frame("""{"type":"message","conversationId":"c7","waId":"web_3fa9c1e20b7d4c5a9e11","direction":"inbound","text":"Hello — is the Kampala delivery free?"}""")
            .frame("""{"type":"intercept_changed","conversationId":"c2","mode":"human","assignedAgentId":"${Fixtures.AGENT2_ID}","assignedAgentName":"Grace Wanjiru","eventKind":"intercept","eventAgentName":"Grace Wanjiru"}""")
            .frame("""{"type":"new_message","conversationId":"c1","sender":"user","text":"Also a purple stole, please"}""")
            .frame("""{"type":"message","conversationId":"c1","direction":"outbound","text":"Noted, Father — adding a purple stole 🙏"}""")
            .frame("""{"type":"ai_draft_ready","conversationId":"c1","draft":"The stole is KES 4,800 — shall I add it to the order?"}""")
            .snap()
    }

    @Test fun live_framesMoveRowsAndPaintTheThread_phone_dark() {
        screen(setup = lastPage).settle(6)
            .frame("""{"type":"new_message","conversationId":"c4","sender":"user","text":"Do you have albs in size L too?"}""")
            .frame("""{"type":"message","conversationId":"c7","direction":"inbound","text":"Hello — is the Kampala delivery free?"}""")
            .frame("""{"type":"intercept_changed","conversationId":"c2","mode":"human","assignedAgentId":"${Fixtures.AGENT2_ID}","assignedAgentName":"Grace Wanjiru","eventKind":"intercept"}""")
            .snap(dark = true)
    }
}
