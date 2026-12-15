import type { Agent } from "@/types";

/** A roster match is a hint for the operator. Only the server decides uniqueness. */
export function teamEmailConflict(agents: Agent[], email: string, rejectedEmail: string) {
    const key = email.trim().toLowerCase();
    if (!key) return null;
    const matches = agents.filter(a => a.email.trim().toLowerCase() === key);
    if (matches.length === 1) {
        const agent = matches[0];
        return { agent, message: `This email belongs to ${agent.name} (${agent.email}).` };
    }
    if (matches.length > 1) {
        return { agent: null, message: "More than one team member has this email. Check the accounts in Team before editing." };
    }
    if (key === rejectedEmail.trim().toLowerCase()) {
        return { agent: null, message: "This email is already in use. Check the Team list or enter a different email." };
    }
    return null;
}
