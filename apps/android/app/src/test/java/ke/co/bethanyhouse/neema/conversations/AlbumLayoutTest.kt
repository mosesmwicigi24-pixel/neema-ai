package ke.co.bethanyhouse.neema.conversations

import ke.co.bethanyhouse.neema.feature.conversations.ALBUM_MAX_TILES
import ke.co.bethanyhouse.neema.feature.conversations.AlbumLayoutSpec
import ke.co.bethanyhouse.neema.feature.conversations.albumLayout
import ke.co.bethanyhouse.neema.feature.conversations.albumStep
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The inbox collage (owner, 2026-12-04) — apps/web/tests/albumLayout.test.mjs:
 * every photo keeps a tile of its own, the tiles never overlap, and the grid
 * is always filled edge to edge.
 */
class AlbumLayoutTest {
    /** Independent of the layout's own arithmetic: paint each tile onto a grid. */
    private fun paint(l: AlbumLayoutSpec): List<List<Int?>> {
        val grid = List(l.rows) { arrayOfNulls<Int>(2) }
        for (c in l.cells) {
            for (r in c.rowFrom until c.rowFrom + c.rowSpan) {
                val cols = if (c.column == 0) listOf(0, 1) else listOf(c.column - 1)
                for (col in cols) {
                    assertNull("tile ${c.index} overlaps another", grid[r - 1][col])
                    grid[r - 1][col] = c.index
                }
            }
        }
        return grid.map { it.toList() }
    }

    private fun rows(vararg r: Pair<Int, Int>) = r.map { listOf(it.first, it.second) }

    @Test fun twoPhotosAreAPairOfTallTiles() =
        assertEquals(rows(0 to 1, 0 to 1, 0 to 1, 0 to 1), paint(albumLayout(2)))

    @Test fun threePhotosAreOneTallAndTwoStacked() =
        assertEquals(rows(0 to 1, 0 to 1, 0 to 2, 0 to 2), paint(albumLayout(3)))

    @Test fun fourPhotosAreAStaggeredMosaic() =
        assertEquals(rows(0 to 1, 0 to 1, 2 to 1, 2 to 3, 2 to 3), paint(albumLayout(4)))

    @Test fun moreThanFourKeepTheMosaicAndCountTheRest() {
        for (n in listOf(5, 6, 9, 30)) {
            val l = albumLayout(n)
            assertEquals(paint(albumLayout(4)), paint(l))
            assertEquals(n - ALBUM_MAX_TILES, l.extra)
        }
        assertEquals(0, albumLayout(4).extra)
    }

    @Test fun everyLayoutFillsItsGridAndEachTileIsOnePhoto() {
        for (n in 2..12) {
            val l = albumLayout(n)
            assertTrue("gap in the $n-photo layout", paint(l).flatten().all { it != null })
            assertEquals((0 until minOf(n, ALBUM_MAX_TILES)).toList(), l.cells.map { it.index })
        }
    }

    @Test fun nothingToShowIsAnEmptyLayout() {
        for (n in listOf(0, -3)) assertEquals(AlbumLayoutSpec(emptyList(), 0, 0), albumLayout(n))
    }

    @Test fun nextAndPreviousGoRound() {
        assertEquals(1, albumStep(0, 4, 1))
        assertEquals(0, albumStep(3, 4, 1))
        assertEquals(3, albumStep(0, 4, -1))
        assertEquals(0, albumStep(0, 0, 1))
    }
}
