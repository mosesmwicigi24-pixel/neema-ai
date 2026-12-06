// How a run of photos is laid out as ONE collage in the inbox (owner,
// 2026-12-04, from three sample collages). The photos stay separate images —
// every tile opens its own photo — so nothing is ever merged into a picture
// the customer's app could not take apart. What WhatsApp, Messenger and
// Instagram draw on the customer's phone is theirs to decide; this is ours.
//
//   2 photos   a pair of tall tiles, side by side
//   3 photos   one tall tile on the left, two stacked on the right
//   4 photos   a staggered mosaic: short + tall on the left column,
//              tall + short on the right
//   5 or more  the 4-photo mosaic; the last tile carries "+N" for the rest
//
// The grid is two columns; rows are equal units of ROW_PX.

export type AlbumCell = {
    /** Index of the photo this tile shows. */
    index: number;
    /** CSS grid-column, e.g. "1" or "2". */
    column: string;
    /** CSS grid-row, e.g. "1 / span 2". */
    row: string;
};

export type AlbumLayout = {
    cells: AlbumCell[];
    /** Rows in the grid (each ROW_PX tall). */
    rows: number;
    /** Photos not given a tile of their own; shown as "+N" on the last tile. */
    extra: number;
};

export const ALBUM_ROW_PX = 56;
export const ALBUM_MAX_TILES = 4;

const cell = (index: number, column: number, from: number, span: number): AlbumCell => ({
    index, column: String(column), row: `${from} / span ${span}`,
});

export function albumLayout(count: number): AlbumLayout {
    const n = Math.max(0, Math.floor(count) || 0);
    if (n === 0) return { cells: [], rows: 0, extra: 0 };
    // One photo is not an album; if asked, it simply fills the frame.
    if (n === 1) return { cells: [{ index: 0, column: "1 / -1", row: "1 / span 4" }], rows: 4, extra: 0 };
    if (n === 2) return { cells: [cell(0, 1, 1, 4), cell(1, 2, 1, 4)], rows: 4, extra: 0 };
    if (n === 3) {
        return { cells: [cell(0, 1, 1, 4), cell(1, 2, 1, 2), cell(2, 2, 3, 2)], rows: 4, extra: 0 };
    }
    return {
        cells: [cell(0, 1, 1, 2), cell(1, 2, 1, 3), cell(2, 1, 3, 3), cell(3, 2, 4, 2)],
        rows: 5,
        extra: n - ALBUM_MAX_TILES,
    };
}

/** The photo after (or before) this one in the viewer; it goes round. */
export function albumStep(current: number, count: number, by: 1 | -1): number {
    if (count <= 0) return 0;
    return ((current + by) % count + count) % count;
}
