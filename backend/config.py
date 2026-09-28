from pydantic import field_validator
from pydantic_settings import BaseSettings
from functools import lru_cache

# Values published in this repo (old defaults and .env.example placeholders)
INSECURE_VALUES = {"change-me-in-production", "changeme", "your-secret-key-here", "your-password-here"}


class Settings(BaseSettings):
    # Required: anyone who knows these can log in or forge session tokens
    app_secret_key: str
    preshared_password: str
    tmdb_api_key: str = ""
    tmdb_base_url: str = "https://api.themoviedb.org/3"
    database_path: str = "/app/data/stellarr.db"
    feed_token: str = ""  # Optional token for RSS/list endpoint protection
    plex_webhook_token: str = ""  # Token for Plex webhook authentication
    plex_server_name: str = ""  # Optional Plex server name for validation
    tvdb_api_key: str = ""  # TVDB API key for episode-to-show lookups

    class Config:
        env_file = ".env"

    @field_validator("app_secret_key", "preshared_password")
    @classmethod
    def reject_insecure_values(cls, value: str, info) -> str:
        if not value or value in INSECURE_VALUES:
            raise ValueError(f"{info.field_name.upper()} must be set to a unique, non-default value")
        return value


@lru_cache()
def get_settings() -> Settings:
    return Settings()
