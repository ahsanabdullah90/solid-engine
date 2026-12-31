import os
import platform
import re
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.paths import DATA_HOME, ENV_FILE, MODELS_DIR, PROGRAM_DIR, THUMBNAILS_DIR

REPO_ROOT = PROGRAM_DIR

# Where Claude calls go. Every client is given it (and the key), so that nothing the library finds
# on the computer can send them elsewhere.
CLAUDE_BASE_URL = "https://api.anthropic.com"

# Matched as a whole, so that no other way of reading the address can find another host in it.
_THIS_COMPUTER = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?(?:/[A-Za-z0-9._/-]*)?", re.IGNORECASE
)


def computer_name() -> str:
    """The name the app shows for this computer: ``MACHINE_NAME``, else the computer's own.

    For the app's own pages only: it is never put into anything sent to the cloud.
    """
    return settings.machine_name.strip() or platform.node().split(".")[0] or "this computer"


def is_this_computer(url: str) -> bool:
    """True only for an http(s) address of this computer itself."""
    return _THIS_COMPUTER.fullmatch(url.strip()) is not None


def runs_in_the_cloud(model: str) -> bool:
    """Ollama's own cloud models ("name:cloud", "name:120b-cloud") send the text to ollama.com."""
    tag = model.strip().lower().rpartition(":")[2]
    return tag == "cloud" or tag.endswith("-cloud")


def is_https(address: str) -> bool:
    """Text and keys go to another computer only over an encrypted connection."""
    return address.strip().lower().startswith("https://")


class Settings(BaseSettings):
    """Centralized application settings loaded from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Set by the supervisor: creating this file asks it to stop the app.
    solid_stop_file: str | None = None

    # Database & Redis
    postgres_user: str = "solid_user"
    postgres_db: str = "solid_engine"
    database_url: str = Field(
        default="postgresql+asyncpg://solid_user:solid_password@localhost:5432/solid_engine"
    )
    redis_url: str = Field(default="redis://localhost:6379/0")
    # Ports the app would like for the API and the screen; the launcher takes the next free one.
    api_port: int = 8000
    ui_port: int = 5173
    # Dev convenience: create missing tables on API startup. Set False once the
    # database is managed by Alembic (`alembic upgrade head`).
    auto_create_tables_dev: bool = True

    # Cloud APIs
    deepseek_api_key: str | None = None
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    deepseek_model: str = "deepseek-flash"

    anthropic_api_key: str | None = None
    claude_model: str = "claude-haiku-5-5"

    @model_validator(mode="after")
    def _local_ai_stays_on_this_computer(self) -> "Settings":
        """Private text goes to "local AI" without further checks, so it must really be local."""
        if not is_this_computer(self.ollama_base_url):
            self.local_ai_refused = "OLLAMA_BASE_URL is not this computer (localhost)"
        elif runs_in_the_cloud(self.local_vlm_model) or runs_in_the_cloud(self.local_text_model):
            self.local_ai_refused = "a local model name is one of Ollama's cloud models"
        if self.local_ai_refused:
            self.ollama_base_url = ""  # no address: nothing can be sent
        return self

    @field_validator("deepseek_api_key", "anthropic_api_key")
    @classmethod
    def _placeholder_key_is_unset(cls, value: str | None) -> str | None:
        """The ``your_..._here`` text from .env.example must not send file details anywhere."""
        key = (value or "").strip()
        if not key or (key.startswith("your_") and key.endswith("_here")):
            return None
        return key

    # Safety & Routing Thresholds
    daily_api_spend_cap_usd: float = 2.00
    # Files linked to a sensitive category (Finance, Identity, Health) stay on this computer.
    private_categories_stay_local: bool = True
    # Database and Redis data folder. Empty = inside the app (.solid_runtime). Set it to a folder outside the app.
    data_dir: str = ""
    # "pgserver" runs the database with the files used before the pinned ones; empty = pinned.
    db_files: str = ""
    # The name the app shows for this computer. Empty = what the computer calls itself.
    machine_name: str = ""
    # An image with less readable text than this cannot be checked, so it waits for the owner's OK.
    cloud_consent_min_text_chars: int = 40
    # A file stuck in NEW or INDEXED this long is re-queued once, then marked ERROR.
    stale_asset_minutes: int = 120
    # A quarantined file cannot be purged for good until it has been in quarantine this many days.
    quarantine_min_age_days: int = 30
    # Backups include the quarantine folder, so files that exist only there are not lost.
    backup_include_quarantine: bool = True
    # Days the readable original of a sealed vault file is kept before the app offers to remove it.
    vault_original_hold_days: int = 7
    # Cloud placeholder files (online-only) are listed, never opened, unless the owner turns this on.
    read_online_only_files: bool = False
    # An open approval older than this is expired (nothing is moved).
    proposal_expiry_days: int = 30
    # Resolved system incidents older than this are deleted by the nightly cleanup (the app's own log).
    incident_retention_days: int = 90
    # Saved steps of a finished sorting run are deleted after this many days (open approvals keep theirs).
    checkpoint_retention_days: int = 30
    # Cloud calls older than this are kept as one total per month and model, not one row per call.
    usage_detail_retention_days: int = 365
    quarantine_dir_name: str = ".solid_quarantine"
    thumbnail_cache_dir: str = str(THUMBNAILS_DIR)
    auto_link_confidence_threshold: float = 0.85
    escalate_confidence_threshold: float = 0.55

    # Workload control (services/workload.py). Schedule and approval mode are only the
    # starting values: the user changes them on the Dashboard.
    max_read_file_mb: int = 500  # bigger files are listed, not read (sound and video excepted)
    protect_system_folders: bool = True  # system and program folders: list only
    work_schedule: str = "idle"  # anytime | idle | night
    approval_mode: str = "manual"  # manual | auto
    workload_guard_enabled: bool = True  # wait while on battery, busy or outside the schedule
    idle_after_seconds: int = 300
    busy_cpu_percent: float = 70.0

    # Duplicate detection (modules/duplicates/near.py)
    near_text_similarity_cpu: float = 0.78  # shared-words (no embeddings) Jaccard threshold
    near_text_similarity: float | None = None  # overrides the per-embedding-model default
    near_image_max_hamming: int = 4  # similar photos: max differing bits out of 64
    near_duplicate_limit: int = 5  # max look-alikes added per file
    duplicate_sweep_batch: int = 200  # files compared per catch-up batch
    duplicate_sweep_budget_seconds: int = 240  # one nightly catch-up run stops after this

    # Local AI & Optional NVIDIA GPU
    enable_local_gpu: bool = True
    embedding_model: str = "BAAI/bge-m3"
    embedding_dim: int = 1024
    gpu_idle_unload_seconds: int = 120
    # Downloaded AI models live with the app (never in the user's own folders or in Git).
    models_dir: str = str(MODELS_DIR)

    # Local Ollama AI (vision model on 8 GB+ NVIDIA, text model otherwise)
    ollama_base_url: str = "http://localhost:11434"
    local_vlm_model: str = "qwen2.5vl:7b"
    local_text_model: str = "qwen2.5:3b"  # text-only, ~1.9 GB: used when no 8 GB NVIDIA card
    local_vlm_keep_alive: str = "90s"
    local_ai_refused: str = ""  # filled when the settings above would take text off this computer

    # Project chat (modules/chat/rag.py)
    chat_top_k: int = 6  # passages sent to the AI (the route accepts up to 12)
    chat_max_context_chars: int = (
        12000  # total passage text per question; lowest-ranked trimmed first
    )
    chat_max_answer_tokens: int = 900

    # Automated Backups
    backup_target_dir: str | None = None
    restic_repository: str | None = None
    restic_password_file: str | None = None

    # Encrypted Personal Vault
    vault_dir_name: str = ".solid_vault"
    vault_auto_lock_seconds: int = 900
    age_recipient: str | None = None
    age_identity_file: str | None = None

    # Cloud Reconciliation
    gdrive_oauth_token_path: str = str(DATA_HOME / "backend" / "gdrive_token.json")

    # Default Ignore Patterns for Watcher & Scanner
    default_ignore_globs: list[str] = Field(
        default_factory=lambda: [
            ".git",
            "node_modules",
            "__pycache__",
            ".venv",
            "venv",
            ".solid_quarantine",
            ".solid_cache",
            ".solid_logs",
            ".solid_vault",
            ".solid_models",
            "*.solid_tmp",
            "*.tmp",
            "*.crdownload",
            "*.part",
            "~$*",
        ]
    )


settings = Settings()

# The AI libraries also take settings from the computer's environment, where another program may
# have left them. None are the app's (it reads its own keys through Settings above): they are
# dropped, and run tracing is forced off, before any of those libraries is imported.
_FOREIGN_PREFIXES = ("LANGSMITH_", "LANGCHAIN_", "ANTHROPIC_", "OPENAI_")
_KEPT = ("ANTHROPIC_API_KEY",)  # also one of the app's own settings
for _name in list(os.environ):
    _upper = _name.upper()
    if (_upper.startswith(_FOREIGN_PREFIXES) and _upper not in _KEPT) or (
        _upper == "LANGGRAPH_API_KEY"
    ):
        del os.environ[_name]
for _prefix in ("LANGSMITH_", "LANGCHAIN_"):
    for _switch in ("TRACING_V2", "TRACING", "OTEL_ENABLED", "OTEL_ONLY"):
        os.environ[_prefix + _switch] = "false"

# Model downloads (Hugging Face: speech, and later search and scan models) go to the app's own
# folder. Set before any of those libraries is imported, so every process uses the same place.
os.environ["HF_HOME"] = str(Path(settings.models_dir) / "huggingface")
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
# onnxruntime (smart search, speech, scans) reports its use to Microsoft unless told not to.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"  # Windows without Developer Mode copies files
os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"  # downloads run in the background


# Set by the launcher's API part (app/run_part.py): the built screen is served by the API.
SERVES_SCREEN = "SOLID_SERVES_SCREEN"


def control_center_origins() -> set[str]:
    """The only web pages allowed to talk to the API: this app's own screen.

    It is served by the API itself. During development (the API started by hand) Vite serves it
    on ``ui_port``; an app started by its launcher does not trust that port.
    """
    ports = [settings.api_port]
    if not os.environ.get(SERVES_SCREEN):
        ports.append(settings.ui_port)
    return {f"http://{host}:{port}" for host in ("localhost", "127.0.0.1") for port in ports}


def models_hub_dir() -> Path:
    """Where downloaded Hugging Face models are kept."""
    return Path(settings.models_dir) / "huggingface" / "hub"
