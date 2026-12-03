"""All settings come from environment variables (see .env.example)."""
import os


def _bool(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


class Settings:
    # Meko (product datapack, NOT the build datapack)
    meko_url: str = os.getenv("MEKO_MCP_URL", "https://mcp.mekodata.ai/mcp")
    meko_api_key: str = os.getenv("MEKO_API_KEY", "")
    meko_datapack_id: str = os.getenv("MEKO_DATAPACK_ID", "")
    # Optional: recall (search) from another datapack, e.g. the Learning Curator's curated pack.
    # Lessons, follow-ups and traces are still written to MEKO_DATAPACK_ID only.
    meko_recall_datapack_id: str = os.getenv("MEKO_RECALL_DATAPACK_ID", "")
    meko_enabled_at_start: bool = _bool("MEKO_ENABLED", "true")
    # fake = in-memory stand-in with the same interface (tests, offline work)
    meko_mode: str = os.getenv("MEKO_MODE", "fake" if not os.getenv("MEKO_API_KEY") else "real")

    # LLM
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
    llm_mode: str = os.getenv("LLM_MODE", "fake" if not os.getenv("GEMINI_API_KEY") else "gemini")

    # The service FixOnce watches (see target.py). SHOP_URL is the older name, kept for the demo.
    target_url: str = os.getenv("TARGET_URL") or os.getenv("SHOP_URL", "http://localhost:8001")
    # demo = the target is the demo shop SIMULATION: seeded history offline, chaos buttons shown
    demo: bool = _bool("FIXONCE_DEMO", "true")
    # mask emails, IPs, secrets, card and phone numbers in logs before agents, the LLM or Meko see them
    redact: bool = _bool("FIXONCE_REDACT", "true")

    # Telegram alerts straight from this process (notify.py); empty token = off.
    # Empty chat id = the last chat that pressed Start on the bot.
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    # Outgoing JSON webhook for Slack / email / a pager (notify.py); empty = off
    webhook_url: str = os.getenv("FIXONCE_WEBHOOK_URL", "")
    webhook_secret: str = os.getenv("FIXONCE_WEBHOOK_SECRET", "")
    # where people open FixOnce (the link in notifications)
    public_url: str = os.getenv("FIXONCE_PUBLIC_URL", "http://localhost:8000")

    # What raises incidents: "watcher" = FixOnce polls the target itself; "prometheus" = only
    # Alertmanager does, through POST /alerts/alertmanager (the built-in watcher stays off)
    alert_source: str = os.getenv("FIXONCE_ALERT_SOURCE", "watcher").strip().lower()
    # Bearer token Alertmanager must send. Empty = accept alerts only from private/loopback addresses
    alert_token: str = os.getenv("FIXONCE_ALERT_TOKEN", "")

    # Apply a fix without waiting for a human, ONLY when team memory (Meko) matched this incident, says
    # this exact action worked, never says it made things worse, the lesson is not stale, no team
    # rule blocked anything, and it is the incident's first attempt. Anything else waits for a human.
    auto_apply: bool = _bool("FIXONCE_AUTO_APPLY", "false")

    # Timings
    watch_interval_s: float = float(os.getenv("WATCH_INTERVAL_SECONDS", "3"))
    error_threshold: float = float(os.getenv("ERROR_THRESHOLD", "0.05"))
    check_seconds: float = float(os.getenv("CHECK_SECONDS", "8"))
    fast_path_confidence: float = float(os.getenv("FAST_PATH_CONFIDENCE", "0.6"))
    max_fix_attempts: int = int(os.getenv("MAX_FIX_ATTEMPTS", "3"))

    @property
    def watcher_on(self) -> bool:
        return self.watch_interval_s > 0 and self.alert_source != "prometheus"


settings = Settings()
