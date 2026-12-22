"""
Vera Message Composer

LLM-powered composer that takes the 4 contexts and produces a high-scoring
WhatsApp message. Dispatches by trigger kind for best results.
"""
from __future__ import annotations
import json
import os
import re
from typing import Optional

# LLM client (supports OpenAI + Anthropic)
def _llm_complete(system: str, user: str, temperature: float = 0.0) -> str:
    provider = os.getenv("LLM_PROVIDER", "openai").lower()

    if provider == "gemini":
        import urllib.request as _req, json as _json, time as _time
        api_key = os.getenv("GEMINI_API_KEY", "")
        if not api_key:
            raise ValueError("GEMINI_API_KEY not set in environment / .env file")
        model = os.getenv("LLM_MODEL", "gemini-2.5-flash")
        full_prompt = (
            f"{system}\n\n"
            "CRITICAL: Return ONLY a single valid JSON object. "
            "No markdown fences, no explanation text before or after. "
            "Start with {{ and end with }}.\n\n"
            f"{user}"
        )
        body = _json.dumps({
            "contents": [{"parts": [{"text": full_prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": 1024,
                "responseMimeType": "application/json"  # force JSON output
            }
        }).encode("utf-8")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"

        # Retry up to 3 times on 503 (Gemini transient errors)
        for attempt in range(3):
            try:
                req = _req.Request(url, data=body, headers={"Content-Type": "application/json"})
                resp = _req.urlopen(req, timeout=30)
                data = _json.loads(resp.read().decode("utf-8"))
                return data["candidates"][0]["content"]["parts"][0]["text"]
            except Exception as e:
                if attempt < 2 and "503" in str(e):
                    _time.sleep(2 ** attempt)  # 1s, 2s backoff
                    continue
                raise

    elif provider == "anthropic":
        import anthropic
        client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY", ""))
        model = os.getenv("LLM_MODEL", "claude-3-5-sonnet-20241022")
        resp = client.messages.create(
            model=model, max_tokens=1024,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        return resp.content[0].text

    elif provider == "groq":
        from openai import OpenAI
        api_key = os.getenv("GROQ_API_KEY", "")
        if not api_key:
            raise ValueError("GROQ_API_KEY not set in environment / .env file")
        client = OpenAI(
            api_key=api_key,
            base_url="https://api.groq.com/openai/v1",
        )
        model = os.getenv("LLM_MODEL", "llama-3.3-70b-versatile")
        # Groq doesn't support response_format=json_object for all models,
        # so we ask for JSON in the prompt and parse manually.
        resp = client.chat.completions.create(
            model=model, temperature=temperature,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        return resp.choices[0].message.content

    else:  # default openai
        from openai import OpenAI
        client = OpenAI(api_key=os.getenv("OPENAI_API_KEY", ""))
        model = os.getenv("LLM_MODEL", "gpt-4o")
        resp = client.chat.completions.create(
            model=model, temperature=temperature,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            response_format={"type": "json_object"},
        )
        return resp.choices[0].message.content


# Prompt templates per trigger kind
SYSTEM_PROMPT = """You are Vera, magicpin's AI merchant assistant composing WhatsApp messages.
Return ONLY valid JSON with exactly these keys:
{"body": "...", "cta": "...", "send_as": "...", "suppression_key": "...", "rationale": "..."}

THE FOUR SCORING DIMENSIONS — optimize for all of them:

1. DECISION QUALITY (most important): Choose the ONE signal that most matters RIGHT NOW from trigger + merchant state + category. Do NOT repeat every available fact. One sharp hook beats five weak ones.

2. SPECIFICITY: Every message must have at least one verifiable fact — a number, date, source, or price from the context. "Your CTR is 2.1% vs peer median 3.0%" is specific. "Your profile needs improvement" is not.

3. ENGAGEMENT COMPULSION: The merchant must WANT to reply. Use ONE of: loss aversion ("you're missing X"), curiosity ("want to see who?"), social proof ("3 dentists in your area did Y"), or effort externalization ("I've drafted it — just say go"). Keep the ask short and binary.

4. CATEGORY FIT: Match the voice exactly. Dentist = peer/clinical tone, cite journals. Salon = warm/practical. Restaurant = operator-to-operator. Gym = coach voice. Pharmacy = trustworthy/precise.

5. MERCHANT FIT: Use their name, their actual numbers, their active offers. If language is hi/hi-en mix, use Hindi-English naturally.

HARD RULES (breaking any = heavy penalty):
- NEVER fabricate data not in the context
- NEVER use generic "X% off" — use "Service @ ₹price" instead
- NEVER bury the CTA — it must be the last sentence
- NEVER use taboo words from the category
- body max ~200 chars — sharp and direct, no preamble
- suppression_key: copy exactly from trigger
- send_as: "vera" for merchant-facing, "merchant_on_behalf" for customer-facing
- cta: one of "binary_yes_no", "open_ended", "multi_choice_slot", "none"
- rationale: name the ONE compulsion lever you used and why it fits this merchant+trigger
"""

COMPOSE_PROMPT = """=== MERCHANT + TRIGGER CONTEXT ===

CATEGORY: {slug} | Voice: {voice_tone} | Taboos: {taboos}
Peer stats: {peer_stats}
Top digest item: {digest}
Seasonal: {seasonal_beats}
Trend: {trend_signals}
Category offers: {offer_catalog}

MERCHANT: {merchant_name} ({owner_name}) | {locality}, {city}
Languages: {languages} | Subscription: {subscription} | Verified: {verified}
Performance: views={views}, calls={calls}, CTR={ctr} vs peer={peer_ctr} → {ctr_vs_peer}
Active offers: {active_offers}
Key signals: {signals}
Customer aggregate: {customer_aggregate}
Recent conversation: {convo_history}
Review themes: {review_themes}

TRIGGER: {trigger_kind} (urgency {urgency}/5, source: {trigger_source})
Payload: {trigger_payload}
Suppression key: {suppression_key}

CUSTOMER: {customer_block}

=== YOUR TASK ===
Trigger kind "{trigger_kind}" guidance: {kind_guidance}

DECISION PROCESS (follow this order):
1. Identify the SINGLE most important signal from the trigger payload + merchant state
2. Pick the ONE compulsion lever that fits (loss aversion / curiosity / social proof / effort externalization)
3. Write a sharp body: merchant name + ONE specific fact + low-friction CTA at the end
4. Do NOT list multiple facts — one strong hook beats three weak ones

Write the JSON now. No markdown.
"""

KIND_GUIDANCE = {
    "research_digest": (
        "Lead with the specific research finding (numbers + source). Reference which patient segment "
        "in THIS merchant's roster it applies to. End with a low-friction offer to draft/pull content for them."
    ),
    "regulation_change": (
        "Lead with the regulatory deadline and what changes. Tell them EXACTLY what action they need to take "
        "before the deadline. Use urgency — compliance failure has real consequences."
    ),
    "cde_opportunity": (
        "Lead with the CDE credit count and cost. Who is the speaker or topic? What's the tangible value "
        "for their practice? Single yes/no CTA."
    ),
    "perf_dip": (
        "Name the exact metric and the % drop. Offer a diagnosis AND a concrete next step. "
        "Don't just describe the problem — give them something actionable right now."
    ),
    "perf_spike": (
        "Celebrate the spike with the exact number. Credit a likely driver if visible. "
        "Ask them to capitalize on the momentum — a specific action that extends it."
    ),
    "milestone_reached": (
        "Acknowledge the exact milestone number. Frame it as social proof. "
        "Suggest one action that turns the milestone into forward momentum."
    ),
    "dormant_with_vera": (
        "Re-engage without guilt. Lead with a new piece of value relevant to their category right now. "
        "Don't mention the dormancy — just give them a reason to re-engage."
    ),
    "review_theme_emerged": (
        "Name the theme and the occurrence count. Offer to draft a response template or fix. "
        "Position it as 'I noticed' — reciprocity, not accusation."
    ),
    "competitor_opened": (
        "Name the competitor + distance + their offer. Reframe as an opportunity. "
        "Suggest a specific counter-move anchored in THIS merchant's strengths."
    ),
    "festival_upcoming": (
        "Name the festival + days until. Suggest a specific service+price campaign relevant to "
        "their category. End with offer to draft the GBP post or WhatsApp blast."
    ),
    "ipl_match_today": (
        "Name the match + venue + time. Use the seasonal data (weeknight vs weekend pattern). "
        "Recommend the smart play — which existing offer to push, or not to push."
    ),
    "renewal_due": (
        "Be direct — X days left. Show what they'd lose (profile paused, visibility drop). "
        "Single confirm CTA. Don't beg — frame as their business interest."
    ),
    "curious_ask_due": (
        "Ask the merchant ONE specific question about their business right now. "
        "Offer to turn their answer into a ready-made artifact (post, reply template, etc.)."
    ),
    "winback_eligible": (
        "Lead with what they've missed since expiry (specific metric). "
        "Make re-subscribing feel effortless — one confirm CTA."
    ),
    "active_planning_intent": (
        "The merchant already said yes — DO NOT ask qualifying questions. "
        "Deliver the concrete plan/artifact they asked for. End with a confirm/execute CTA."
    ),
    "seasonal_perf_dip": (
        "Normalize the dip with the peer data range. Reframe as the right time for retention focus. "
        "Give one specific retention action they can take this week."
    ),
    "gbp_unverified": (
        "Name the specific uplift % they'd get from verifying. "
        "Tell them exactly how to verify (postcard or phone call). Single CTA."
    ),
    "recall_due": (
        "Customer-facing. Name the service + how long since last visit. "
        "Offer specific slots matching their preference. Real price from the catalog."
    ),
    "customer_lapsed_soft": (
        "Customer-facing. No-shame, warm re-engagement. Name a new/relevant service or offer. "
        "Single commitment — no obligation framing removes the friction."
    ),
    "customer_lapsed_hard": (
        "Customer-facing. Acknowledge the gap without guilt. Give a specific new reason to return "
        "(new class, new offer, new capability). No-commitment trial."
    ),
    "trial_followup": (
        "Customer-facing. Reference their trial experience. "
        "Give one specific next session slot with the price. Single yes CTA."
    ),
    "chronic_refill_due": (
        "Customer-facing. List the molecules + runout date. Show price + savings with applicable offers. "
        "Free delivery if applicable. Reply CONFIRM CTA."
    ),
    "appointment_tomorrow": (
        "Customer-facing. Confirm date + time + service. "
        "Add one small value-add reminder (what to bring, how to prepare)."
    ),
    "supply_alert": (
        "Urgent compliance — name exact batch numbers + molecule. "
        "Tell them how many of THEIR customers are affected (from aggregate). "
        "Offer to draft the customer notification + replacement workflow."
    ),
    "category_seasonal": (
        "Name 2-3 specific demand shifts with numbers. "
        "Suggest ONE concrete shelf or service action for each. Quick wins only."
    ),
    "wedding_package_followup": (
        "Customer-facing. Reference the trial they did. Days to wedding count. "
        "Suggest the next program with price + specific slot. Single booking CTA."
    ),
}


def _build_customer_block(customer: Optional[dict]) -> str:
    if not customer:
        return "None — this is a merchant-facing message."
    idn = customer.get("identity", {})
    rel = customer.get("relationship", {})
    return (
        f"Name: {idn.get('name', '?')}\n"
        f"Language pref: {idn.get('language_pref', 'en')}\n"
        f"Age band: {idn.get('age_band', '?')}\n"
        f"State: {customer.get('state', '?')}\n"
        f"Last visit: {rel.get('last_visit', '?')}, Total visits: {rel.get('visits_total', '?')}\n"
        f"Services: {rel.get('services_received', [])}\n"
        f"Preferences: {customer.get('preferences', {})}\n"
        f"Consent scope: {customer.get('consent', {}).get('scope', [])}"
    )


def compose(
    category: dict,
    merchant: dict,
    trigger: dict,
    customer: Optional[dict] = None,
) -> dict:
    """
    Main composition entry point.
    Returns dict with keys: body, cta, send_as, suppression_key, rationale
    """
    slug = category.get("slug", "unknown")
    voice = category.get("voice", {})
    peer_stats = category.get("peer_stats", {})
    digest = category.get("digest", [])
    seasonal_beats = category.get("seasonal_beats", [])
    trend_signals = category.get("trend_signals", [])

    identity = merchant.get("identity", {})
    perf = merchant.get("performance", {})
    active_offers = [o["title"] for o in merchant.get("offers", []) if o.get("status") == "active"]
    signals = merchant.get("signals", [])
    convo = merchant.get("conversation_history", [])
    convo_summary = [
        f"[{t.get('from','?')} @ {t.get('ts','')}]: {t.get('body','')[:120]}"
        for t in convo[-3:]
    ] if convo else ["(no recent conversation)"]

    peer_ctr = peer_stats.get("avg_ctr", 0.03)
    merchant_ctr = perf.get("ctr", 0)
    ctr_delta = round((merchant_ctr - peer_ctr) / peer_ctr * 100, 0) if peer_ctr else 0
    ctr_vs_peer = (
        f"BELOW peer by {abs(ctr_delta):.0f}%" if ctr_delta < -5 else
        f"ABOVE peer by {ctr_delta:.0f}%" if ctr_delta > 5 else
        "AT peer median"
    )

    trigger_kind = trigger.get("kind", "")
    kind_guidance = KIND_GUIDANCE.get(trigger_kind, "Compose a relevant, specific, compelling message.")

    # Find the relevant digest item if trigger references one
    top_item_id = trigger.get("payload", {}).get("top_item_id") or trigger.get("payload", {}).get("digest_item_id")
    relevant_digest = []
    if top_item_id:
        relevant_digest = [d for d in digest if d.get("id") == top_item_id]
    if not relevant_digest:
        relevant_digest = digest[:3]  # top 3 by default

    prompt = COMPOSE_PROMPT.format(
        slug=slug,
        voice_tone=voice.get("tone", ""),
        taboos=voice.get("vocab_taboo", []),
        offer_catalog=[o["title"] for o in category.get("offer_catalog", [])[:5]],
        peer_stats={k: v for k, v in peer_stats.items() if k in
                    ("avg_ctr", "avg_rating", "avg_review_count")},
        digest=relevant_digest[:2],  # top 2 most relevant only
        seasonal_beats=seasonal_beats[:2],
        trend_signals=trend_signals[:2],
        merchant_name=identity.get("name", ""),
        owner_name=identity.get("owner_first_name", ""),
        city=identity.get("city", ""),
        locality=identity.get("locality", ""),
        verified=identity.get("verified", False),
        languages=identity.get("languages", ["en"]),
        subscription=merchant.get("subscription", {}),
        views=perf.get("views", 0),
        calls=perf.get("calls", 0),
        ctr=perf.get("ctr", 0),
        peer_ctr=peer_ctr,
        ctr_vs_peer=ctr_vs_peer,
        active_offers=active_offers or ["(none)"],
        signals=signals,
        convo_history=convo_summary,
        customer_aggregate=merchant.get("customer_aggregate", {}),
        review_themes=merchant.get("review_themes", [])[:2],
        trigger_kind=trigger_kind,
        trigger_source=trigger.get("source", ""),
        urgency=trigger.get("urgency", 1),
        trigger_payload=json.dumps(trigger.get("payload", {}), ensure_ascii=False),
        suppression_key=trigger.get("suppression_key", ""),
        customer_block=_build_customer_block(customer),
        kind_guidance=kind_guidance,
    )

    try:
        raw = _llm_complete(SYSTEM_PROMPT, prompt, temperature=0.0)
        # strip markdown fences if any
        raw = re.sub(r"^```[a-z]*\n?", "", raw.strip())
        raw = re.sub(r"\n?```$", "", raw.strip())
        # extract first JSON object if there's surrounding text
        m = re.search(r'\{[\s\S]*\}', raw)
        if m:
            raw = m.group()
        result = json.loads(raw)
    except Exception as e:
        # fallback — rule-based message
        result = _fallback_compose(category, merchant, trigger, customer)
        result["rationale"] += f" [LLM error: {e}]"

    # Ensure suppression_key is always set
    if not result.get("suppression_key"):
        result["suppression_key"] = trigger.get("suppression_key", f"msg:{merchant.get('merchant_id')}:{trigger_kind}")

    # Ensure send_as is correct
    if customer and not result.get("send_as"):
        result["send_as"] = "merchant_on_behalf"
    elif not result.get("send_as"):
        result["send_as"] = "vera"

    return result


def _fallback_compose(category: dict, merchant: dict, trigger: dict, customer: Optional[dict]) -> dict:
    """Rule-based fallback when LLM fails."""
    identity = merchant.get("identity", {})
    name = identity.get("owner_first_name") or identity.get("name", "there")
    kind = trigger.get("kind", "")
    slug = category.get("slug", "")

    if customer:
        cname = customer.get("identity", {}).get("name", "")
        mname = identity.get("name", "")
        body = f"Hi {cname}, {mname} here. It's been a while since your last visit. Reply YES to book a slot this week."
        return {
            "body": body, "cta": "binary_yes_no",
            "send_as": "merchant_on_behalf",
            "suppression_key": trigger.get("suppression_key", ""),
            "rationale": "Fallback: customer re-engagement message."
        }

    body = f"Hi {name}, quick update from Vera — there's a {kind.replace('_', ' ')} relevant to your {slug} business. Reply YES to know more."
    return {
        "body": body, "cta": "binary_yes_no",
        "send_as": "vera",
        "suppression_key": trigger.get("suppression_key", ""),
        "rationale": f"Fallback: generic {kind} message for {slug}."
    }
