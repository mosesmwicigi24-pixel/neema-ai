/**
 * What the customer panel may do before the customer's full profile is in.
 *
 * The panel shows the inbox row's identity at once and reads the full profile
 * after. Until that read succeeds the panel holds no tags and no notes of its
 * own, so an edit built from what it holds would be built from nothing: adding
 * one tag sent a one-tag list, and the server, which replaces the list, wrote
 * every existing tag off as removed (Codex, 2026-12-12).
 */
export type ProfileDetail = "loading" | "ready" | "failed";

/** Edits wait for the matching full profile: a slow read, or a failed one,
 *  is not a profile to write from. */
export const canEditProfile = (detail: ProfileDetail): boolean => detail === "ready";

/** Why an edit was refused, in the panel's words. */
export const editBlockedReason = (detail: ProfileDetail): string =>
    detail === "failed"
        ? "The full profile did not load. Retry before editing."
        : "The full profile is still loading. Try again in a moment.";

/** The tag list to save when one tag is added to the tags the profile holds. */
export function tagsWith(existing: string[] | null | undefined, tag: string): string[] {
    const t = tag.trim();
    const have = existing ?? [];
    return !t || have.includes(t) ? [...have] : [...have, t];
}
