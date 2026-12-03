// The inbox collage (owner, 2026-12-04): every photo keeps a tile of its own,
// the tiles never overlap, and the grid is always filled edge to edge.
// Run: node --test apps/web/tests/
import { test } from "node:test";
import assert from "node:assert/strict";
import { albumLayout, albumStep, ALBUM_MAX_TILES } from "../src/lib/albumLayout.ts";

// Independent of the layout's own arithmetic: paint each tile onto a grid.
function paint(layout) {
    const grid = Array.from({ length: layout.rows }, () => [null, null]);
    for (const c of layout.cells) {
        const [from, span] = c.row.split(" / span ").map(Number);
        for (let r = from; r < from + span; r++) {
            assert.equal(grid[r - 1][Number(c.column) - 1], null, `tile ${c.index} overlaps another`);
            grid[r - 1][Number(c.column) - 1] = c.index;
        }
    }
    return grid;
}

test("two photos are a pair of tall tiles side by side", () => {
    assert.deepEqual(paint(albumLayout(2)), [[0, 1], [0, 1], [0, 1], [0, 1]]);
});

test("three photos are one tall tile on the left and two stacked on the right", () => {
    assert.deepEqual(paint(albumLayout(3)), [[0, 1], [0, 1], [0, 2], [0, 2]]);
});

test("four photos are a staggered mosaic", () => {
    assert.deepEqual(paint(albumLayout(4)), [[0, 1], [0, 1], [2, 1], [2, 3], [2, 3]]);
});

test("more than four keep the mosaic and count the rest on the last tile", () => {
    for (const n of [5, 6, 9, 30]) {
        const l = albumLayout(n);
        assert.deepEqual(paint(l), paint(albumLayout(4)));
        assert.equal(l.extra, n - ALBUM_MAX_TILES);
    }
    assert.equal(albumLayout(4).extra, 0);
});

test("every layout fills its grid with no gap, and each tile is one photo", () => {
    for (let n = 2; n <= 12; n++) {
        const l = albumLayout(n);
        assert.ok(paint(l).flat().every((v) => v !== null), `gap in the ${n}-photo layout`);
        assert.deepEqual(l.cells.map((c) => c.index), [...Array(Math.min(n, ALBUM_MAX_TILES)).keys()]);
    }
});

test("nothing to show is an empty layout, never a crash", () => {
    for (const n of [0, -3, NaN]) assert.deepEqual(albumLayout(n), { cells: [], rows: 0, extra: 0 });
});

test("next and previous go round the set", () => {
    assert.equal(albumStep(0, 4, 1), 1);
    assert.equal(albumStep(3, 4, 1), 0);
    assert.equal(albumStep(0, 4, -1), 3);
    assert.equal(albumStep(0, 0, 1), 0);
});
