from contextlib import closing
from typing import Annotated, Literal
import sqlite3

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
try:
    import pywintypes
    import win32crypt
    _HAS_DPAPI = True
except ImportError:
    pywintypes = None
    win32crypt = None
    _HAS_DPAPI = False


Provider = Literal["openai", "comfy", "runcomfy", "gemini", "deepseek"]
PROVIDERS = ("openai", "comfy", "runcomfy", "gemini", "deepseek")
LIMITS = {"openai": "USD_CENTS", "comfy": "POINTS", "runcomfy": "USD_CENTS", "gemini": "USD_CENTS", "deepseek": "USD_CENTS"}
Secret = Annotated[SecretStr, Field(min_length=1, max_length=512)]


class ProviderChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool
    max_cost: int = Field(ge=0, le=10_000_000)
    api_key: Secret | None = None
    clear_key: bool = False
    paid_project_confirmed: Literal[True] | None = None

    @model_validator(mode="after")
    def check_key_action(self):
        if self.api_key is not None:
            key = self.api_key.get_secret_value()
            if self.clear_key or not key.isascii() or any(not 33 <= ord(c) <= 126 for c in key):
                raise ValueError("invalid key action")
        return self


class ProviderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0, le=2**53 - 1)
    providers: dict[Provider, ProviderChange] = Field(min_length=1, max_length=len(PROVIDERS))


class SettingsConflict(Exception):
    pass


class KeyStorageError(Exception):
    pass


class GeminiBillingConfirmationRequired(Exception):
    pass


def unprotect_key(protected_key: bytes) -> str:
    if not _HAS_DPAPI:
        raise KeyStorageError("Windows DPAPI unavailable on this platform")
    try:
        return win32crypt.CryptUnprotectData(protected_key, None, None, None, 1)[1].decode("ascii")
    except (pywintypes.error, UnicodeError) as error:
        raise KeyStorageError from error


class ProviderSettings:
    def __init__(self, db_uri: str):
        self.db_uri = db_uri
        with closing(self.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS provider_settings_v1 (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    revision INTEGER NOT NULL,
                    language TEXT
                )
            """)
            db.execute("INSERT OR IGNORE INTO provider_settings_v1 (id, revision) VALUES (1, 0)")
            columns = {row[1] for row in db.execute("PRAGMA table_info(provider_settings_v1)")}
            if "language" not in columns:
                db.execute("ALTER TABLE provider_settings_v1 ADD COLUMN language TEXT")
            db.execute("""
                CREATE TABLE IF NOT EXISTS provider_preferences_v1 (
                    provider TEXT PRIMARY KEY NOT NULL,
                    enabled INTEGER NOT NULL,
                    max_cost INTEGER NOT NULL,
                    protected_key BLOB
                )
            """)

    def connect(self):
        return sqlite3.connect(f"{self.db_uri}?mode=rw", uri=True)

    @staticmethod
    def read(db) -> dict:
        revision, language = db.execute(
            "SELECT revision, language FROM provider_settings_v1 WHERE id=1").fetchone()
        rows = {
            provider: (bool(enabled), cost, bool(has_key))
            for provider, enabled, cost, has_key in db.execute(
                "SELECT provider, enabled, max_cost, protected_key IS NOT NULL FROM provider_preferences_v1"
            )
        }
        providers = {}
        for provider in PROVIDERS:
            enabled, cost, has_key = rows.get(provider, (False, 0, False))
            if provider == "deepseek":
                from deepseek_credentials import read_api_key
                has_key = bool(read_api_key())
                if provider not in rows and has_key:
                    enabled, cost = True, 1000
            providers[provider] = {"enabled": enabled, "max_cost": cost, "key_configured": has_key,
                                   "unit": LIMITS[provider], "execution_available": provider in {"openai", "gemini", "deepseek"}}
        return {"revision": revision, "language": language, "providers": providers}

    def get(self) -> dict:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN")
            return self.read(db)

    def get_language(self) -> str | None:
        """Persisted UI language, or None when the user never picked one."""
        with closing(self.connect()) as db, db:
            row = db.execute("SELECT language FROM provider_settings_v1 WHERE id = 1").fetchone()
        return row[0] if row else None

    def set_language(self, language: str | None) -> None:
        with closing(self.connect()) as db, db:
            db.execute("UPDATE provider_settings_v1 SET language = ? WHERE id = 1", (language,))

    def update(self, update: ProviderUpdate) -> dict:
        with closing(self.connect()) as db, db:
            changed = db.execute("""
                UPDATE provider_settings_v1 SET revision = revision + 1
                WHERE id = 1 AND revision = ?
            """, (update.revision,))
            if changed.rowcount != 1:
                raise SettingsConflict

            for provider, change in update.providers.items():
                enabled = change.enabled
                if provider == "gemini":
                    enabled = enabled and not change.clear_key
                    if enabled:
                        existing = db.execute(
                            "SELECT enabled, protected_key IS NOT NULL FROM provider_preferences_v1 WHERE provider='gemini'"
                        ).fetchone()
                        has_key = change.api_key is not None or bool(existing and existing[1])
                        needs_confirmation = change.api_key is not None or not (existing and existing[0])
                        if not has_key or (needs_confirmation and not change.paid_project_confirmed):
                            raise GeminiBillingConfirmationRequired
                if provider == "deepseek":
                    protected_key = None
                else:
                    protected_key = self.protect(change.api_key) if change.api_key else None
                db.execute("""
                    INSERT INTO provider_preferences_v1 VALUES (?, ?, ?, ?)
                    ON CONFLICT(provider) DO UPDATE SET
                      enabled=excluded.enabled, max_cost=excluded.max_cost,
                      protected_key=CASE WHEN ? THEN NULL
                                         ELSE COALESCE(excluded.protected_key, protected_key) END
                """, (provider, enabled, change.max_cost, protected_key, change.clear_key))
            return self.read(db)

    @staticmethod
    def protect(key: SecretStr) -> bytes:
        if not _HAS_DPAPI:
            raise KeyStorageError("Windows DPAPI unavailable on this platform")
        try:
            return win32crypt.CryptProtectData(
                key.get_secret_value().encode("ascii"), "LS4 provider key", None, None, None, 1,
            )
        except pywintypes.error as error:
            raise KeyStorageError from error
