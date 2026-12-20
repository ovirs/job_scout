from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class EtlSettings(BaseSettings):
    """All the ETL's own configuration, read from environment variables. The ETL keeps no
    application state: what it works from (the Watchlist, the Searches) it reads from the
    webapp's API."""

    # Compose passes unset optional variables as empty strings; read those as not set
    model_config = SettingsConfigDict(env_ignore_empty=True)

    # Where the webapp's API is, e.g. http://api:8000
    job_scout_api_url: str

    # The credential the ETL presents on every ETL-facing endpoint, shared with the webapp
    etl_service_token: SecretStr

    # How long a failed call to the webapp waits before its first retry; each later retry
    # waits twice as long as the one before
    api_retry_wait_seconds: float = 2.0
