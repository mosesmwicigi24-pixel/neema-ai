import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { conversationsApi, type ContactConfirmation } from "@/lib/api";
import { formatPhone } from "@/lib/utils";
import s from "./SunriseInbox.module.css";

const explanations: Record<string, string> = {
    needs_phone: "Wait for the customer to message from their own WhatsApp number.",
    multiple_numbers: "More than one verified number is linked to this person. Check which belongs on the Hub contact.",
    shared_phone: "Several Hub contacts share this number. Review the records in Hub before checking again.",
    verify_name: "The verified number belongs to one Hub record, but the names differ. Confirm with the customer before linking.",
    inactive_contact: "Hub has an inactive record for this number. Review its status in Hub.",
    linked_phone_changed: "The phone no longer matches the linked Hub contact. Review the record in Hub.",
    confirmation_expired: "The Hub record changed while you were reviewing it. Check again.",
    name_changed: "The Neema contact name changed. Verify the current name before checking again.",
    unavailable: "Neema could not finish checking Hub. Try again.",
};

export function useContactConfirmations(agentId: string | undefined, allowed: boolean) {
    return useQuery({
        queryKey: ["contact-confirmations", agentId, 0],
        enabled: !!agentId && allowed,
        queryFn: () => conversationsApi.contactConfirmations(0),
        refetchInterval: 30000,
        retry: false,
        gcTime: 0,
    });
}

export function ContactConfirmations({agentId, open}: {agentId?: string; open: (id: string) => void}) {
    const [offset, setOffset] = useState(0);
    const [confirming, setConfirming] = useState<string>();
    const cache = useQueryClient();
    const queue = useQuery({
        queryKey: ["contact-confirmations", agentId, offset],
        queryFn: () => conversationsApi.contactConfirmations(offset),
        refetchInterval: 30000,
        retry: false,
        gcTime: 0,
    });
    const save = useMutation({
        mutationFn: ({item, useHub}: {item: ContactConfirmation; useHub: boolean}) =>
            conversationsApi.retryContactConfirmation(item.id, item.revision, useHub),
        onSuccess: async () => {
            setConfirming(undefined);
            await cache.invalidateQueries({queryKey: ["contact-confirmations", agentId]});
        },
    });
    return <section className={s.contactConfirmations} aria-label="Confirm contacts">
        <h2>Confirm contacts</h2>
        <p>Review the contacts Neema needs your help to match in Hub.</p>
        {queue.isPending && <p role="status">Loading contacts…</p>}
        {queue.isError && <p role="alert">Couldn’t load contacts. <button onClick={() => void queue.refetch()}>Retry</button></p>}
        {save.isError && <p role="alert">Couldn’t save the review. Refresh and check the contact again.</p>}
        {queue.data?.items.length === 0 && <p>No contacts to confirm.</p>}
        {queue.data?.items.map(item => <article key={item.id} className={s.workspaceCard}>
            <header><strong>{item.name}</strong>{item.phone && <span>{formatPhone(item.phone)}</span>}</header>
            {item.hub_name && <p>Hub record <strong>{item.hub_name}</strong></p>}
            <p>{explanations[item.status] || "Review this contact and check again."}</p>
            {confirming === item.id && <p>Link to the existing Hub contact after you’ve confirmed it belongs to this customer.</p>}
            <div className={s.contactConfirmationActions}>
                <button type="button" onClick={() => open(item.conversation_id)}>Open chat</button>
                {confirming === item.id ? <>
                    <button type="button" disabled={save.isPending} onClick={() => save.mutate({item, useHub: true})}>Confirm Hub link</button>
                    <button type="button" onClick={() => setConfirming(undefined)}>Cancel</button>
                </> : <>
                    {item.status === "verify_name" && <button type="button" onClick={() => setConfirming(item.id)}>Use Hub contact</button>}
                    <button type="button" disabled={save.isPending} onClick={() => save.mutate({item, useHub: false})}>Check again</button>
                </>}
            </div>
        </article>)}
        {save.isSuccess && <p role="status">Sent to Neema for checking.</p>}
        {(offset > 0 || queue.data?.more) && <div className={s.contactConfirmationActions}>
            {offset > 0 && <button type="button" onClick={() => setOffset(value => Math.max(0, value - 40))}>Previous</button>}
            {queue.data?.more && <button type="button" onClick={() => setOffset(value => value + 40)}>Next</button>}
        </div>}
    </section>;
}
