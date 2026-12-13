package ke.co.bethanyhouse.neema.feature.conversations

// How a run of photos is laid out as ONE collage in the inbox — a port of
// apps/web/src/lib/albumLayout.ts (owner, 2026-12-04, from three sample
// collages). The photos stay separate images: every tile opens its own photo.
//
//   2 photos   a pair of tall tiles, side by side
//   3 photos   one tall tile on the left, two stacked on the right
//   4 photos   a staggered mosaic: short + tall on the left column,
//              tall + short on the right
//   5 or more  the 4-photo mosaic; the last tile carries "+N" for the rest
//
// The grid is two columns; rows are equal units of ALBUM_ROW_DP.

/**
 * One tile. [column] is 1 or 2, or 0 for a tile spanning both columns (a lone
 * photo); [rowFrom] is 1-based and the tile covers [rowSpan] rows from there.
 */
internal data class AlbumCell(val index: Int, val column: Int, val rowFrom: Int, val rowSpan: Int)

internal data class AlbumLayoutSpec(
    val cells: List<AlbumCell>,
    /** Rows in the grid (each ALBUM_ROW_DP tall). */
    val rows: Int,
    /** Photos not given a tile of their own; shown as "+N" on the last tile. */
    val extra: Int,
)

internal const val ALBUM_ROW_DP = 56
internal const val ALBUM_MAX_TILES = 4

internal fun albumLayout(count: Int): AlbumLayoutSpec {
    val n = maxOf(0, count)
    if (n == 0) return AlbumLayoutSpec(emptyList(), 0, 0)
    // One photo is not an album; if asked, it simply fills the frame.
    if (n == 1) return AlbumLayoutSpec(listOf(AlbumCell(0, 0, 1, 4)), 4, 0)
    if (n == 2) return AlbumLayoutSpec(listOf(AlbumCell(0, 1, 1, 4), AlbumCell(1, 2, 1, 4)), 4, 0)
    if (n == 3) return AlbumLayoutSpec(listOf(AlbumCell(0, 1, 1, 4), AlbumCell(1, 2, 1, 2), AlbumCell(2, 2, 3, 2)), 4, 0)
    return AlbumLayoutSpec(
        listOf(AlbumCell(0, 1, 1, 2), AlbumCell(1, 2, 1, 3), AlbumCell(2, 1, 3, 3), AlbumCell(3, 2, 4, 2)),
        rows = 5,
        extra = n - ALBUM_MAX_TILES,
    )
}

/** The photo after (or before) this one in the viewer; it goes round. */
internal fun albumStep(current: Int, count: Int, by: Int): Int {
    if (count <= 0) return 0
    return ((current + by) % count + count) % count
}
