import re
import secrets
import unicodedata
from datetime import datetime


def slugify(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return value


def make_reference(prefix: str) -> str:
    """Human friendly reference, e.g. CMD-2611-7F3A."""
    return f"{prefix}-{datetime.now():%d%m}-{secrets.token_hex(2).upper()}"
