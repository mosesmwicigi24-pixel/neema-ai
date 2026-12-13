import Foundation

// How a run of photos is laid out as ONE collage in the inbox — a port of
// apps/web/src/lib/albumLayout.ts (Android's AlbumLayout.kt). The photos stay
// separate images: every tile opens its own photo.
//
//   2 photos   a pair of tall tiles, side by side
//   3 photos   one tall tile on the left, two stacked on the right
//   4 photos   a staggered mosaic: short + tall on the left column,
//              tall + short on the right
//   5 or more  the 4-photo mosaic; the last tile carries "+N" for the rest
//
// The grid is two columns; rows are equal units of `Album.rowHeight`.

/// One tile. `column` is 1 or 2, or 0 for a tile spanning both columns (a lone
/// photo); `rowFrom` is 1-based and the tile covers `rowSpan` rows from there.
public struct AlbumTile: Equatable, Hashable, Sendable {
    public let index: Int
    public let column: Int
    public let rowFrom: Int
    public let rowSpan: Int
    public init(index: Int, column: Int, rowFrom: Int, rowSpan: Int) {
        self.index = index; self.column = column; self.rowFrom = rowFrom; self.rowSpan = rowSpan
    }
}

public struct AlbumLayoutSpec: Equatable, Hashable, Sendable {
    public let cells: [AlbumTile]
    /// Rows in the grid (each `Album.rowHeight` tall).
    public let rows: Int
    /// Photos not given a tile of their own; shown as "+N" on the last tile.
    public let extra: Int
    public init(cells: [AlbumTile], rows: Int, extra: Int) { self.cells = cells; self.rows = rows; self.extra = extra }
}

public enum Album {
    public static let rowHeight: Double = 56
    public static let maxTiles = 4

    public static func layout(_ count: Int) -> AlbumLayoutSpec {
        let n = max(0, count)
        if n == 0 { return AlbumLayoutSpec(cells: [], rows: 0, extra: 0) }
        // One photo is not an album; if asked, it simply fills the frame.
        if n == 1 { return AlbumLayoutSpec(cells: [AlbumTile(index: 0, column: 0, rowFrom: 1, rowSpan: 4)], rows: 4, extra: 0) }
        if n == 2 {
            return AlbumLayoutSpec(cells: [AlbumTile(index: 0, column: 1, rowFrom: 1, rowSpan: 4),
                                           AlbumTile(index: 1, column: 2, rowFrom: 1, rowSpan: 4)], rows: 4, extra: 0)
        }
        if n == 3 {
            return AlbumLayoutSpec(cells: [AlbumTile(index: 0, column: 1, rowFrom: 1, rowSpan: 4),
                                           AlbumTile(index: 1, column: 2, rowFrom: 1, rowSpan: 2),
                                           AlbumTile(index: 2, column: 2, rowFrom: 3, rowSpan: 2)], rows: 4, extra: 0)
        }
        return AlbumLayoutSpec(cells: [AlbumTile(index: 0, column: 1, rowFrom: 1, rowSpan: 2),
                                       AlbumTile(index: 1, column: 2, rowFrom: 1, rowSpan: 3),
                                       AlbumTile(index: 2, column: 1, rowFrom: 3, rowSpan: 3),
                                       AlbumTile(index: 3, column: 2, rowFrom: 4, rowSpan: 2)],
                               rows: 5, extra: n - maxTiles)
    }

    /// The photo after (or before) this one in the viewer; it goes round.
    public static func step(_ current: Int, count: Int, by: Int) -> Int {
        if count <= 0 { return 0 }
        return ((current + by) % count + count) % count
    }
}
