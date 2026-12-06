"""Runtime settings, read from environment variables with safe defaults."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

# Simulated "day 0" of the demo project (a Monday).
START_DATE = date(2026, 12, 7)


def _opt_float(name: str) -> float | None:
    raw = os.getenv(name, "").strip()
    return float(raw) if raw else None


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    model: str
    max_steps: int
    max_tool_attempts: int
    min_confidence: float
    price_in_per_mtok: float | None
    price_out_per_mtok: float | None

    @property
    def world_db(self) -> Path:
        return self.data_dir / "world.db"

    @property
    def ledger_db(self) -> Path:
        return self.data_dir / "ledger.db"


GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GEMINI_DEFAULT_MODEL = "gemini-3.5-flash-lite"  # the model our measured LLM run used


def load_dotenv(path: str | os.PathLike | None = None) -> None:
    """Read KEY=value lines from .env into the environment (variables already set win).

    Looks in the current folder, then the project folder. Called only by the CLI, MCP and eval
    entry points, never by load_settings, so tests stay hermetic. A GEMINI_API_KEY on its own is
    enough: it is mapped to the OpenAI-compatible planner with Gemini's endpoint and a default model."""
    candidates = [Path(path)] if path else [Path(".env"), Path(__file__).resolve().parents[1] / ".env"]
    for p in candidates:
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line.startswith("export "):
                line = line[7:].strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.split(" #", 1)[0].strip().strip('"').strip("'")
            if key and value and key not in os.environ:
                os.environ[key] = value
        break
    gemini = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if gemini and not os.getenv("ANTHROPIC_API_KEY") and not os.getenv("AMBER_API_KEY"):
        os.environ["AMBER_API_KEY"] = gemini
        os.environ.setdefault("AMBER_BASE_URL", GEMINI_BASE_URL)
        os.environ.setdefault("AMBER_MODEL", GEMINI_DEFAULT_MODEL)
        os.environ.setdefault("AMBER_MIN_INTERVAL_S", "6")


def load_settings(data_dir: str | os.PathLike | None = None) -> Settings:
    return Settings(
        data_dir=Path(data_dir or os.getenv("AMBER_DATA_DIR", "./data")),
        model=os.getenv("AMBER_MODEL", "claude-sonnet-5-5"),
        max_steps=int(os.getenv("AMBER_MAX_STEPS", "100")),
        max_tool_attempts=3,
        min_confidence=0.6,
        price_in_per_mtok=_opt_float("AMBER_PRICE_IN_PER_MTOK"),
        price_out_per_mtok=_opt_float("AMBER_PRICE_OUT_PER_MTOK"),
    )
