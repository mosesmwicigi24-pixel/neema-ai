package ke.co.bethanyhouse.neema.feature.conversations.customer

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import ke.co.bethanyhouse.neema.app.DashboardViewModel
import ke.co.bethanyhouse.neema.core.model.Conversation
import ke.co.bethanyhouse.neema.core.model.PaymentEvidence
import ke.co.bethanyhouse.neema.core.model.PaymentReviewPage
import ke.co.bethanyhouse.neema.core.perm.Perms
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch

/**
 * Port of SunriseInbox.tsx `usePayments`: the read-only Hub payment evidence
 * the review desk, the thread's payment strip and the Activity ledger share.
 *
 * Only a viewer who may see conversations AND orders reads it (the web's
 * `canSeePayments`); the data is scoped to that agent and dropped the moment
 * the access or the agent changes, so a stale approval is never shown to
 * someone else. It polls only while something on screen shows it and the app
 * is in the foreground: every 30 s while the desk is open (verify=true, the
 * server checks the Hub), every 180 s otherwise. Older Hub pages are read only
 * when staff ask ([moreOrders]) — a poll never crawls the whole Hub.
 */
class PaymentsViewModel(private val dash: DashboardViewModel) : ViewModel() {

    private data class Page(
        val agent: String,
        val items: List<PaymentEvidence>,
        val incomplete: Boolean,
        val unchecked: Int?,
        val before: Long?,
        val error: Boolean = false,
        val loading: Boolean = false,
    )

    private val page = MutableStateFlow<Page?>(null)
    private val watchers = MutableStateFlow(0)
    private val deskWatchers = MutableStateFlow(0)
    private var sequence = 0
    @Volatile private var busy = false

    /** The agent who may read payments now — null without both permissions. */
    val viewer: StateFlow<String?> = combine(dash.access, dash.session) { a, s ->
        if (a.can(Perms.VIEW_CONVERSATIONS) && a.can(Perms.VIEW_ORDERS)) s?.agentId else null
    }.stateIn(viewModelScope, SharingStarted.Eagerly, null)

    val state: StateFlow<Payments> = combine(page, viewer) { p, v ->
        derive(p?.takeIf { v != null && it.agent == v }, v != null)
    }.stateIn(viewModelScope, SharingStarted.Eagerly, derive(null, false))

    init {
        viewModelScope.launch {
            @OptIn(ExperimentalCoroutinesApi::class)
            combine(viewer, watchers.map { it > 0 }.distinctUntilChanged(), deskWatchers.map { it > 0 }.distinctUntilChanged(), dash.foreground) { v, watched, desk, fg ->
                Triple(v, watched && fg, desk)
            }.distinctUntilChanged().collectLatest { (agent, live, desk) ->
                if (agent == null) { sequence++; page.value = null; return@collectLatest }
                if (!live) return@collectLatest
                while (true) {
                    if (!busy) read(agent, desk, null)
                    delay(if (desk) 30_000 else 180_000)
                }
            }
        }
    }

    /** Something showing payments came on screen; [desk] = the review desk itself. */
    fun onShown(desk: Boolean = false) { watchers.value++; if (desk) deskWatchers.value++ }
    fun onHidden(desk: Boolean = false) { watchers.value--; if (desk) deskWatchers.value-- }

    /** Re-read the first page now (Retry / Refresh). */
    fun refresh() {
        val agent = viewer.value ?: return
        viewModelScope.launch { read(agent, deskWatchers.value > 0, null) }
    }

    /** Staff asked for the next older page of Hub orders. */
    fun moreOrders() {
        val current = page.value ?: return
        if (current.before == null || current.loading || current.agent != viewer.value) return
        viewModelScope.launch { read(current.agent, deskWatchers.value > 0, current) }
    }

    private suspend fun read(agent: String, verify: Boolean, previous: Page?) {
        val request = ++sequence
        busy = true
        page.value = page.value?.copy(loading = true)
        try {
            val got: PaymentReviewPage = dash.api.conversations.paymentReview(verify, previous?.before)
            if (request != sequence) return
            page.value = Page(
                agent = agent, items = (previous?.items ?: emptyList()) + got.items, before = got.before,
                unchecked = got.unchecked, incomplete = got.incomplete || previous?.incomplete == true,
            )
        } catch (e: CancellationException) {
            if (request == sequence) page.value = page.value?.copy(loading = false)
            throw e
        } catch (_: Exception) {
            // Do not display a stale approval after a failure or an access change.
            if (request == sequence) page.value = Page(agent, emptyList(), incomplete = true, unchecked = null, before = null, error = true)
        } finally {
            if (request == sequence) busy = false
        }
    }

    private fun derive(p: Page?, allowed: Boolean): Payments {
        val items = p?.items ?: emptyList()
        val lists = splitEvidence(items.filter { !it.order.isNullOrEmpty() || !it.quote.isNullOrBlank() })
        return Payments(
            allowed = allowed, pending = lists.pending, paid = lists.paid, closed = items.filter(::closedReport),
            incomplete = p?.incomplete ?: true, loading = p == null || p.loading, unchecked = p?.unchecked,
            error = p?.error == true, more = p?.before != null,
        )
    }
}

/** What `usePayments` returns. */
data class Payments(
    /** The viewer may see payment evidence at all (`canSeePayments`). */
    val allowed: Boolean,
    val pending: List<PaymentEvidence>,
    val paid: List<PaymentEvidence>,
    val closed: List<PaymentEvidence>,
    val incomplete: Boolean,
    val loading: Boolean,
    val unchecked: Int?,
    val error: Boolean,
    /** An older Hub page is still unread. */
    val more: Boolean,
) {
    val lists: EvidenceLists get() = EvidenceLists(pending, paid)

    /** The thread strip / Activity: this chat's reports and confirmed orders (none on error or without access). */
    fun forThread(conv: Conversation): List<PaymentEvidence> =
        if (!allowed || error) emptyList() else threadEvidence(lists, conv.id, conv.personId)

    /** The list may be missing records: still loading, unverified, or older pages unread. */
    val partial: Boolean get() = incomplete || more || loading

    /** The inbox tabs' counts (customers, not rows); null while unknown, as on the web. */
    val pendingCount: Int? get() = if (error || loading || more || incomplete) null else pending.map { it.person }.toSet().size
    val paidCount: Int? get() = if (incomplete || loading) null else paid.map { it.person }.toSet().size
}
