"""URL syntax rules for user-configurable music services.

These helpers do not restrict destination IPs or redirects and are not, on their
own, an SSRF boundary. Network policy belongs in the outbound transport.
"""

import re
from urllib.parse import urlsplit, urlunsplit


def normalize_service_url(url: str) -> str:
    """Validate an HTTP(S) base URL, preserving an installation subpath."""
    if not isinstance(url, str) or not url:
        raise ValueError("Server URL must be a non-empty string.")
    # Check before parsing: urlsplit silently removes some control characters.
    if any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in url):
        raise ValueError("Server URL must not contain whitespace or control characters.")
    if "\\" in url:
        raise ValueError("Server URL must not contain backslashes.")
    # Reject even empty query/fragment delimiters, which affect path appending.
    if "?" in url or "#" in url:
        raise ValueError("Server URL must not include a query string or fragment.")
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid server URL hostname or port.") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not hostname:
        raise ValueError("Server URL must include http:// or https:// and a hostname.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Server URL must not include credentials.")
    if "%" in parsed.netloc or parsed.netloc.endswith(":") or port == 0:
        raise ValueError("Invalid server URL hostname or port.")
    if not re.fullmatch(r"(?:\[[^\[\]]+\]|[^:\[\]]+)(?::[0-9]+)?", parsed.netloc):
        raise ValueError("Invalid server URL hostname or port.")
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


def service_api_url(base_url: str, api_path: str) -> str:
    """Append a code-defined API path without replacing an installation subpath."""
    parsed = urlsplit(normalize_service_url(base_url))
    if not api_path.startswith("/") or api_path.startswith("//") or any(
        character in api_path for character in "?#\\"
    ):
        raise ValueError("Invalid service API path.")
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path + api_path, "", ""))
