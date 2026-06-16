from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from app.models.travel_request import TravelRequest
from app.tools.openai_runtime import demo_fallback_enabled, generate_json


KNOWN_STYLES = ["relaxed", "adventure", "luxury", "budget", "balanced"]

INTEREST_TERMS = {
    "food": ["food", "essen", "restaurant", "restaurants", "cafe", "cafes"],
    "gaming": ["gaming", "game", "games", "nintendo", "playstation", "arcade"],
    "anime": ["anime", "manga"],
    "culture": ["culture", "kultur", "kunst", "gallery", "galerie"],
    "history": ["history", "geschichte", "historie", "historic", "museum"],
    "local spots": ["local spots", "lokale spots", "lokal", "local", "viertel"],
    "nightlife": ["nightlife", "club", "clubs", "party", "bar"],
    "nature": ["nature", "natur", "park", "hiking", "wandern", "strand"],
    "shopping": ["shopping", "shops", "boutique", "markt", "markets"],
    "sport": ["sport", "sports", "stadium", "stadion"],
    "luxury": ["luxury", "luxus"],
    "adventure": ["adventure", "abenteuer"],
}

INTEREST_ALIASES = {
    "essen": "food",
    "geschichte": "history",
    "historie": "history",
    "kultur": "culture",
    "lokale spots": "local spots",
    "lokal": "local spots",
    "natur": "nature",
    "luxus": "luxury",
}


def parse_travel_request(text: str, fallback: TravelRequest) -> TravelRequest:
    """Parse a natural language travel request into structured fields."""
    if not text.strip():
        return fallback

    if not demo_fallback_enabled():
        data = generate_json(
            system_prompt=(
                "Extract a travel request as strict JSON. "
                "Use keys: destination, duration_days, budget, interests, avoid, travel_style. "
                "Put disliked things into avoid, not into interests. "
                "German phrases like 'hasst Essen', 'mag kein Essen', 'keine Restaurants', "
                "or 'ohne Food' mean avoid includes 'food' and 'restaurants'. "
                "travel_style must be one of balanced, relaxed, adventure, luxury, budget. "
                "German phrases like 'keinen stressigen Plan', 'nicht stressig', "
                "or 'entspannt' mean travel_style='relaxed'. "
                "If a field is missing, use the provided fallback."
            ),
            payload={
                "request": text,
                "fallback": {
                    "destination": fallback.destination,
                    "duration_days": fallback.duration_days,
                    "budget": fallback.budget,
                    "interests": fallback.interests,
                    "avoid": fallback.avoid,
                    "travel_style": fallback.travel_style,
                },
            },
            model_env="OPENAI_REQUEST_MODEL",
        )
        avoid = _parse_avoid(text) or _as_string_list(data.get("avoid")) or fallback.avoid
        return TravelRequest(
            destination=str(data.get("destination") or fallback.destination),
            duration_days=_parse_int(data.get("duration_days"), fallback.duration_days, minimum=1, maximum=14),
            budget=_parse_float(data.get("budget"), fallback.budget),
            interests=_remove_avoided_interests(
                _normalize_interests(data.get("interests") or fallback.interests),
                avoid,
            ),
            avoid=sorted(set(_normalize_interests(avoid))),
            travel_style=_parse_style(text) or _normalize_style(data.get("travel_style"), fallback.travel_style),
        )

    avoid = _parse_avoid(text) or fallback.avoid
    return TravelRequest(
        destination=_parse_destination(text) or fallback.destination,
        duration_days=_parse_days(text) or fallback.duration_days,
        budget=_parse_budget(text) or fallback.budget,
        interests=_remove_avoided_interests(_normalize_interests(_parse_interests(text) or fallback.interests), avoid),
        avoid=sorted(set(_normalize_interests(avoid))),
        travel_style=_parse_style(text) or fallback.travel_style,
    )


def _parse_destination(text: str) -> str | None:
    patterns = [
        r"nach\s+([A-Z][A-Za-z\- ]+?)(?:,| mit| fuer| f\u00fcr| budget|$)",
        r"in\s+([A-Z][A-Za-z\- ]+?)(?:,| mit| fuer| f\u00fcr| budget|$)",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return match.group(1).strip()
    return None


def _parse_days(text: str) -> int | None:
    match = re.search(r"(\d{1,2})\s*(tage|tag|days|day)", _normalize_text(text))
    if not match:
        return None
    return max(1, min(int(match.group(1)), 14))


def _parse_budget(text: str) -> float | None:
    lower = _normalize_text(text)
    match = re.search(r"(\d{2,5})\s*(eur|euro)", lower)
    if not match:
        match = re.search(r"budget\s*(?:von|:)?\s*(\d{2,5})", lower)
    return float(match.group(1)) if match else None


def _parse_interests(text: str) -> list[str]:
    lower = _normalize_text(text)
    found: list[str] = []
    for interest, terms in INTEREST_TERMS.items():
        if any(_contains_term(lower, term) for term in terms):
            found.append(interest)
    return found


def _parse_avoid(text: str) -> list[str]:
    lower = _normalize_text(text)
    avoid: list[str] = []
    dislike_prefix = r"(hasst|hasse|mag kein|mag keine|keine|kein|ohne)"
    if re.search(fr"{dislike_prefix}\s+(essen|food|restaurants?|cafes?)", lower):
        avoid.extend(["food", "restaurants", "cafes"])
    if re.search(fr"{dislike_prefix}\s+(museen|museum|museums)", lower):
        avoid.extend(["museums"])
    if re.search(fr"{dislike_prefix}\s+(clubs?|nightlife|party)", lower):
        avoid.extend(["nightlife", "clubs"])
    return sorted(set(avoid))


def _remove_avoided_interests(interests: list[str], avoid: list[str]) -> list[str]:
    avoid_text = " ".join(avoid).lower()
    filtered: list[str] = []
    for interest in interests:
        normalized = str(interest).strip().lower()
        if not normalized:
            continue
        if normalized == "food" and any(term in avoid_text for term in ["food", "restaurant", "cafe"]):
            continue
        if normalized in avoid_text:
            continue
        filtered.append(normalized)
    return sorted(set(filtered))


def _normalize_interests(interests: object) -> list[str]:
    normalized: list[str] = []
    for interest in _as_string_list(interests):
        value = interest.strip().lower()
        if not value:
            continue
        normalized.append(INTEREST_ALIASES.get(value, value))
    return sorted(set(normalized))


def _parse_style(text: str) -> str | None:
    lower = _normalize_text(text)
    if "nicht stressig" in lower or "keinen stressigen" in lower or "entspannt" in lower:
        return "relaxed"
    for style in KNOWN_STYLES:
        if _contains_term(lower, style):
            return style
    return None


def _normalize_style(value: object, fallback: str) -> str:
    normalized = str(value or "").strip().lower()
    return normalized if normalized in KNOWN_STYLES else fallback


def _parse_int(value: object, fallback: int, *, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = fallback
    return max(minimum, min(parsed, maximum))


def _parse_float(value: object, fallback: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _as_string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in re.split(r"[,;\n]+", value) if item.strip()]
    if isinstance(value, Iterable):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _contains_term(text: str, term: str) -> bool:
    normalized = _normalize_text(term)
    if " " in normalized:
        return normalized in text
    return bool(re.search(fr"\b{re.escape(normalized)}\b", text))


def _normalize_text(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value).lower())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return " ".join(text.split())
