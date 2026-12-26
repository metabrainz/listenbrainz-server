"""Subsonic protocol handling, independent of provider storage and verification."""
import hashlib
import logging
import re
import secrets
import time

import requests

from listenbrainz.domain.external_service import ExternalServiceAPIError
from listenbrainz.domain.service_urls import normalize_service_url, service_api_url


class SubsonicError(ExternalServiceAPIError):
    """A sanitized failure with metadata that services can translate for their users."""

    def __init__(self, message, stage, *, http_status=None, code=None, timed_out=False):
        super().__init__(message)
        self.stage = stage
        self.http_status = http_status
        self.code = code
        self.timed_out = timed_out

    @property
    def is_authentication_error(self):
        return self.http_status in {401, 403} or self.code in {40, 41, 42, 43, 44}


class SubsonicClient:
    def __init__(self, base_url, service_name, *, suffix="", version="1.16.1",
                 client_name="listenbrainz", logger=None):
        try:
            self.base_url = normalize_service_url(base_url)
        except ValueError as error:
            raise SubsonicError(str(error), "invalid_url") from None
        if suffix not in {"", ".view"}:
            raise SubsonicError("Invalid Subsonic API suffix.", "invalid_url")
        self.service_name = service_name
        self.suffix = suffix
        self.version = version
        self.client_name = client_name
        self.logger = logger if logger is not None else logging.getLogger(__name__)

    @staticmethod
    def generate_token(password):
        """Generate a reusable Subsonic token/salt pair without normalizing the password."""
        salt = secrets.token_hex(16)
        # Subsonic requires MD5(password + salt) for its authentication token:
        # https://www.subsonic.org/pages/api.jsp#authentication
        return hashlib.md5((password + salt).encode("utf-8")).hexdigest(), salt

    def auth_params(self, auth):
        return {
            "u": auth["username"], "t": auth["md5_auth_token"], "s": auth["salt"],
            "v": self.version, "c": self.client_name, "f": "json",
        }

    def request(self, method, auth, params=None, *, timeout=10, user_id=None):
        """Return a successful Subsonic envelope; never expose upstream bodies or URLs in errors."""
        started = time.monotonic()
        if not isinstance(method, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", method):
            raise SubsonicError("Invalid Subsonic API method.", "invalid_url")
        try:
            endpoint = service_api_url(self.base_url, f"/rest/{method}{self.suffix}")
        except ValueError as error:
            raise SubsonicError(str(error), "invalid_url") from None
        try:
            response = requests.get(endpoint, params={**(params or {}), **self.auth_params(auth)}, timeout=timeout)
        except requests.RequestException as error:
            self.logger.warning(
                "%s request failed user_id=%s method=%s stage=request exception_type=%s elapsed_ms=%d",
                self.service_name, user_id, method, type(error).__name__, (time.monotonic() - started) * 1000,
            )
            timed_out = isinstance(error, requests.Timeout)
            message = f"{self.service_name} timed out." if timed_out else f"Could not reach {self.service_name}."
            raise SubsonicError(message, "request", timed_out=timed_out) from None

        def fail(stage, message, code=None):
            # Response bodies, headers, URLs and exception strings can contain credentials.
            content_type = response.headers.get("Content-Type", "").lower()
            response_format = "json" if "json" in content_type else "xml" if "xml" in content_type else "other"
            self.logger.warning(
                "%s request failed user_id=%s method=%s stage=%s http_status=%s "
                "response_format=%s response_bytes=%d subsonic_error_code=%s elapsed_ms=%d",
                self.service_name, user_id, method, stage, response.status_code, response_format,
                len(response.content), code, (time.monotonic() - started) * 1000,
            )
            raise SubsonicError(message, stage, http_status=response.status_code, code=code) from None

        if not response.ok:
            fail("http", f"{self.service_name} returned HTTP {response.status_code}.")
        try:
            payload = response.json()
        except ValueError:
            fail("invalid_json", f"{self.service_name} returned an invalid JSON response.")
        result = payload.get("subsonic-response") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            fail("missing_subsonic_response", f"{self.service_name} returned an unexpected response.")
        if result.get("status") != "ok":
            error = result.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            code = code if type(code) is int else None
            description = f" (Subsonic error {code})" if code is not None else ""
            fail("subsonic_error", f"{self.service_name} could not complete the request{description}.", code)
        return result
