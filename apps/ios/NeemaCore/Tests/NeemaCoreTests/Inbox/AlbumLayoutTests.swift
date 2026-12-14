import XCTest
@testable import NeemaCore

/// The inbox collage (owner, 2026-12-04) — apps/web/tests/albumLayout.test.mjs: every photo keeps a
/// tile of its own, the tiles never overlap, and the grid is always filled edge to edge.
final class AlbumLayoutTests: XCTestCase {
    /// Independent of the layout's own arithmetic: paint each tile onto a grid.
    private func paint(_ l: AlbumLayoutSpec, file: StaticString = #filePath, line: UInt = #line) -> [[Int?]] {
        var grid = Array(repeating: [Int?](repeating: nil, count: 2), count: l.rows)
        for c in l.cells {
            for r in c.rowFrom..<(c.rowFrom + c.rowSpan) {
                for col in (c.column == 0 ? [0, 1] : [c.column - 1]) {
                    XCTAssertNil(grid[r - 1][col], "tile \(c.index) overlaps another", file: file, line: line)
                    grid[r - 1][col] = c.index
                }
            }
        }
        return grid
    }

    func testTwoPhotosAreAPairOfTallTiles() {
        XCTAssertEqual(paint(Album.layout(2)), [[0, 1], [0, 1], [0, 1], [0, 1]])
    }

    func testThreePhotosAreOneTallAndTwoStacked() {
        XCTAssertEqual(paint(Album.layout(3)), [[0, 1], [0, 1], [0, 2], [0, 2]])
    }

    func testFourPhotosAreAStaggeredMosaic() {
        XCTAssertEqual(paint(Album.layout(4)), [[0, 1], [0, 1], [2, 1], [2, 3], [2, 3]])
    }

    func testMoreThanFourKeepTheMosaicAndCountTheRest() {
        for n in [5, 6, 9, 30] {
            let l = Album.layout(n)
            XCTAssertEqual(paint(l), paint(Album.layout(4)))
            XCTAssertEqual(l.extra, n - Album.maxTiles)
        }
        XCTAssertEqual(Album.layout(4).extra, 0)
    }

    func testEveryLayoutFillsItsGridAndEachTileIsOnePhoto() {
        for n in 2...12 {
            let l = Album.layout(n)
            XCTAssertTrue(paint(l).flatMap { $0 }.allSatisfy { $0 != nil }, "gap in the \(n)-photo layout")
            XCTAssertEqual(l.cells.map(\.index), Array(0..<min(n, Album.maxTiles)))
        }
    }

    func testNothingToShowIsAnEmptyLayout() {
        for n in [0, -3] { XCTAssertEqual(Album.layout(n), AlbumLayoutSpec(cells: [], rows: 0, extra: 0)) }
    }

    func testNextAndPreviousGoRound() {
        XCTAssertEqual(Album.step(0, count: 4, by: 1), 1)
        XCTAssertEqual(Album.step(3, count: 4, by: 1), 0)
        XCTAssertEqual(Album.step(0, count: 4, by: -1), 3)
        XCTAssertEqual(Album.step(0, count: 0, by: 1), 0)
    }
}
