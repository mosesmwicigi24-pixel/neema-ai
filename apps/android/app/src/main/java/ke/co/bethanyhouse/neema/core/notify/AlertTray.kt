package ke.co.bethanyhouse.neema.core.notify

/**
 * The staff alert tray's rules (apps/web lib/alertTray.ts), free of Android
 * so they are unit tested on the JVM. [NotificationCenter] keeps the list.
 */
object AlertTray {
    /** The bell keeps the newest 60. */
    const val MAX = 60

    /**
     * When an alert happened: the frame's `ts` in seconds or milliseconds, or
     * an ISO time; never in the future and never missing (arrival time).
     */
    fun alertTime(ts: String?, now: Long): Long {
        val raw = ts?.trim().orEmpty()
        val stamp = raw.toDoubleOrNull()
        val at = when {
            stamp != null && stamp > 0 -> (if (stamp < 1e12) stamp * 1000 else stamp).toLong()
            stamp != null -> 0L
            else -> ke.co.bethanyhouse.neema.core.util.Fmt.millis(raw) ?: 0L
        }
        return if (at in 1..now) at else now
    }

    /** The conversation an alert names, whichever key the frame used. */
    fun conversationOf(conversationId: String?, convId: String?, convIdCamel: String?): String? =
        conversationId?.ifEmpty { null } ?: convId?.ifEmpty { null } ?: convIdCamel?.ifEmpty { null }

    /** Newest first, capped at [MAX]. */
    fun <T> add(items: List<T>, item: T): List<T> = (listOf(item) + items).take(MAX)

    /**
     * Whether a muted tray stays quiet for an alert of [type]: muted until
     * [until] (-1 = until switched back on, 0 = not muted). Calls always ring.
     */
    fun silent(type: String, until: Long, now: Long): Boolean =
        !type.contains("call", ignoreCase = true) && (until == -1L || until > now)
}
