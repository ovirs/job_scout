"""Who may call the ETL-facing endpoints: the ETL, presenting the service credential that the
webapp API and Airflow share through their environment. It is not a user login."""

import secrets

from pydantic import SecretStr


def authorised(configured: SecretStr | None, presented: str | None) -> bool:
    """Whether the presented credential is the configured one. With none configured, no
    request is."""
    if configured is None or presented is None:
        return False
    expected = configured.get_secret_value().encode()
    if not expected:
        return False  # an empty credential is no credential
    return secrets.compare_digest(presented.encode(), expected)
