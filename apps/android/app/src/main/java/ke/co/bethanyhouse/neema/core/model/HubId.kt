package ke.co.bethanyhouse.neema.core.model

import kotlinx.serialization.KSerializer
import kotlinx.serialization.descriptors.PrimitiveKind
import kotlinx.serialization.descriptors.PrimitiveSerialDescriptor
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import kotlinx.serialization.json.JsonDecoder
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.longOrNull

/** JavaScript's Number.MAX_SAFE_INTEGER: the web refuses any Hub id beyond it. */
const val MAX_SAFE_INTEGER: Long = 9_007_199_254_740_991L

/**
 * A Hub record id exactly as the web accepts one (lib/inboxEvidence.ts
 * `hubRecordHref`: `Number.isSafeInteger(id) && id >= 1`). A JSON number that is
 * a whole, safe, positive integer reads as itself; anything else — a string
 * ("177", "12/other"), a fraction, 0, a negative, an unsafe integer — reads as
 * null, so it can never become a link.
 */
object HubIdSerializer : KSerializer<Long?> {
    override val descriptor = PrimitiveSerialDescriptor("HubId", PrimitiveKind.LONG)
    override fun deserialize(decoder: Decoder): Long? {
        val el = (decoder as? JsonDecoder)?.decodeJsonElement() ?: return decoder.decodeLong()
        val p = el as? JsonPrimitive ?: return null
        if (p.isString) return null
        val whole = p.longOrNull ?: p.contentOrNull?.toDoubleOrNull()?.takeIf { it % 1.0 == 0.0 && it <= MAX_SAFE_INTEGER }?.toLong()
        return whole?.takeIf { it in 1..MAX_SAFE_INTEGER }
    }
    override fun serialize(encoder: Encoder, value: Long?) {
        if (value == null) encoder.encodeNull() else encoder.encodeLong(value)
    }
}
