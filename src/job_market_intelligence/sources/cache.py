"""Short-lived local source cache and hard network-request budgets."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import fcntl


logger = logging.getLogger(__name__)

FETCH_MODES = {"cache-first", "offline", "refresh"}
CACHE_SCHEMA_VERSION = 1


class SourceCacheError(RuntimeError):
    """Raised when cached source data is missing or unusable."""


class OfflineCacheMissError(SourceCacheError):
    """Raised when offline mode cannot satisfy a source request."""


class RequestBudgetExceeded(RuntimeError):
    """Raised before a source would exceed its live request budget."""


@dataclass(frozen=True)
class FetchPolicy:
    """Controls whether new Turkey adapters may use the network.

    Existing Esra adapters retain their current live-fetch behavior. This
    policy is consumed only by adapters that explicitly support caching.
    """

    mode: str = "cache-first"
    cache_ttl_hours: float = 24.0
    careerjet_request_budget: int = 5
    careerjet_daily_request_budget: int = 5
    careerjet_query_limit: int | None = None
    careerjet_page_size: int | None = None
    kariyernet_request_budget: int = 40

    def __post_init__(self):
        if self.mode not in FETCH_MODES:
            raise ValueError(
                f"fetch mode must be one of {sorted(FETCH_MODES)}"
            )
        if self.cache_ttl_hours <= 0:
            raise ValueError("cache_ttl_hours must be positive")
        if self.careerjet_request_budget <= 0:
            raise ValueError("careerjet_request_budget must be positive")
        if self.careerjet_daily_request_budget <= 0:
            raise ValueError(
                "careerjet_daily_request_budget must be positive"
            )
        if (
            self.careerjet_query_limit is not None
            and self.careerjet_query_limit <= 0
        ):
            raise ValueError("careerjet_query_limit must be positive")
        if (
            self.careerjet_page_size is not None
            and not 1 <= self.careerjet_page_size <= 100
        ):
            raise ValueError(
                "careerjet_page_size must be between 1 and 100"
            )
        if self.kariyernet_request_budget <= 0:
            raise ValueError("kariyernet_request_budget must be positive")


class RequestBudget:
    """Count every live HTTP attempt and fail before request N+1."""

    def __init__(self, source: str, limit: int):
        self.source = source
        self.limit = limit
        self.used = 0

    @property
    def remaining(self) -> int:
        return self.limit - self.used

    def ensure_capacity(self, required: int):
        if required > self.remaining:
            raise RequestBudgetExceeded(
                f"{self.source} needs {required} live requests but only "
                f"{self.remaining} remain in the per-run budget of {self.limit}"
            )

    def consume(self, label: str):
        if self.used >= self.limit:
            raise RequestBudgetExceeded(
                f"{self.source} live request budget {self.limit} would be "
                f"exceeded before: {label}"
            )
        self.used += 1


class DailyRequestBudget:
    """Persist and lock a conservative per-day live-request ceiling."""

    def __init__(self, source: str, limit: int, directory: str | Path):
        self.source = source
        self.limit = limit
        self.directory = Path(directory)
        self.ledger_path = self.directory / "live_request_ledger.json"
        self.lock_path = self.directory / ".live_request_ledger.lock"

    @staticmethod
    def _today() -> str:
        return datetime.now(timezone.utc).date().isoformat()

    def _read_ledger(self) -> dict[str, Any]:
        try:
            value = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"schema_version": 1, "days": {}}
        except (OSError, json.JSONDecodeError) as error:
            raise SourceCacheError(
                f"Invalid {self.source} request ledger: {self.ledger_path}"
            ) from error
        if not isinstance(value, dict) or not isinstance(
            value.get("days"), dict
        ):
            raise SourceCacheError(
                f"Invalid {self.source} request ledger: {self.ledger_path}"
            )
        return value

    def _write_ledger(self, ledger: dict[str, Any]):
        temporary_path = self.ledger_path.with_suffix(
            f".{os.getpid()}.tmp"
        )
        temporary_path.write_text(
            json.dumps(ledger, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary_path.replace(self.ledger_path)

    def _locked(self, callback):
        self.directory.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                return callback()
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def ensure_capacity(self, required: int):
        def check():
            ledger = self._read_ledger()
            used = int(ledger["days"].get(self._today(), 0))
            if required > self.limit - used:
                raise RequestBudgetExceeded(
                    f"{self.source} needs {required} live requests but the "
                    f"local daily safety budget has only {self.limit - used} "
                    f"remaining out of {self.limit}"
                )

        self._locked(check)

    def consume(self, label: str):
        def update():
            ledger = self._read_ledger()
            today = self._today()
            used = int(ledger["days"].get(today, 0))
            if used >= self.limit:
                raise RequestBudgetExceeded(
                    f"{self.source} local daily safety budget {self.limit} "
                    f"would be exceeded before: {label}"
                )
            ledger["days"] = {
                day: count
                for day, count in ledger["days"].items()
                if day >= (
                    datetime.now(timezone.utc).date() - timedelta(days=14)
                ).isoformat()
            }
            ledger["days"][today] = used + 1
            self._write_ledger(ledger)

        self._locked(update)


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


class SourceCache:
    """Cache source responses without including credentials in cache keys."""

    def __init__(
        self,
        output_root: str | Path,
        source: str,
        policy: FetchPolicy,
    ):
        self.root = Path(output_root) / "cache" / source
        self.source = source
        self.policy = policy

    def _path(self, kind: str, request_key: Any) -> Path:
        digest_input = {
            "schema_version": CACHE_SCHEMA_VERSION,
            "source": self.source,
            "kind": kind,
            "request": request_key,
        }
        digest = hashlib.sha256(
            _canonical_json(digest_input).encode("utf-8")
        ).hexdigest()
        return self.root / f"{kind}_{digest}.json"

    def load(self, kind: str, request_key: Any) -> Any | None:
        if self.policy.mode == "refresh":
            return None

        path = self._path(kind, request_key)
        if not path.is_file():
            if self.policy.mode == "offline":
                raise OfflineCacheMissError(
                    f"Offline cache miss for {self.source} {kind}: {path.name}"
                )
            return None

        try:
            wrapper = json.loads(path.read_text(encoding="utf-8"))
            fetched_at = datetime.fromisoformat(wrapper["fetched_at"])
            payload = wrapper["payload"]
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise SourceCacheError(
                f"Invalid {self.source} cache file: {path}"
            ) from error

        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        age_hours = (
            datetime.now(timezone.utc) - fetched_at.astimezone(timezone.utc)
        ).total_seconds() / 3600

        if (
            self.policy.mode == "cache-first"
            and age_hours > self.policy.cache_ttl_hours
        ):
            return None

        if age_hours > self.policy.cache_ttl_hours:
            logger.warning(
                "Using expired %s %s cache in offline mode | age_hours=%.1f",
                self.source,
                kind,
                age_hours,
            )
        else:
            logger.info(
                "Using %s %s cache | age_hours=%.1f",
                self.source,
                kind,
                age_hours,
            )
        return payload

    def store(self, kind: str, request_key: Any, payload: Any) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(kind, request_key)
        wrapper = {
            "schema_version": CACHE_SCHEMA_VERSION,
            "source": self.source,
            "kind": kind,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "request": request_key,
            "payload": payload,
        }
        serialized = json.dumps(
            wrapper,
            ensure_ascii=False,
            indent=2,
            default=str,
        )
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=self.root,
            prefix=f".{path.stem}_",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_file.write(serialized)
            temporary_path = Path(temporary_file.name)
        temporary_path.replace(path)
        return path

    def prune(self, kind: str, max_age_hours: float):
        """Delete source payloads older than a bounded retention window."""

        if not self.root.is_dir():
            return
        cutoff = datetime.now(timezone.utc) - timedelta(
            hours=max_age_hours
        )
        for path in self.root.glob(f"{kind}_*.json"):
            try:
                wrapper = json.loads(path.read_text(encoding="utf-8"))
                fetched_at = datetime.fromisoformat(wrapper["fetched_at"])
                if fetched_at.tzinfo is None:
                    fetched_at = fetched_at.replace(tzinfo=timezone.utc)
                if fetched_at.astimezone(timezone.utc) < cutoff:
                    path.unlink()
            except (OSError, KeyError, TypeError, ValueError):
                logger.warning("Could not prune source cache file: %s", path)


def save_source_snapshot(
    data: dict[str, Any],
    source: str,
    output_root: str | Path,
) -> str:
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
    output_directory = Path(output_root) / "raw"
    output_directory.mkdir(parents=True, exist_ok=True)
    path = output_directory / f"raw_jobs_{source}_{timestamp}.json"
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return str(path)


def prune_source_snapshots(
    output_root: str | Path,
    source: str,
    max_age_hours: float,
) -> None:
    """Bound retention for source snapshots with tracking-result data."""

    directory = Path(output_root) / "raw"
    if not directory.is_dir():
        return
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    for path in directory.glob(f"raw_jobs_{source}_*.json"):
        try:
            modified = datetime.fromtimestamp(
                path.stat().st_mtime,
                tz=timezone.utc,
            )
            if modified < cutoff:
                path.unlink()
        except OSError:
            logger.warning("Could not prune source snapshot: %s", path)
