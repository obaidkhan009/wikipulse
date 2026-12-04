"""Settings, read from environment variables (or a .env file) with the WIKIPULSE_ prefix."""

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

SAMPLE_FILE = Path(__file__).resolve().parent.parent / "tests" / "data" / "sample_events.jsonl"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="WIKIPULSE_", env_file=".env", extra="ignore")

    # "live" reads Wikimedia; "replay" plays a recorded file (offline demo, backup, tests).
    source: Literal["live", "replay"] = "live"
    replay_file: Path = SAMPLE_FILE
    replay_speed: float = 1.0  # 1 = real time, 5 = five times faster, 0 = no waiting
    replay_loop: bool = True

    stream_url: str = "https://stream.wikimedia.org/v2/stream/recentchange"
    # Wikimedia asks clients to send a descriptive User-Agent. Operators should add
    # contact details here (for example a project URL) when running it for real.
    user_agent: str = "WikiPulse/0.1 (live Wikipedia edits dashboard)"

    # Reconnect backoff for the live stream, in seconds.
    reconnect_min_s: float = 1.0
    reconnect_max_s: float = 30.0
    # Wikimedia sends keep-alive comments, so a long silence means the connection is stuck.
    stream_read_timeout_s: float = 60.0

    # Messages queued per browser before the oldest are dropped (slow clients).
    client_queue_size: int = 100
    max_clients: int = 100
    tick_interval_s: float = 1.0  # how often browsers get an update
    max_subscribes_per_s: int = 10

    log_level: str = "INFO"
