"""Immutable search-plan objects consumed by source adapters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SearchRequest:
    source: str
    label: str
    query: str
    params: tuple[tuple[str, Any], ...]

    def params_dict(self) -> dict[str, Any]:
        return dict(self.params)


@dataclass(frozen=True)
class SourceSearchPlan:
    source: str
    requests: tuple[SearchRequest, ...]
    title_post_filter_terms: tuple[str, ...]
    title_exclude_terms: tuple[str, ...]
    employment_types: tuple[str, ...]
    max_age_days: int


@dataclass(frozen=True)
class SearchPlan:
    profile_id: str
    sources: tuple[SourceSearchPlan, ...]

    def source(self, source_name: str) -> SourceSearchPlan:
        for source_plan in self.sources:
            if source_plan.source == source_name:
                return source_plan
        raise KeyError(f"Source is not enabled in this plan: {source_name}")

    @property
    def enabled_sources(self) -> tuple[str, ...]:
        return tuple(source.source for source in self.sources)
