"""Unicode-safe normalization shared by deterministic text matchers."""

from __future__ import annotations

import re
import unicodedata


def normalize_matching_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value or "").casefold()
    normalized = "".join(
        character
        for character in normalized
        if not unicodedata.combining(character)
    )
    normalized = normalized.replace("ı", "i")
    return re.sub(r"\s+", " ", normalized).strip()
