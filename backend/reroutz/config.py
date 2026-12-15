"""
Central configuration.

Every tunable value lives here and can be overridden with an environment
variable or a `backend/.env` file (copy `.env.example` to `.env`).
Nothing else in the code should read `os.environ` directly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (KEY=VALUE lines) so we need no extra dependency.

    Values already present in the real environment win over the file.
    """
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_dotenv(BACKEND_DIR / ".env")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, default)))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # --- Road graph -------------------------------------------------------
    # Centre of the OSM drive graph loaded at startup (Bengaluru centre).
    graph_center_lat: float = field(default_factory=lambda: _env_float("GRAPH_CENTER_LAT", 12.9716))
    graph_center_lon: float = field(default_factory=lambda: _env_float("GRAPH_CENTER_LON", 77.5946))
    graph_radius_m: int = field(default_factory=lambda: _env_int("GRAPH_RADIUS_M", 12000))
    # Radius of the local subgraph cut around an incident for planning.
    local_radius_m: int = field(default_factory=lambda: _env_int("LOCAL_RADIUS_M", 2500))
    # Skip downloading the city graph (useful for tests / UI-only work).
    skip_graph_load: bool = field(default_factory=lambda: _env_bool("SKIP_GRAPH_LOAD", False))

    # --- Live traffic -------------------------------------------------------
    tomtom_api_key: str = field(default_factory=lambda: os.environ.get("TOMTOM_API_KEY", "").strip())
    traffic_cache_ttl_s: int = field(default_factory=lambda: _env_int("TRAFFIC_CACHE_TTL_S", 300))
    # Hard cap on TomTom calls per day so the free tier is never exceeded.
    tomtom_daily_budget: int = field(default_factory=lambda: _env_int("TOMTOM_DAILY_BUDGET", 600))
    incident_poll_interval_s: int = field(default_factory=lambda: _env_int("INCIDENT_POLL_INTERVAL_S", 300))

    # --- Storage ------------------------------------------------------------
    database_path: Path = field(
        default_factory=lambda: Path(os.environ.get("DATABASE_PATH", str(BACKEND_DIR / "Data" / "reroutz.db")))
    )
    data_dir: Path = field(default_factory=lambda: BACKEND_DIR / "Data")
    artifacts_dir: Path = field(default_factory=lambda: BACKEND_DIR / "model_artifacts")

    # --- Server ---------------------------------------------------------------
    host: str = field(default_factory=lambda: os.environ.get("HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: _env_int("PORT", 8000))
    cors_origins: tuple = field(
        default_factory=lambda: tuple(
            o.strip() for o in os.environ.get("CORS_ORIGINS", "*").split(",") if o.strip()
        )
    )


settings = Settings()
