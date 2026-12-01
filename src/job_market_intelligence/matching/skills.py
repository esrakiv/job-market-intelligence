"""Load the shared skill vocabulary used to interpret job descriptions."""

from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from job_market_intelligence.configuration import discover_config_directory
from job_market_intelligence.matching.text import normalize_matching_text
from job_market_intelligence.profiles.schema import CandidateProfile


class SkillTaxonomyError(ValueError):
    """Raised when the shared skill taxonomy is missing or invalid."""


@lru_cache(maxsize=None)
def _load_skill_taxonomy_cached(path: str) -> dict[str, tuple[str, ...]]:
    resolved_path = Path(path)
    try:
        with resolved_path.open(encoding="utf-8") as file:
            raw = json.load(file)
    except FileNotFoundError as error:
        raise SkillTaxonomyError(
            f"Skill taxonomy not found: {resolved_path}"
        ) from error
    except json.JSONDecodeError as error:
        raise SkillTaxonomyError(
            f"Skill taxonomy contains invalid JSON at {resolved_path}: {error}"
        ) from error

    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise SkillTaxonomyError(
            "Skill taxonomy must be an object using schema_version 1"
        )
    raw_skills = raw.get("skills")
    if not isinstance(raw_skills, dict) or not raw_skills:
        raise SkillTaxonomyError("Skill taxonomy must define non-empty skills")

    taxonomy = {}
    for raw_name, raw_aliases in raw_skills.items():
        name = str(raw_name).strip().lower()
        if not name or not isinstance(raw_aliases, list) or not raw_aliases:
            raise SkillTaxonomyError(
                f"Skill {raw_name!r} must define a non-empty alias list"
            )
        aliases = tuple(
            str(alias).strip().lower()
            for alias in raw_aliases
            if isinstance(alias, str) and alias.strip()
        )
        if len(aliases) != len(raw_aliases):
            raise SkillTaxonomyError(
                f"Skill {name!r} contains an invalid alias"
            )
        if len(aliases) != len(set(aliases)):
            raise SkillTaxonomyError(
                f"Skill {name!r} contains duplicate aliases"
            )
        taxonomy[name] = aliases

    tool_families = raw.get("tool_families", {})
    if not isinstance(tool_families, dict) or any(
        not isinstance(names, list) or not names
        or any(not isinstance(name, str) or name not in taxonomy for name in names)
        for names in tool_families.values()
    ):
        raise SkillTaxonomyError("Tool families must list skills defined in the same taxonomy.")
    return SkillVocabulary(taxonomy, tool_families=tool_families)


def load_skill_taxonomy(
    path: str | Path | None = None,
) -> dict[str, tuple[str, ...]]:
    resolved_path = (
        Path(path).expanduser().resolve()
        if path is not None
        else discover_config_directory() / "skill_taxonomy.json"
    )
    return _load_skill_taxonomy_cached(str(resolved_path))


@lru_cache(maxsize=None)
def _load_contextual_skills_cached(path: str) -> frozenset[str]:
    resolved_path = Path(path)
    try:
        with resolved_path.open(encoding="utf-8") as file:
            raw = json.load(file)
    except FileNotFoundError as error:
        raise SkillTaxonomyError(
            f"Skill taxonomy not found: {resolved_path}"
        ) from error
    except json.JSONDecodeError as error:
        raise SkillTaxonomyError(
            f"Skill taxonomy contains invalid JSON at {resolved_path}: {error}"
        ) from error

    values = raw.get("contextual_skills", [])
    if not isinstance(values, list) or not all(
        isinstance(value, str) and value.strip() for value in values
    ):
        raise SkillTaxonomyError(
            "Skill taxonomy contextual_skills must be a list of strings"
        )
    contextual = frozenset(value.strip().lower() for value in values)
    unknown = contextual - set(_load_skill_taxonomy_cached(path))
    if unknown:
        raise SkillTaxonomyError(
            "Contextual skills are missing from the shared taxonomy: "
            + ", ".join(sorted(unknown))
        )
    return contextual


def load_contextual_skills(
    path: str | Path | None = None,
) -> frozenset[str]:
    resolved_path = (
        Path(path).expanduser().resolve()
        if path is not None
        else discover_config_directory() / "skill_taxonomy.json"
    )
    return _load_contextual_skills_cached(str(resolved_path))


def validate_profile_skills(
    profile: CandidateProfile,
    taxonomy: dict[str, tuple[str, ...]],
) -> None:
    profile_skills = {
        skill.name
        for skill in profile.evidence.skills
    }
    unknown = profile_skills - set(taxonomy)
    if unknown:
        raise SkillTaxonomyError(
            "Profile contains skills missing from the shared taxonomy: "
            + ", ".join(sorted(unknown))
        )


class SkillVocabulary(dict):
    """A vocabulary with a prefix index for extraction from short text spans."""

    def __init__(self, values, esco_metadata=None, tool_families=None):
        super().__init__(values)
        self.esco_metadata = esco_metadata or {}
        self.tool_families = tool_families or {}
        self.order = {name: index for index, name in enumerate(self)}
        self.index = {}
        for name, labels in self.items():
            for label in labels:
                words = _tokens(label)
                if not words:
                    continue
                node = self.index
                for word in words:
                    node = node.setdefault(word, {})
                node.setdefault(None, set()).add(name)


def _tokens(text):
    return re.findall(r"\w+|[^\w\s]", normalize_matching_text(text))


def extract_skills(text, taxonomy):
    vocabulary = taxonomy if isinstance(taxonomy, SkillVocabulary) else SkillVocabulary(taxonomy)
    words = _tokens(text)
    found = set()
    for start in range(len(words)):
        node = vocabulary.index
        for index in range(start, len(words)):
            node = node.get(words[index])
            if node is None:
                break
            found.update(node.get(None, ()))
    return sorted(found, key=vocabulary.order.__getitem__)


def is_esco_skill(skill):
    return skill.startswith((
        "http://data.europa.eu/esco/skill/",
        "https://data.europa.eu/esco/skill/",
    ))


def skill_label(skill, taxonomy):
    metadata = getattr(taxonomy, "esco_metadata", {}).get(skill, {})
    return metadata.get("preferred_label") or taxonomy[skill][0]


def find_skill_mentions(text, taxonomy):
    token_text = f" {' '.join(_tokens(text))} "
    return {
        skill: [alias for alias in taxonomy[skill] if f" {' '.join(_tokens(alias))} " in token_text]
        for skill in extract_skills(text, taxonomy)
    }


def extract_requirement_skills(text, taxonomy):
    """Keep broad ESCO matches in prose as mentions, outside requirement scoring."""
    span = re.sub(r"^\s*(?:[-•*]|\d+[.)])\s+", "", text).strip().rstrip(".;")
    span = re.sub(
        r"^(?:proficiency in|knowledge of|hands-on experience with|experience with)\s+",
        "",
        span,
        flags=re.IGNORECASE,
    )
    tokens = _tokens(span)
    return [
        skill for skill in extract_skills(text, taxonomy)
        if not is_esco_skill(skill) or any(_tokens(alias) == tokens for alias in taxonomy[skill])
    ]


def merge_esco_skills(taxonomy, paths):
    """Import versioned ESCO CSV exports, keeping stable concept URIs as keys."""
    labels_by_id = defaultdict(set)
    ids_by_label = defaultdict(set)
    metadata = {}
    reserved = {tuple(_tokens(alias)) for aliases in taxonomy.values() for alias in aliases}
    for path in paths:
        source = Path(path).expanduser()
        with source.open(encoding="utf-8-sig", newline="") as file:
            rows = csv.DictReader(file)
            if not {"conceptUri", "preferredLabel", "altLabels"} <= set(rows.fieldnames or []):
                raise SkillTaxonomyError(f"{source} is not an ESCO skills CSV export.")
            for row in rows:
                concept = (row["conceptUri"] or "").strip().lower()
                if not concept:
                    continue
                preferred = (row["preferredLabel"] or "").strip()
                entry = metadata.setdefault(concept, {
                    "preferred_label": preferred,
                    "preferred_terms": set(),
                    "reuse_level": (row.get("reuseLevel") or "").strip(),
                    "language": False,
                })
                entry["preferred_terms"].add(tuple(_tokens(preferred)))
                entry["language"] |= any(
                    value.strip().endswith("/skill-language-groups")
                    for value in (row.get("inScheme") or "").split(",")
                )
                labels = [row["preferredLabel"] or "", *(row["altLabels"] or "").splitlines()]
                for label in labels:
                    key = tuple(_tokens(label))
                    if key and key not in reserved:
                        labels_by_id[concept].add(label.strip())
                        ids_by_label[key].add(concept)

    merged = dict(taxonomy)
    for concept, labels in sorted(labels_by_id.items()):
        unique = tuple(sorted(label for label in labels if len(ids_by_label[tuple(_tokens(label))]) == 1))
        if unique:
            merged[concept] = unique
    return SkillVocabulary(
        merged, esco_metadata=metadata,
        tool_families=getattr(taxonomy, "tool_families", None),
    )
