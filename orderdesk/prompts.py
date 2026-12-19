"""Drafts the Gemini prompt from an order, and refuses prompts that name the client.

Plan v0.5 section 09, rule 06: no client or venue name goes into a prompt.
"""

from __future__ import annotations

import re

# Lyria sets length and vocals through the prompt text (Gemini API music docs, read
# 29 Nov 2026). A full take gives conform more material to find a seamless stretch in.
INSTRUMENTAL = "Instrumental only, no vocals."

ROLE_WORDS = {
    "bed": "a steady sustained harmonic bed",
    "sub": "a soft, low, sustained sub-bass foundation",
    "pulse": "a subtle, gentle rhythmic pulse",
    "lead": "a sparse, slow melodic line",
    "air": "a light, airy high texture",
}

MODELS = {
    # model id: (label, USD per take). Gemini API pricing page, read 1 Dec 2026: USD 0.08 per
    # song for Lyria 3 Pro Preview, USD 0.04 for the 30 s clip. Batches made with a model no
    # longer listed here (lyria-3.5 before 1 Dec 2026) keep their id and recorded cost.
    "lyria-3-pro-preview": ("Full take, about two minutes", 0.08),
    "lyria-3-clip-preview": ("30 second clip", 0.04),
}


def draft(order: dict, cards: list[dict]) -> str:
    parts: list[str] = []
    vibe = (order.get("vibe") or "").strip()
    if vibe:
        parts.append(vibe.rstrip(".") + ".")
    key = (order.get("musical_key") or "").strip()
    tempo = order.get("tempo_bpm")
    if key and tempo:
        parts.append(f"In {key}, at {tempo:g} BPM.")
    elif key:
        parts.append(f"In {key}.")
    elif tempo:
        parts.append(f"At {tempo:g} BPM.")
    layers = []
    for c in cards:
        words = ROLE_WORDS.get(c["role"], c["role"])
        instruments = (c.get("instruments") or "").strip()
        layers.append(f"{words} ({instruments})" if instruments else words)
    if layers:
        parts.append("Layers: " + "; ".join(layers) + ".")
    parts.append(
        "Calm and continuous, with no sudden changes, no drops and no fade in or out, "
        "so any stretch can loop."
    )
    parts.append("Dry, with little reverb.")
    parts.append(INSTRUMENTAL)
    return " ".join(parts)


def layers_without_instruments(cards: list[dict]) -> list[str]:
    """The roles whose card names no instrument: the draft can only describe them in general
    words. Such a draft was stopped by Lyria's copyright check on 10 Dec 2026; the same order
    went through once the producer named an instrument for each layer."""
    return [c["role"] for c in cards if not (c.get("instruments") or "").strip()]


def names_in_prompt(prompt: str, names: list[str]) -> list[str]:
    """Return the protected names that appear in the prompt (case and spacing ignored)."""
    found = []
    squashed = re.sub(r"\s+", " ", prompt).lower()
    for n in names:
        n2 = re.sub(r"\s+", " ", (n or "").strip()).lower()
        if len(n2) >= 2 and re.search(r"(?<!\w)" + re.escape(n2) + r"(?!\w)", squashed):
            found.append(n.strip())
    return found


# For a past batch whose model is no longer listed: count it at the highest price, so a cap
# never undercounts.
UNLISTED_PRICE = max(price for _, price in MODELS.values())


def price(model: str) -> float:
    return MODELS[model][1] if model in MODELS else UNLISTED_PRICE


def label(model: str) -> str:
    return MODELS[model][0] if model in MODELS else f"{model} (no longer offered)"


def cost(model: str, n_takes: int) -> float:
    return round(price(model) * n_takes, 2)
