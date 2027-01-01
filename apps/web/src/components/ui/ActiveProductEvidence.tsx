import { ArrowUpRight, CircleHelp, Package } from "lucide-react";
import styles from "./ActiveProductEvidence.module.css";

export type ActiveProductFocus = {
    name?: string;
    slug?: string;
    product_sku?: string;
    variant_sku?: string;
    variant_label?: string;
    variant_unselected?: boolean;
    source?: string;
    revision?: string;
    operator_review?: boolean;
};

const sourceLabels: Record<string, string> = {
    explicit_name: "Customer named this item",
    explicit_option: "Customer selected this option",
    grounded_subject_reply: "Resolved in this conversation",
    grounded_photo_reply: "Resolved from a customer photo",
    current_referral: "Current ad or post",
    website_page: "Current website product",
};

/** Current discussion evidence; it is never a quote, price or purchase confirmation. */
export function ActiveProductEvidence({ focus, onClear, clearing = false }: {
    focus: ActiveProductFocus;
    onClear?: () => void;
    clearing?: boolean;
}) {
    const needsChoice = !focus.name || focus.variant_unselected;
    const Icon = needsChoice ? CircleHelp : Package;
    const sku = focus.variant_sku || focus.product_sku;
    const productUrl = focus.slug && /^[a-z0-9][a-z0-9-]*$/i.test(focus.slug)
        ? `https://bethanyhouse.co.ke/product/${encodeURIComponent(focus.slug)}` : null;
    return <section className={styles.card} aria-label="Current product in this conversation" data-state={needsChoice ? "clarify" : "identified"}>
        <div className={styles.heading}><Icon size={15} aria-hidden="true" /><span>Current product</span></div>
        <div className={styles.name}>{focus.name || "Needs product clarification"}</div>
        {focus.variant_label && <div className={styles.detail}>{focus.variant_label}</div>}
        {sku && <div className={styles.detail}>{sku}</div>}
        {needsChoice && focus.name && <div className={styles.warning}>Confirm the product option</div>}
        <div className={styles.footer}>
            <span>{focus.operator_review ? "Team review requested" : sourceLabels[focus.source || ""] || "From this conversation"}</span>
            {productUrl && <a href={productUrl} target="_blank" rel="noopener noreferrer">View product <ArrowUpRight size={13} aria-hidden="true"/></a>}
        </div>
        {focus.name && focus.revision && onClear && <button className={styles.clear} type="button" disabled={clearing}
            onClick={onClear}>{clearing ? "Clearing…" : "Clear for clarification"}</button>}
    </section>;
}
