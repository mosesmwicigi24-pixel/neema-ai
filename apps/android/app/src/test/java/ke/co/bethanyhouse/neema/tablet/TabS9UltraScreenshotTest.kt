package ke.co.bethanyhouse.neema.tablet

import app.cash.paparazzi.Paparazzi
import ke.co.bethanyhouse.neema.app.DashboardShell
import ke.co.bethanyhouse.neema.app.ShellShots
import ke.co.bethanyhouse.neema.app.ViewId
import ke.co.bethanyhouse.neema.feature.conversations.customer.CustomerViewModel
import ke.co.bethanyhouse.neema.testing.AppFrame
import ke.co.bethanyhouse.neema.testing.DeviceMatrix
import ke.co.bethanyhouse.neema.testing.FakeNeema
import ke.co.bethanyhouse.neema.testing.Fixtures
import ke.co.bethanyhouse.neema.testing.fixtures.CustomerFixtures
import ke.co.bethanyhouse.neema.testing.TestDevice
import ke.co.bethanyhouse.neema.testing.snapshotOn
import androidx.lifecycle.viewmodel.initializer
import org.junit.Rule
import org.junit.Test

/**
 * The Samsung Galaxy Tab S9 Ultra: every major view on every window the
 * tablet gives the app — full screen both ways (two zoom levels), split
 * screen ½ / ⅓ / ⅔, upright split and the pop-up window.
 */
class TabS9UltraScreenshotTest {
    @get:Rule
    val paparazzi = Paparazzi(deviceConfig = DeviceMatrix.TAB_S9U.config, showSystemUi = false, maxPercentDifference = 0.1)

    @get:Rule
    val main = ke.co.bethanyhouse.neema.testing.MainDispatcherRule()

    private class Owner : androidx.lifecycle.ViewModelStoreOwner { override val viewModelStore = androidx.lifecycle.ViewModelStore() }

    /** The instance the screen's `viewModel { }` will find in this store. */
    private inline fun <reified T : androidx.lifecycle.ViewModel> Owner.vm(key: String? = null, crossinline make: () -> T): T {
        val provider = androidx.lifecycle.ViewModelProvider.create(this, androidx.lifecycle.viewmodel.viewModelFactory { initializer { make() } })
        return if (key == null) provider[T::class] else provider[key, T::class]
    }

    private fun on(view: ViewId, devices: List<TestDevice> = DeviceMatrix.tabS9Ultra) = devices.forEach { d ->
        // These views print clock times ("11:20"): start each at the pinned moment, not
        // however far into the run this test happens to be, so the goldens hold still.
        ke.co.bethanyhouse.neema.core.util.AppClock.pinTo(java.time.Instant.parse(PIN))
        val fake = FakeNeema.withFixtures()
        if (view == ViewId.Conversations) {
            // This matrix checks the settled layout. Use a read thread and an already
            // expired photo so the capture cannot race the unread badge or Coil's onError.
            fun String.withReadThread() = replaceFirst("\"unread\":2", "\"unread\":0")
            fake.on("GET", "/admin/conversations") { request, _ ->
                val body = if (request.url.queryParameter("limit") != null) Fixtures.conversationPage
                    else Fixtures.inbox.joinToString(",", "[", "]")
                200 to body.withReadThread()
            }
            fake.on("GET", "/admin/conversations/c1", body = Fixtures.conversations.first().withReadThread())
            // The Inbox-specific screenshots exercise the loaded activity tabs. Keep
            // this shell capture independent of when its background activity read finishes.
            fake.hang("GET", "/admin/conversations/c1/activity")
            fake.on(
                "GET", "/admin/conversations/c1/messages",
                body = Fixtures.messages.replace(",\"media_url\":\"https://neema.test/media/collar.jpg\"", ""),
            )
            fake.on("GET", "/admin/customers/${CustomerFixtures.PETER}", body = CustomerFixtures.peter)
            fake.on("GET", "/admin/calls", body = "[]")
        }
        if (view == ViewId.Calls) {
            // The original shell snapshots show the recording loading. The
            // dedicated Calls tests cover playback and every transcript state.
            fake.hang("GET", "/admin/calls/[^/]+/transcript")
        }
        val dash = ShellShots.live(paparazzi.context, d.dark, fake = fake)
        dash.navigate(view)
        // The view's ViewModel is built (and, test I/O being synchronous, loaded) before the
        // first frame — the same instance the screen's viewModel { } finds — so the shot never
        // races the list arriving (the inbox's auto-open of the first chat included).
        val owner = Owner()
        when (view) {
            ViewId.Conversations -> {
                val inbox = owner.vm {
                    ke.co.bethanyhouse.neema.feature.conversations.ConversationsViewModel(dash)
                }
                val first = checkNotNull(inbox.rows.value.firstOrNull()) { "inbox rows not ready before the first frame" }
                inbox.select(first.rep.id, openThread = false)
                val active = checkNotNull(inbox.activeConv())
                // The docked profile normally starts its calls fetch on its first frame.
                // Render with that fetch already settled, as we do for the inbox list.
                val customer = owner.vm("customer:${active.id}") { CustomerViewModel(dash, active) }
                customer.loadCalls()
                checkNotNull(customer.recentCalls.value) { "customer calls not ready before the first frame" }
            }
            ViewId.Calls -> owner.vm { ke.co.bethanyhouse.neema.feature.calls.CallsViewModel(dash) }
            else -> Unit
        }
        paparazzi.snapshotOn(d) {
            AppFrame(d.dark) {
                // Inside AppFrame, which provides a fresh store of its own.
                androidx.compose.runtime.CompositionLocalProvider(androidx.lifecycle.viewmodel.compose.LocalViewModelStoreOwner provides owner) {
                    DashboardShell(dash, d.widthClass)
                }
            }
        }
    }

    private companion object { const val PIN = "2026-09-25T09:00:00Z" }

    @Test fun inbox() = on(ViewId.Conversations)
    @Test fun overview() = on(ViewId.Overview)
    @Test fun orders() = on(ViewId.Orders)
    @Test fun calls() = on(ViewId.Calls)
    @Test fun catalog() = on(ViewId.Catalog)
    @Test fun deals() = on(ViewId.Deals)
    @Test fun leads() = on(ViewId.Leads)
    @Test fun reports() = on(ViewId.Reports)
    @Test fun team() = on(ViewId.Agents)
    @Test fun settings() = on(ViewId.Settings)
}
