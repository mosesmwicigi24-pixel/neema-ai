from typing import Literal

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    purchase_phone_link_enabled: bool = True
    database_url: str
    database_url_sync: str
    redis_url: str = "redis://redis:6379/0"
    secret_key: str
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 480
    refresh_token_expire_days: int = 30
    # ── Password recovery (self-serve; Settings → Team can also reset) ──────
    # Outgoing mail for the reset link: stdlib SMTP, STARTTLS on 587 (SMTPS on
    # 465). Empty smtp_host = recovery mail is OFF: /auth/forgot-password answers
    # 503 and says who can reset instead. The password is read from the box's
    # .env only — never logged, never returned.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""                 # defaults to smtp_user
    smtp_starttls: bool = True
    # Where reset links go: the business recovery inbox (owner, 2026-10-12:
    # "sent to info@bethanyhouse.co.ke"), so a staff account is recovered
    # through the office — a lost phone's mailbox never locks anyone out and
    # nobody resets a colleague's account unseen. password_reset_copy_agent
    # also mails the account's own address.
    password_reset_inbox: str = "info@bethanyhouse.co.ke"
    password_reset_copy_agent: bool = False
    password_reset_ttl_minutes: int = 60
    # ── Push (Firebase Cloud Messaging) — calls ring phones with the app closed ──
    # The Firebase service account key (Project settings → Service accounts →
    # Generate new private key): the JSON itself, its base64 (one line — the safe
    # form for .env: `base64 -w0 key.json`), or a path to the file. Empty =
    # push is OFF and calls ring only phones whose app is running (services/push.py).
    fcm_service_account_json: str = ""
    cors_origins: list[str] = ["http://localhost:3000"]
    waba_token: str = ""
    waba_phone_number_id: str = ""
    waba_api_version: str = "v21.0"
    # Graph version for every WhatsApp CALLING request (calls, call_permissions,
    # settings, call-permission messages/templates). Kept separate so calling
    # runs on a supported version (v21.0 expires 2027-01-21; v23.0 → 2027-10-08)
    # without moving all messaging at once. selfcheck warns 90 days ahead.
    waba_calling_api_version: str = "v23.0"
    # The WhatsApp Business Account id — needed only to read / create message
    # templates (the call-permission template). Empty = template admin disabled.
    waba_business_account_id: str = ""
    # Approved template that carries a `call_permission_request` component —
    # the only way to ask for call permission outside the 24 h window. Empty =
    # use the one an admin created from Settings → WhatsApp calling (stored in
    # app_settings), else outside-window requests answer 409 template_required.
    call_permission_template: str = ""
    call_permission_template_lang: str = "en"
    # Body parameters, comma-separated, in order: `first_name` | `name` | any
    # literal text. Empty = the template has no body variables.
    call_permission_template_params: str = "first_name"
    # Meta's own per-call recording / transcription (opt-in: Meta plays an
    # announcement to the customer — the owner must choose it).
    call_meta_transcription: bool = False
    call_meta_recording: bool = False
    call_recording_purpose: str = "to help us serve your order and train our team"
    call_recording_language: str = "en"
    # A WRITTEN notice instead (services/recording_notice.py): sent once per
    # customer, the first time one of their calls connects while
    # call_recording_enabled — free-form, so only inside the 24 h window.
    # Wording approved by the owner 2026-10-05: English and Swahili, both.
    # Switched on in docker-compose.vps.yml (CALL_RECORDING_NOTICE_ENABLED).
    call_recording_notice_enabled: bool = False
    call_recording_notice_text: str = (
        "Just so you know: calls with Bethany House may be recorded, and calls and "
        "voice notes transcribed, so we can serve you better.\n\n"
        "Kwa taarifa yako: simu na Bethany House zinaweza kurekodiwa, na simu "
        "pamoja na jumbe za sauti kunakiliwa kwa maandishi, ili tukuhudumie vyema "
        "zaidi.")
    # Approved WhatsApp template used to open a thread with a customer who reached
    # us on Messenger/Facebook (Meta requires a template to message first). Body:
    # "Hello {{1}}, this is Bethany House…". Name + language must match the
    # approved template exactly.
    wa_invite_template: str = "whatsapp_invite"
    # Approved WhatsApp template that RE-OPENS a chat with a customer who wrote
    # to us ON WHATSAPP and went quiet past the 24-hour window. The invite above
    # says "we saw your message on Facebook/Messenger" — true only for people
    # who came from there, so it is never sent to someone who wrote on WhatsApp
    # (owner, 2026-10-27). Empty = not set up: the console says so instead of
    # sending the wrong words. The body below mirrors the approved template
    # ({first} → the template's {{1}}), recorded verbatim in the thread.
    wa_followup_template: str = ""
    wa_followup_body: str = ("Hello {first}, this is Bethany House following up on your "
                             "enquiry. Reply to this message and we'll pick up right "
                             "where we left off.")
    # Approved MARKETING template for seasonal outreach (app/jobs/seasonal_outreach.py).
    # Messaging a customer who hasn't written in 24h REQUIRES an approved template —
    # free-form is not allowed. Body should take {{1}}=first name, {{2}}=season,
    # {{3}}=colour, {{4}}=weeks away. Empty (the default) means the sweep will not
    # message anyone outside the window; it only lists them.
    wa_seasonal_template: str = ""
    wa_seasonal_lang: str = "en"
    # WhatsApp voice calling: TURN/STUN for the browser softphone's WebRTC media.
    # The dashboard fetches these to build its RTCPeerConnection. coturn on our own
    # box supplies turn_url/username/credential; a public STUN is the always-on
    # fallback for same-network testing.
    # turn_url may list several, comma-separated (UDP, TCP and TLS forms of one
    # relay): "turn:host:3478,turn:host:3478?transport=tcp,turns:host:5349".
    turn_url: str = ""
    turn_username: str = ""
    turn_credential: str = ""
    # OUR OWN RELAY, short-lived credentials (2026-11-15): coturn's shared
    # secret (`use-auth-secret`). When set, each device is handed a username
    # that expires and a credential derived from the secret — the secret
    # itself never leaves the server. Takes precedence over turn_username.
    # RING ONLY FREE STAFF (owner, 2026-11-15: "ring all free staff at once,
    # skipping only the busy ones"). A new call does not ring the devices of
    # someone already on a call; when everyone is on a call it rings everyone
    # (they see "is also calling"). False = every device rings, as before.
    call_ring_skip_busy: bool = True
    turn_secret: str = ""
    turn_ttl_seconds: int = 6 * 3600
    stun_url: str = "stun:stun.l.google.com:19302"
    wa_invite_lang: str = "en"
    # Shared secret for the HUB's pushes (payment, order-event, customer-history
    # on /api/hub/*). Env: HUB_BRIDGE_SECRET; the older N8N_API_SECRET name is
    # still read so an existing box .env keeps working without an edit.
    hub_bridge_secret: str = Field(
        "", validation_alias=AliasChoices("HUB_BRIDGE_SECRET", "N8N_API_SECRET"))
    # ── Meta Messenger / Instagram webhook (multichannel ingestion) ──────────
    # sms_inbound_token: bearer token the phone-side SMS forwarder sends to
    # POST /api/sms/inbound (routers/sms.py). Empty = the bridge is disabled.
    sms_inbound_token: str = ""

    # meta_verify_token: the arbitrary secret you also paste into the Meta app's
    #   webhook "Verify token" field — echoed back during the GET handshake.
    # meta_app_secret: the Meta App Secret, used to verify the X-Hub-Signature-256
    #   on inbound POSTs. If unset, signature verification is skipped (dev only).
    # The webhook is INERT until meta_verify_token is set.
    meta_verify_token: str = ""
    meta_app_secret: str = ""
    # Meta gates the HUMAN_AGENT message tag (replies 24h–7d after the
    # customer's last message) behind App Review. Until the app is granted it,
    # every tagged send fails with "(#100) Cannot tag messages with
    # 'HUMAN_AGENT' without prior approval" (live toast, 2026-08-19) — so the
    # window must not be promised. Flip to true the day Meta approves.
    meta_human_agent_approved: bool = False
    # Page access token used to SEND Messenger/Instagram replies via the Graph
    # Send API (/me/messages). Instagram DMs use the same token once the IG
    # account is linked to the Page. Unset → outbound Messenger/IG is disabled.
    meta_page_token: str = ""
    # Per-page tokens for multi-page setups (Bethany House + Bethany House
    # Executive): "pageid:token,pageid:token". A page listed here replies with
    # its own token; anything else falls back to meta_page_token. PSIDs are
    # page-scoped, so each contact belongs to exactly one page.
    meta_page_tokens: str = ""
    meta_graph_version: str = "v21.0"
    # Messenger voice calling (Messenger Calling API, GA 2026-02-11 —
    # services/messenger_calling.py). OFF: Messenger `calls` webhooks are only
    # logged (so we can see whether Meta sends them), no agent is rung, and the
    # /calls routes refuse a Messenger call with 409 `messenger_calling_off`.
    # Incoming calls reach us only once the Page's call routing is PARTNERS.
    messenger_calling_enabled: bool = False

    # Shared secret for the server-to-server analytics rollup the Bethany hub
    # pulls (per-person × per-channel message counts). INERT until set — the
    # endpoint 503s when empty, so it is off by default.
    analytics_api_key: str = ""
    # Dedicated, read-only Hub contact directory feed.
    customer_directory_key: str = ""

    # ── ManyChat relay (TikTok DMs → routers/manychat.py) ────────────────────
    # Shared secret ManyChat's External Request sends as X-ManyChat-Key. INERT
    # until set — the endpoint 503s when empty.
    manychat_webhook_key: str = ""
    # Hard ceiling on one agent turn: ManyChat's External Request times out at
    # ~10s, after which the flow falls into its empty-reply fallback. We answer
    # inside this budget or return a short resend line instead.
    manychat_reply_budget_s: float = 9.0

    # ── Native TikTok (Business Messaging API — services/tiktok_native.py) ───
    # The developer app registered at business-api.tiktok.com. INERT until both
    # are set; once the owner OAuths (/api/tiktok/oauth/connect) the channel
    # goes fully native and the ManyChat relay becomes the fallback.
    tiktok_app_id: str = ""
    tiktok_app_secret: str = ""
    # Must match the app portal's redirect URL character-for-character. TikTok
    # REQUIRES a trailing slash, https, no port, no query, no anchor — a URL
    # without the trailing "/" is rejected at registration.
    tiktok_redirect_uri: str = "https://neema.bethanyhouse.co.ke/api/tiktok/oauth/callback/"
    # The "TikTok account holder authorization URL" TikTok GENERATES for the app
    # once the redirect URL is activated (portal → My Apps). This is the whole
    # connect experience — the same link ManyChat's "Connect" button opens for
    # their approved app. We append &state=… and send the owner there. Empty →
    # fall back to constructing the v2/auth/authorize URL ourselves.
    tiktok_authorize_url: str = ""
    # Owner-only shared secret gating the /oauth/connect door (503s until set).
    tiktok_connect_key: str = ""

    # ── Hub event agency (docs/AGENTIC_PARTNER_PLAN.md, Phase A) ─────────────
    # Shared secret the hub signs order-lifecycle events with (X-Hub-Events-
    # Signature). Empty = the whole phase is inert (endpoint 503s, no sends).
    hub_events_secret: str = ""
    # When ON, due planned actions AUTO-SEND (gate permitting). OFF (default):
    # the queue fills visibly but nothing fires — trust-building mode.
    agent_initiative: bool = False
    # Quote → follow-up (services/quote_followup.py): when Neema's reply priced
    # a stock item and the customer goes quiet, plan ONE follow-up inside the
    # 24h window. Rides the initiative queue above (sent only when
    # AGENT_INITIATIVE is on and the gate passes). False = plan none.
    # OFF until the owner has seen sample follow-ups (2026-10-10).
    quote_follow_up_enabled: bool = False
    # The dispatcher's contextual rules (services/actions.decide — audit, 2026-11-05):
    # "customer wrote since this was planned", "a colleague replied since", "one
    # unprompted sales message a day". shadow = log what WOULD be held and send
    # anyway (the comparison week); enforce = hold. The Stage 1 rules (opt-out,
    # open team check, one message per tick, template purposes) always apply.
    outreach_mode: str = "shadow"
    # Rules enforced while the mode is still shadow (comma list: customer_replied,
    # colleague_replied, daily_cap). Both overridable from the dashboard.
    outreach_enforce_rules: str = ""
    # Stage 3: the customer-state note after real turns (light model, no
    # tools) and how long a bare "give me time" holds unprompted messages.
    customer_state_note: bool = True
    customer_hold_days: int = 7
    # Recovery sweeps on a daily Nairobi-hour timer (services/recovery_jobs.py).
    # Each OFF until the owner has seen a sample (GET /api/admin/recovery/preview
    # or `python -m app.services.recovery_jobs --preview`). DRY_RUN composes a
    # few and sends nothing, still logging each run.
    recovery_cart_enabled: bool = False
    recovery_payment_enabled: bool = False
    recovery_jobs_dry_run: bool = False
    # Copilot mode (plan C): in human-held threads Neema briefs on handoff,
    # drafts every reply for one-tap send, keeps the CRM scribe running, and
    # pings when a quiet thread should come back to her. Default OFF.
    copilot_mode: bool = False
    # Approved WhatsApp UTILITY template for order-status updates OUTSIDE the
    # 24h window ({{1}}=first name, {{2}}=order number, {{3}}=status). Empty =
    # outside-window celebrations become dashboard notifications instead.
    wa_event_template: str = ""
    wa_event_lang: str = "en"
    # Mirror of that template's approved body, {1}=first name, {2}=order number,
    # {3}=status phrase — so the thread stores what the customer actually read
    # (services/templates.py). Empty: the row says which template went and
    # with what, never invented words.
    wa_event_body: str = ""

    def page_token_map(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for pair in (self.meta_page_tokens or "").split(","):
            pair = pair.strip()
            if ":" in pair:
                pid, tok = pair.split(":", 1)
                if pid.strip() and tok.strip():
                    out[pid.strip()] = tok.strip()
        return out
    # When true, the Tier-2 agent auto-answers inbound Messenger/IG DMs (same KES
    # hub catalogue as WhatsApp; checkout routed to WhatsApp). Default OFF so the
    # webhook stays ingestion-only until you flip it on. Needs meta_page_token set.
    meta_agent_reply: bool = False
    # WhatsApp front door: our API is the Cloud API callback; every event is
    # processed in-process by app/services/wa_native.py. The webhook verify
    # token falls back to
    # meta_verify_token if unset (must match the value pasted into the Meta
    # app's WhatsApp webhook config).
    # Rapid-fire messages are combined for this long and answered ONCE. Was
    # 15s; raised to 30s (owner, 2026-08-12) so a burst of
    # enquiries merges into ONE model call — half the turns on a typing
    # customer, and one coherent answer instead of two overlapping ones.
    # 60 (owner, 2026-11-20: "Make Neema wait for one minute and combine any
    # message that comes in one minute and give one response. That allow Neema
    # to avoid answering in increased turns"). The minute restarts with each
    # new message, so a customer still typing is not answered mid-thought —
    # up to `reply_window_max_seconds` from their first message, after which
    # she answers what she has (a steady typer is never left waiting forever).
    whatsapp_debounce_seconds: int = 60
    reply_window_max_seconds: int = 120
    # READ-ONLY ACCESS BY KEY (routers/ops_read): empty = off. 32+ characters.
    ops_read_key: str = ""
    # How many customer photos one turn may carry: every photo of a burst, and
    # the recent ones a later message points at ("these two", "this one is
    # his"). Each costs vision tokens, so it is capped.
    turn_photos_max: int = 4
    # How far back a message may point at a photo ("as in the picture").
    photo_reference_minutes: int = 180
    # Messenger / Instagram / TikTok DMs: rapid-fire messages are combined for
    # this long and answered ONCE (cost audit, 2026-09-26). Was 12; one minute
    # on every private channel (owner, 2026-11-20). 0 disables the buffer.
    meta_debounce_seconds: int = 60
    whatsapp_verify_token: str = ""
    # Set only when the WhatsApp product lives in a DIFFERENT Meta app than
    # Messenger (different X-Hub-Signature-256 secret). Falls back to
    # meta_app_secret when empty.
    whatsapp_app_secret: str = ""
    # Bethany House's two official lines. Defaulted (not blank) on purpose: the
    # prompt's OUR OFFICIAL CONTACTS block only renders when at least one is
    # set, and Neema is told to hand these to a customer who shares their own
    # contact or needs us urgently — a blank box .env would silently leave her
    # with nothing to give. A box env value still overrides these.
    whatsapp_handoff_number: str = "+254727891989"
    # Second official line (calls) — quoted verbatim in prompts alongside the above.
    whatsapp_handoff_alt: str = "+254785490805"
    # THE TWO OFFICIAL NUMBERS, as the customer is told them (owner,
    # 2026-11-28: "Our official numbers are 2 … +254727891989 and
    # +254785490805 … This should not be ignored"). Kept apart from the two
    # hand-off settings above on purpose: the box set both of those to the
    # same line, and every first greeting then read "Our official numbers are
    # +254785490805 and +254785490805" — one number twice, the other never
    # said. Comma-separated; repeats are dropped.
    official_numbers: str = "+254727891989,+254785490805"
    # The mobile-money lines that RECEIVE our payments (owner, 2026-10-27: "the
    # +254727891989 and +254785490805 are our official numbers and payment made
    # via these lines are received"; "+254785490805 is Airtel payment number").
    # The receipt shows the name the line is registered to — a person's name —
    # so without this Neema called a real payment to our own line "a personal
    # number" and "impersonation". Comma-separated; a box env value overrides.
    official_mpesa_numbers: str = "+254727891989"
    official_airtel_numbers: str = "+254785490805"
    # ── Facebook/Instagram comment engagement (comment → public reply + DM) ──
    # When true, a NEW comment on a Page post/reel/ad fires BOTH a short public
    # acknowledgement AND a private reply that opens a Messenger DM (where Neema
    # sells 1:1). Needs meta_page_token + the pages_manage_engagement /
    # pages_messaging perms (App Review for beyond-tester reach). Default OFF.
    meta_comment_reply: bool = False
    # LIKE EVERY ANSWERED COMMENT (owner, 2026-09-22). After Neema replies to a
    # Facebook comment, the Page reacts to it with a Like — the commenter is
    # told, comes back to the thread, and the Page's weekly "react to comments"
    # task moves (it stood at 0 while replies were half done). Never on a
    # complaint, never on spam, never without a reply. Same permission the
    # replies use (pages_manage_engagement). Instagram has no comment-like
    # edge, so it is Facebook only. Default ON; a switch for the day Meta
    # objects.
    meta_comment_like: bool = True
    # Comma-separated Page ID(s) WE own — used to skip our own comments/replies so
    # Neema never answers itself (infinite loop). Public replies are skipped when
    # this is unset, since we then can't tell our own comment from a customer's.
    meta_page_id: str = ""
    # Optional override for the public acknowledgement. `{name}` = commenter's
    # first name (blank if unknown). Kept short and price-free by design.
    meta_comment_public_text: str = ""
    # Max FULL agent-generated public comment replies per post before falling back
    # to a lighter (still warm, varied) reply — caps AI cost + Graph rate on a
    # viral post. Buying comments beyond this still get a friendly WhatsApp nudge.
    # Full agent replies per post before falling back to the no-LLM warm lines.
    # 30 proved far too low once comments became the shop — a boosted post blew
    # through it in hours and every buyer after that got "DM us for the price"
    # (the Allan case). The cap is a runaway-cost backstop, not a budget.
    meta_comment_agent_cap: int = 300
    # Minutes of silence from the human side before a taken-over conversation is
    # handed back to the AI. Intercept used to be a one-way door — a colleague
    # replying once switched the thread to human mode and only a manual Release
    # could undo it, so the customer got no further replies from Neema at all.
    # Releasing never makes her speak; it only lets her answer the NEXT message.
    # Set 0 to disable the sweep and go back to manual-release-only.
    # 30 (owner, 2026-11-19: "If the human interception remains for 30 minutes
    # without being released and without chats continue, release that chat to
    # Neema"). Was 45.
    auto_release_minutes: int = 30
    # THE CUSTOMER WHO WAITED (same instruction): a chat a person holds, where
    # the customer has waited this whole time with no colleague reply, also
    # goes back to Neema, who answers the waiting message. Once per waiting
    # message — if it comes back to staff (a flag, an escalation) it stays
    # with them until a person replies. False = such a chat stays with the
    # person, as it did from 2026-10-10.
    auto_release_waiting: bool = True
    # THE WARNING (owner, 2026-11-20): this many minutes into a customer's
    # wait, the colleague holding the chat is told it goes back to Neema
    # unless they reply. 0 = no warning.
    auto_release_warn_minutes: int = 20
    # MONEY MATTERS STAY WITH A PERSON (same instruction): a chat held for a
    # refund, a part-payment, a complaint or a delayed order is not handed
    # back while no colleague has replied. The team is alerted again at
    # auto_release_minutes; the owner after this many minutes (0 = never).
    money_hold_owner_minutes: int = 120
    # …and Neema sends one honest holding line to a customer who is waiting.
    money_hold_line: bool = True
    # THE OWNER'S OWN PHONES (owner, 2026-11-20: "forward my alerts to …").
    # Alerts addressed to the owner also go, as a WhatsApp message from the
    # business number, to these numbers (comma-separated, international
    # format). WhatsApp delivers a plain message only to a number that has
    # written to the business number in the last 24 hours. Empty = bell only.
    owner_alert_numbers: str = "254700706875,254721951853"
    # ── THE POLICY LAYER (agent/policy.py; owner's directive, 2026-11-20) ────
    # shadow: every decision is recorded, no message is changed.
    # enforce: findings of the policies listed in policy_enforce hold the
    # message ("*" = every critical policy). Activation is the owner's word.
    # ON (owner, 2026-11-23): the six critical policies hold a message.
    # To go back to record-only without a deploy of code: POLICY_MODE=shadow.
    policy_mode: str = "enforce"
    policy_enforce: str = "FIN-02,FIN-03,FIN-04,FIN-05,ORD-01,ORD-02"
    # The route guards found by the audit (a second "stop" answered by the
    # sweep; "team answer" sent twice or to a customer who opted out). False =
    # recorded only, exactly as today; True = the guard acts.
    policy_guards_active: bool = True       # on (owner, 2026-11-23)
    # Payment at collection in the shop needs an explicitly approved policy
    # (owner, 2026-11-20). False = saying it is a FIN-04 finding.
    policy_pay_at_collection: bool = False
    # ── Phase 2 changes, each OFF until the owner switches it on ─────────────
    # The official-numbers line of the first greeting is written by code from
    # the configured lines (a digit can then not be wrong).
    official_numbers_by_code: bool = True   # on (owner, 2026-11-23)
    # The offer price is given to the writer only once the offer is granted
    # (owner's policy 1), and a quiet customer does not earn it.
    offer_price_after_grant: bool = True    # on (owner, 2026-11-23)
    # A second "I'll get back to you" gets one short line, then silence
    # (decision D11). Off = silence from the second, as today.
    second_deferral_line: bool = True       # on (owner, 2026-11-23)
    # Photos, cards and the measurement guide a turn would send go out only
    # once its reply has passed the gate and the policy step (audit H2).
    media_after_check: bool = True
    # ── Business facts Neema answers logistics/FAQ questions from ─────────────
    # Free text (location/branches, hours, delivery, payment, contacts) injected
    # into the system prompt. Without it Neema only knows the catalogue and can't
    # answer "where are you located?". Keep it short and factual.
    business_info: str = ""
    # Production times Neema may quote plainly ("how long does it take?" is THE
    # most-asked made-to-order question). Free text, per-category; owner-stated
    # (2026-08-08): shirts 24 hours, cassocks 5 days, copes 4 days — all
    # assuming a clear workshop queue; an order ahead can shift the date, and
    # then a staff member confirms. Anything not covered here she confirms with
    # the workshop instead of inventing. Empty = always defer.
    production_lead_time: str = ("clerical shirts about 24 hours; "
                                 "cassocks about 5 days; copes about 4 days")
    # Public image URL of the how-to-measure diagram (labelled chest/length/
    # sleeve...). Empty = the send_measurement_guide tool is not registered.
    measurement_guide_url: str = ""
    # WHERE WE ARE GOING — the promise Neema may repeat to someone who asks for
    # a shop near them, in the owner's words (2026-09-03: "Zambia will serve
    # southern countries and all bordering countries and South Africa"). The
    # year and the countries change as the plan does, so change it in .env
    # (EXPANSION_NOTE), never in code. Empty = she says nothing about it.
    expansion_note: str = (
        "our second home opens in Zambia in 2027, and from there we will serve "
        "the whole southern region — Zambia, every country on its borders "
        "(Malawi, Mozambique, Zimbabwe, Botswana, Namibia, Angola, DR Congo and "
        "Tanzania) and South Africa; until it opens, all of them are served "
        "from our Nairobi workshop by DHL"
    )
    # Currency display gate: Kenya (+254) customers are quoted KES; everyone else
    # (and all Messenger/IG, which have no phone) is quoted the hub's own USD row,
    # else KES / rate to the cent. Never rounded (owner rule, 2026-09-03).
    usd_kes_rate: int = 100
    # THE HUB'S RATE, ALWAYS (owner, 2026-11-16: "Always take the conversion
    # rate at the hub. It may not be equivalent to today's conversion rate to
    # avoid fluctuations and rate changes. Go with hub"). A currency the hub
    # prices in is converted at the hub's rate; one it does not price in is
    # NOT converted — the customer is quoted USD. True brings back the public
    # daily feed for those currencies (services/fx).
    fx_public_feed: bool = False
    # KES per 1 Zambian Kwacha (owner: "5 KES to be one Kwacha") — the fallback
    # for ZMW display when a product somehow lacks its hub ZMW price row.
    zmw_kes_rate: int = 5
    environment: str = "production"
    openai_api_key: str = ""
    # Website storefront → Neema web chat. The storefront server calls POST
    # /api/web/chat with header X-Storefront-Key: <this>. Keep it server-side only
    # (never ship it to the browser). Empty = the web-chat endpoint is disabled.
    storefront_key: str = ""
    web_handoff_enabled: bool = False
    hub_storefront_key: str = ""  # Hub lead bridge key, independent of Neema storefront auth
    # Public storefront where customers view/buy a product. Product-share links
    # Neema sends point here: <storefront_url>/product/<slug>. Separate from
    # media_public_url (which only serves images/media on the Neema host).
    storefront_url: str = "https://bethanyhouse.co.ke"
    # Media file serving
    media_public_url: str = ""      # e.g. https://neema.bethanyhouse.co.ke
    media_storage_path: str = "/tmp/neema_media"
    # On-disk media store — the ONE definition of the path. Every module that
    # reads or writes media (routers/media.py, agent/media.py,
    # services/meta_media.py) derives its MEDIA_DIR from this, so the literal
    # lives here and nowhere else. The default matches production: docker-
    # compose mounts the `neema_media` volume there and apps/api/Dockerfile
    # pre-creates + chowns it. Override with MEDIA_DIR to run the app (or its
    # tests) as a user who cannot write to /var.
    media_dir: str = "/var/neema/media"
    # Signed, expiring media links (app/core/media_urls.py). Every media URL
    # the API hands out carries ?exp=<unix>&sig=<hmac>; the key is derived
    # from SECRET_KEY unless MEDIA_URL_SECRET overrides it (no new required
    # secret). Dashboard links live ~1 h (re-signed on every read); links we
    # hand Meta for an outbound send live 24 h (Meta fetches at send time and
    # caches 10 min — the slack covers retries).
    # ROLLOUT: while MEDIA_SIGNED_URLS_REQUIRED is false an unsigned request
    # is still served (logged `media.unsigned`) so a deploy can't break
    # playback mid-flight; a request that DOES carry a signature is always
    # checked. Flip to true after live verification (docs in the PR).
    media_url_secret: str = ""
    media_signed_urls_required: bool = False
    media_url_ttl_seconds: int = 3600
    media_url_meta_ttl_seconds: int = 86400
    # Bethany House hub — single source of truth for catalogue & orders
    hub_api_url: str = "https://hub.bethanyhouse.co.ke"
    hub_quotation_intake_enabled: bool = False
    hub_quotation_automation_enabled: bool = False
    hub_contact_sync_key: str = ""     # dedicated to the contact bridge
    hub_api_token: str = ""          # Sanctum token for pushing orders (Part B)
    hub_outlet_id: int = 0           # the online/WhatsApp outlet (Part B)
    catalog_source: str = "hub"      # local is for explicitly selected non-production environments
    hub_catalog_ttl: int = 600       # seconds to cache the hub catalogue
    catalog_compact_results: bool = True  # compact writer view; full Hub evidence is retained
    hub_push_orders: bool = True     # push confirmed WhatsApp orders into the hub (Part B)
    hub_relay_receipt: bool = True   # WhatsApp the customer the receipt/payment link (Loop C)
    hub_order_status_ttl: int = 60   # seconds to cache a hub order's live status (Loop C)
    # ── The agent (tool-calling; the tier2_ prefix is the historical name of
    # these settings, kept to spare a box-.env rename) ──
    anthropic_api_key: str = ""
    # Integrated writer choice: Sonnet 5.6 for substantive work and Haiku 5.5
    # for routine turns. The existing fallback is Sonnet 5.5; the independent
    # checker models stay unchanged. TIER2_MODEL=claude-sonnet-5-5 rolls back
    # the producer without changing the catalogue or reviewer.
    tier2_model: str = "claude-sonnet-5-6"
    tier2_model_light: str = "claude-haiku-5-5"  # cheap model for trivial turns (per-turn routing)
    # Keep the previous main writer's high reasoning effort for substantive
    # work. The setting is independently adjustable if later verified.
    tier2_sonnet_56_effort: Literal["low", "medium", "high", "xhigh", "max"] = "high"
    # The ANSWER CHECKER's models, apart from the writer's (owner, 2026-11-04:
    # put the checker back so the 5.5 trial is judged on the writer alone).
    # Money turns are read by the main reviewer, the rest by the light one.
    # The LIGHT checker moved to Haiku 5.5 on the owner's word of 2026-12-06
    # (cost audit): it reads the turns with no money in them, and Haiku 4.5 is
    # ten times Haiku 5.5's price in core/ai_pricing. The main checker, which
    # reads every money and order turn, stays where it was. To go back:
    # REVIEW_MODEL_LIGHT=claude-haiku-4-5.
    review_model_main: str = "claude-sonnet-5"
    review_model_light: str = "claude-haiku-5-5"
    # The reviewer model reads what the writer was told for this market (payment,
    # delivery, location, lead times) and this turn's notes, so a true statement
    # from them is not failed as "invented" (owner, 2026-12-07). False = as before.
    review_house_facts: bool = True
    # The reviewer's check list and the market's standing facts go first, as one
    # block kept for an hour and read back at the cached price; the reply's own
    # facts follow (cost, 2026-12-08). False = the prompt exactly as before.
    review_cache_prefix: bool = True
    # The ONE rewrite is read again by the rules only; the reviewer model does not
    # read it a second time (its findings never held a reply). True = as before.
    review_second_pass: bool = False
    model_fallbacks: str = (
        "claude-sonnet-5-5:claude-sonnet-5,claude-haiku-5-5:claude-haiku-4-5,"
        "claude-sonnet-5-6:claude-sonnet-5-5"
    )
    tier2_model_routing: bool = True  # route trivial turns to tier2_model_light; False = always tier2_model
    tier2_state_sensitive_routing: bool = True  # preserve reasoning for stateful short replies
    tier2_intent_lanes: bool = True  # reversible, narrowly scoped factual-price pathway
    tier2_bounded_product_context: bool = True  # explicit informational inquiries only
    tier2_max_iterations: int = 8    # max tool-call loops per turn (runaway guard)
    # Room for the models' thinking AS WELL AS the reply — thinking counts
    # toward max_tokens even when its text isn't returned, and 1024 could cut
    # a considered reply short. A ceiling, not a target: replies stay as short
    # as the rules make them.
    tier2_max_tokens: int = 4096
    tier2_prompt_cache: bool = True  # cache the system+tools+conversation prefix (~90% cheaper input)
    # THE GATE BEFORE POSTING (owner, 2026-09-25): every public comment reply is
    # verified before it posts — the rules always (figures are the hub's, the
    # item is the one asked for); this switch is the light-model reviewer on
    # top (a wrong item, a wrong figure, a question left unanswered).
    comment_reply_review: bool = True
    # …and the same reviewer on EVERY channel (owner, 2026-09-25: "extend the
    # gate to WhatsApp, Chat, Messenger, Facebook"): the rules always; this
    # switch is the model reviewer for private chats. Off = rules only.
    reply_review: bool = True
    # WE SELL CHURCH GOODS ONLY (owner, 2026-09-25): an ask for goods we do
    # not sell is declined in one line and the thread is paused for these
    # hours (agent/domain).
    church_goods_guard: bool = True
    offdomain_pause_hours: int = 12
    # PACING (owner, 2026-09-26: "some people want to chat with neema non-stop"):
    # past the economy line a turn runs on the light model in one or two lines;
    # past the cool-off line — with no item, price, photo, cart, order or
    # complaint in play — one warm close, then silence for cooling_hours,
    # lifted by the first buying signal. Counts are per contact, per hour and
    # per UTC day; drift is consecutive turns with nothing to sell in them.
    cooling_enabled: bool = True
    cooling_economy_hour: int = 10
    cooling_economy_day: int = 20
    cooling_cool_hour: int = 20
    cooling_cool_day: int = 40
    cooling_drift_turns: int = 5
    cooling_hours: int = 3
    cooling_dup_seconds: int = 180
    # The slow lane: a cooled thread's chat is collected and answered together,
    # once, every this many minutes (0 = no lane: silence until they ask).
    cooling_defer_minutes: int = 15
    # THE CONVERSATION BUDGET + BOT SHIELD (agent/conversation_budget, owner
    # 2026-11-04): replies follow PROGRESS toward the order, not buying words.
    # A contact's day: base replies + per_step for every step of progress;
    # a bot score from the thread (replies within seconds, echoes, auto-reply
    # or AI text, a flood, the same text from many contacts). "shadow" records
    # what it WOULD do (Reports → Pacing) and changes nothing; "off" skips.
    pacing_budget_mode: str = "shadow"
    pacing_budget_base: int = 15
    pacing_budget_per_step: int = 10
    pacing_bot_threshold: int = 3
    # THE REPLY-LENGTH TARGET (audit, 2026-11-05; agent/reply_length): a target
    # computed from the customer's message rides on it as one line (note), and a
    # reply past the target by `slack` is recorded in Reports → Pacing as
    # "long" (record). Nothing is trimmed: a trim pass is a later decision.
    reply_length_note: bool = True
    reply_length_record: bool = True
    reply_length_slack: float = 1.5
    # UNCLAIMED HUMAN CHATS (owner, 2026-11-05; services/unclaimed): a chat
    # handed to the team that nobody picked up, its latest message a customer's,
    # for this many minutes → the team is rung again, and Neema may answer a
    # plain price or stock question from the hub, then say a colleague follows.
    unclaimed_alert_minutes: int = 30
    unclaimed_answer: bool = True
    # ACCOUNTABLE COMMITMENTS (owner, 2026-11-07; services/commitments): a
    # team check still open past the acknowledgement target during staffed
    # hours is escalated to the team, past the supervisor target to the
    # super admin and counted in /api/health. Operational targets, not
    # customer-facing promises; adjust to staffing. Hours are Nairobi.
    commitment_ack_minutes: int = 5
    commitment_supervisor_minutes: int = 15
    commitment_staffed_hours: str = "07-21"
    # A promised check is CLOSED, unanswered, once the customer has not written
    # for this long (owner, 2026-11-14: "close those that the respond day have
    # passed") — the reply window is gone, and an open check there only holds
    # every follow-up and grows the count. 0 turns it off.
    commitment_lapse_hours: int = 24
    # ... and each platform has its own longest time in which a PERSON on our
    # team may still reply (owner, 2026-11-14: "get the maximum in every
    # platform"). Hours, per channel; a channel not named here uses the figure
    # above.
    #   whatsapp  24  — the customer-service window; after it only a paid,
    #                   approved template may be sent
    #   messenger 168 — 24 h for Neema, 7 days for a colleague's own reply
    #                   (Meta's human-agent tag, which our sends already use)
    #   instagram 168 — the same rule as Messenger
    #   facebook  168 — a comment can be answered in public for as long as it
    #                   stands; the private reply to it is allowed for 7 days
    #   tiktok    48  — TikTok's business-messaging window
    commitment_lapse_hours_by_channel: str = "whatsapp:24,messenger:168,instagram:168,facebook:168,tiktok:48"
    # A person commenting many times under one post: this many full model
    # replies a day; beyond it, a bare price ask still gets the free priced
    # line on an identified post and anything else the warm canned line.
    meta_comment_person_cap: int = 6
    # ── Daily AI spend ceiling (services/ai_budget) — the cost-surprise breaker.
    # Metered per UTC day. Past the soft budget, main-model turns downgrade to
    # tier2_model_light; past the hard stop, agent turns refuse before buying a
    # token (customers get the hold line, the team gets flags, /api/health says
    # "budget") and it self-clears at midnight UTC. Both are set well ABOVE a
    # normal day on purpose — a breaker, not a target. 0 disables a rung.
    ai_daily_budget_usd: float = 40.0
    ai_daily_stop_usd: float = 60.0
    # Team-facing translations (services/translate): a gray English line under
    # foreign-language messages in the dashboard thread — the customer's AND
    # Neema's mirrored-language replies — plus the reply box's translate-to-
    # their-language toggle. Lazy, batched on the light model, cached on the
    # message row forever, budget-aware, never customer-visible.
    translate_for_team: bool = True
    tier2_memory: bool = True        # cross-conversation customer memory (facts + past orders)
    tier2_vision: bool = True         # let the agent SEE product photos natively (Claude vision)
    # The model that identifies a POST's product from its photo — once per post,
    # cached, so the strongest read is worth its few cents. Empty = tier2_model.
    tier2_model_vision: str = ""
    # The photo check (services/photo_check, owner 2026-10-29): every customer
    # photo is compared with what we sell — AI-made designs, extra embroidery
    # and anything far from our range go to a person. "shadow" runs and records
    # every check but changes nothing (the owner's first week, reviewed in
    # Reports → Photo checks); "live" refers; "off" skips it.
    photo_check_mode: str = "shadow"
    # The model that reads a customer photo — once per image, cached. Empty =
    # tier2_model_vision, then tier2_model.
    photo_check_model: str = ""
    # The catalogue photo guard (services/catalog_photo_guard, owner 2026-12-07:
    # "don't mix up the chasubles with cassocks"): each hub photo is read once
    # for the kind of item it shows; a photo that cannot be its product (a
    # chasuble on "White Cassock") is left out of cards and staff are told.
    # "live" leaves it out; "shadow" only tells; "off" skips the reading.
    catalog_photo_guard: str = "live"
    # The finish of a catalogue photo (owner, 2026-12-14: a customer who chose
    # the gold tray was sent the silver tray's photos, some with gold trays in
    # them). For goods whose name states one finish (gold, silver, wooden),
    # each photo is read once; one that shows another finish, or two side by
    # side, is recorded. "shadow" records and sends as before; "live" leaves
    # those photos out and tells staff; "off" skips the reading.
    catalog_photo_finish: str = "shadow"
    # How many photos of ONE product a card may bring: the hub's primary and
    # the next ones in the hub's own order (owner, 2026-12-14: "make it four").
    product_photos_max: int = 4
    # A general question about one kind ("do you have trays?") shows the main
    # photo of every product of that kind (owner, 2026-12-14), cheapest first,
    # up to this many: one Messenger carousel holds ten.
    product_range_max: int = 10
    # An alternative to the item on the customer's order (the same item in
    # another finish or colour) is sent only on the customer's own words
    # asking for it. "live", "shadow" (count it, send as before), "off".
    chosen_item_guard: str = "live"
    # MoneyGram / Western Union (services/transfer_details, owner 2026-12-07):
    # a customer abroad who chooses either, with an order placed, is sent the
    # owner's instructions word for word. Empty = the owner's text in the code.
    transfer_details_enabled: bool = True
    transfer_instructions: str = ""
    # The cassock ladder (owner, 2026-10-30): a cassock priced alone is followed
    # by a second message with the Cassock Set and the Cope & Cassock Set, each
    # at its hub price (services/cassock_ladder). The two hub rows, by slug.
    cassock_ladder: bool = True
    # ── Call recording + transcription (self-hosted Whisper = zero marginal cost) ──
    # Audio is recorded in the agent's browser (both sides mixed) and uploaded on
    # hangup — free. Transcription runs on OUR box via faster-whisper (no per-call
    # API cost); swap to a cloud provider later by flipping whisper_provider.
    # A missed inbound call gets one WhatsApp / Messenger message and the chat
    # is flagged for a person (services/missed_call.py). Off by default: it
    # messages the customer.
    missed_call_message_enabled: bool = False
    missed_call_message: str = ("Sorry we missed your call \U0001F64F A member of our team will "
                                "call you back shortly — or tell us here how we can help.")
    missed_call_message_cooldown_h: int = 6
    call_recording_enabled: bool = True    # let the softphone record calls (browser-side)
    whisper_enabled: bool = False          # can we transcribe at all (provider installed/configured)
    whisper_auto: bool = False             # auto-transcribe every call on hangup vs. on-demand only
    whisper_provider: str = "faster_whisper"  # "faster_whisper" (self-hosted, free) | "openai" | "groq"
    whisper_model: str = "base"            # base (light) | small | medium — bigger = better Swahili, slower
    whisper_compute_type: str = "int8"     # ctranslate2 compute type for faster-whisper on CPU
    groq_api_key: str = ""                 # only used when whisper_provider="groq"
    # ── The transcription engine (services/transcribe.py) ─────────────────────
    # One engine for every voice note (WhatsApp / Messenger / Instagram) and
    # every call recording. whisper_enabled is the master switch for ALL of it;
    # whisper_provider picks the backend. Production runs "openai" (the image
    # has no faster-whisper); the switch lives in docker-compose.vps.yml.
    # Model (cycle 4, 2026-10-05): gpt-4o-transcribe — OpenAI's most accurate
    # speech model on the low-resource languages our customers speak (Swahili,
    # code-mixed Sheng) at the same $0.006/min as whisper-1. whisper-1 stays
    # selectable (it returns the detected language itself); the language is
    # otherwise detected from the words by the translation pass.
    transcribe_model: str = "gpt-4o-transcribe"
    # ── A customer's video (services/video_notes; owner, 2026-12-14) ──────────
    # Read as a few stills tiled into ONE picture (it rides in the turn like a
    # photo) plus the sound of the first minute through the voice-note engine.
    # VIDEO_READING=false: as before, Neema asks for a photo and the team is
    # flagged. The ceiling is paid reads a day; a file seen before is free.
    video_reading: bool = True
    video_read_daily_cap: int = 150
    video_read_max_seconds: int = 60
    video_read_max_bytes: int = 64_000_000      # WhatsApp's own video limit is 16 MB
    # The video library (services/video_library): what a read learns is kept
    # for good and a video on record is answered from it. A description of
    # what the video shows is written once per new video (one light vision
    # call); VIDEO_DESCRIBE=false keeps stills and words only. A video on
    # record is answered from its description without sending its stills to
    # the model again; VIDEO_REPEAT_SHOWS_STILLS=true sends them each time.
    video_describe: bool = True
    video_repeat_shows_stills: bool = False
    # A clip that only LOOKS like a video on record (an edited or re-encoded
    # copy) is a candidate for staff review, never an answer, until this is
    # turned on after validation with Bethany House's own approved clips. Even
    # then a look never establishes a product variant and never borrows the
    # record's soundtrack: its own sound is read on its own.
    video_lookalike_match: bool = False
    # The money a first read may spend (USD, UTC day), RESERVED in the
    # database before any provider is called. Each read reserves
    # VIDEO_READ_COST_USD; the day's cap is VIDEO_READ_DAILY_CAP of those
    # unless VIDEO_READ_BUDGET_USD is set. A reservation that cannot be
    # verified defers the read: nothing is paid for blind.
    video_read_cost_usd: float = 0.02
    video_read_budget_usd: float = 0.0
    # How long one paid read holds its job before a retry may reconcile it.
    video_read_lease_seconds: int = 120
    video_read_max_attempts: int = 2
    # ── Durable product and campaign records (services/product_records) ──────
    # A reel staff registered — linked to an exact Hub variant, with an
    # approved description — answers a shared post, link, VID reference or the
    # file itself from the record, with today's Hub terms, an approved
    # campaign, or the customer's confirmed quote. Customer-facing: off until
    # the owner turns it on. Staff registration works either way.
    product_records: bool = False
    # The vocabulary hint sent as the provider's prompt. None = the built-in
    # bilingual trade list (services/transcribe.VOCABULARY); "" = send none.
    transcribe_vocabulary: str | None = None
    groq_transcribe_model: str = "whisper-large-v3"
    # Daily ceiling on transcription spend (USD, UTC day). Reserved BEFORE each
    # provider call and refunded on failure, so concurrent notes can't overrun
    # it. ~40x a normal day (≈4 audio-minutes/day ≈ $0.03). 0 = no ceiling.
    transcribe_daily_cap_usd: float = 3.0
    transcribe_voice_max_seconds: int = 600     # a voice note longer than 10 min is refused (abuse/cost)
    transcribe_call_max_seconds: int = 3600     # a call longer than an hour is refused
    transcribe_max_bytes: int = 60_000_000      # raw file ceiling (the recording upload cap is 60 MB)
    transcribe_chunk_seconds: int = 600         # long audio is sent in 10-minute pieces
    transcribe_timeout_seconds: int = 90        # per provider request
    transcribe_retries: int = 2                 # extra attempts on timeout / 429 / 5xx (backoff 1s, 4s)
    # How many transcriptions run at once per worker (decode + provider). The
    # provider call is blocking HTTP on the shared default thread pool: a
    # burst left unbounded parked every other to_thread caller in the app
    # (measured, cycle 7: 9.2 s wait during a 40-note burst on 8 threads).
    transcribe_concurrency: int = 4
    transcribe_silence_db: float = -50.0        # peak below this = silence; never sent to a provider
    # English under a non-English voice note (Swahili included — spoken Sheng
    # is harder to skim than written Swahili). Light model, once per note.
    transcribe_translate: bool = True

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors(cls, v):
        if isinstance(v, list):
            return v
        if isinstance(v, str):
            v = v.strip()
            if not v:
                return ["http://localhost:3000"]
            if v.startswith("["):
                import json
                return json.loads(v)
            # comma-separated fallback: http://a.com,http://b.com
            return [o.strip() for o in v.split(",") if o.strip()]
        return v

settings = Settings()
