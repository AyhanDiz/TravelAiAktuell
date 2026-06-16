from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from app.models.preference_source import PreferenceSource
from app.models.user_profile import UserProfile
from app.tools.openai_runtime import demo_fallback_enabled, generate_json


ALLOWED_BUDGET_PREFERENCES = {"low", "medium", "high"}
ALLOWED_TRAVEL_STYLES = {"balanced", "relaxed", "adventure", "luxury", "budget"}

INTEREST_KEYWORDS = {
    "street food": ["street food", "food market", "tapas", "ramen", "sushi", "essen"],
    "food": ["food", "restaurant", "cafe", "bar", "kueche", "kuche"],
    "gaming": ["gaming", "game", "games", "nintendo", "playstation", "arcade"],
    "anime": ["anime", "manga", "japan", "tokio", "tokyo"],
    "local culture": ["local culture", "lokal", "local", "neighborhood", "viertel"],
    "nightlife": ["nightlife", "club", "bar", "party"],
    "nature": ["nature", "natur", "park", "hiking", "wandern", "beach", "strand"],
    "history": ["history", "museum", "historic", "geschichte"],
}

AVOID_KEYWORDS = {
    "tourist traps": [
        "tourist trap",
        "touristenfalle",
        "touristische falle",
        "zu touristisch",
        "touristy",
    ],
    "luxury travel": ["luxury", "teuer", "overpriced", "zu teuer"],
    "stressful schedules": ["stressig", "too much", "zu viel", "hektisch"],
    "crowded places": ["crowded", "voll", "ueberfuellt", "uberfullt"],
}

NON_INTEREST_TERMS = {
    "budget",
    "budget travel",
    "cheap",
    "cheap travel",
    "low budget",
    "medium budget",
    "high budget",
}


def extract_preferences(
    manual_interests: list[str],
    travel_style: str,
    budget_preference: str,
    preference_sources: list[PreferenceSource] | None = None,
) -> UserProfile:
    """Extract a profile from uploads, notes, ratings, feedback, and manual input."""
    preference_sources = preference_sources or []
    if demo_fallback_enabled():
        return _extract_demo_preferences(manual_interests, travel_style, budget_preference, preference_sources)

    payload = {
        "manual_interests": _clean_interests(manual_interests),
        "travel_style": _clean_choice(travel_style, ALLOWED_TRAVEL_STYLES, "balanced"),
        "budget_preference": _clean_choice(budget_preference, ALLOWED_BUDGET_PREFERENCES, "medium"),
        "sources": [
            {
                "source_type": source.source_type,
                "name": source.name,
                "text": source.text[:6000],
            }
            for source in preference_sources
        ],
    }
    data = generate_json(
        system_prompt=(
            "You are the Preference Agent for an adaptive travel planner. "
            "Analyze chat exports, personal notes, travel ratings, feedback, "
            "and manual form inputs. Return strict JSON with keys: interests, "
            "budget_preference, travel_style, avoid, source_notes. Keep values concise."
        ),
        payload=payload,
        model_env="OPENAI_PREFERENCE_MODEL",
    )
    return UserProfile(
        interests=_clean_interests(data.get("interests") or manual_interests),
        budget_preference=_clean_choice(
            data.get("budget_preference"),
            ALLOWED_BUDGET_PREFERENCES,
            payload["budget_preference"],
        ),
        travel_style=_clean_choice(
            data.get("travel_style"),
            ALLOWED_TRAVEL_STYLES,
            payload["travel_style"],
        ),
        avoid=_clean_terms(data.get("avoid")),
        source_notes=_clean_terms(
            data.get("source_notes") or ["Preferences extracted from uploaded user sources."]
        ),
        uploaded_sources=[source.name for source in preference_sources],
    )


def _extract_demo_preferences(
    manual_interests: list[str],
    travel_style: str,
    budget_preference: str,
    preference_sources: list[PreferenceSource],
) -> UserProfile:
    combined_text = " ".join(_normalize_text(source.text) for source in preference_sources)
    interests = set(_clean_interests(manual_interests))
    avoid: set[str] = set()

    for interest, keywords in INTEREST_KEYWORDS.items():
        if any(_normalize_text(keyword) in combined_text for keyword in keywords):
            interests.add(interest)

    for avoid_item, keywords in AVOID_KEYWORDS.items():
        if any(_normalize_text(keyword) in combined_text for keyword in keywords):
            avoid.add(avoid_item)

    inferred_style = _clean_choice(travel_style, ALLOWED_TRAVEL_STYLES, "balanced")
    if any(word in combined_text for word in ["relaxed", "entspannt", "nicht stressig", "slow travel"]):
        inferred_style = "relaxed"
    elif any(word in combined_text for word in ["adventure", "abenteuer", "hiking", "wandern"]):
        inferred_style = "adventure"

    inferred_budget = _clean_choice(budget_preference, ALLOWED_BUDGET_PREFERENCES, "medium")
    if any(word in combined_text for word in ["budget", "guenstig", "gunstig", "cheap", "low cost"]):
        inferred_budget = "low"
    elif any(word in combined_text for word in ["luxury", "teuer", "premium"]):
        inferred_budget = "high"

    return UserProfile(
        interests=sorted(interests),
        budget_preference=inferred_budget,
        travel_style=inferred_style,
        avoid=sorted(avoid),
        source_notes=[
            f"Analyzed {len(preference_sources)} uploaded preference source(s) in demo mode."
        ],
        uploaded_sources=[source.name for source in preference_sources],
    )


def _clean_interests(values: object) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in _as_string_list(values):
        normalized = value.strip().lower()
        if not normalized or normalized in NON_INTEREST_TERMS or normalized in seen:
            continue
        seen.add(normalized)
        cleaned.append(normalized)
    return cleaned


def _clean_terms(values: object) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in _as_string_list(values):
        normalized = value.strip().lower()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        cleaned.append(normalized)
    return cleaned


def _clean_choice(value: object, allowed_values: set[str], fallback: str) -> str:
    normalized = str(value or "").strip().lower()
    return normalized if normalized in allowed_values else fallback


def _as_string_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in re.split(r"[,;\n]+", value) if item.strip()]
    if isinstance(value, Iterable):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _normalize_text(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value).lower())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return " ".join(text.split())
