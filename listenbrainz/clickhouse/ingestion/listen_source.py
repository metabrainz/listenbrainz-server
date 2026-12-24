"""The service or program a listen was submitted from, taken from its additional_info.

The source is the first of these fields that is set: a music service says more than the player, and
the player more than the scrobbler. It is trimmed and cut to LISTEN_SOURCE_MAX_LENGTH characters.
"""

LISTEN_SOURCE_FIELDS = ("music_service", "music_service_name", "listening_from", "media_player", "submission_client")
LISTEN_SOURCE_MAX_LENGTH = 100
_TRIMMED = " \t\r\n"


def listen_source(additional_info):
    """The source of a listen with the given additional_info, or '' if it names none."""
    if not isinstance(additional_info, dict):
        return ""
    for field in LISTEN_SOURCE_FIELDS:
        value = additional_info.get(field)
        if isinstance(value, str):
            value = value.strip(_TRIMMED)
            if value:
                return value[:LISTEN_SOURCE_MAX_LENGTH]
    return ""


def listen_source_sql(data):
    """SQL for listen_source() over the jsonb listen ``data`` of the listens database."""
    fields = ", ".join(
        f"NULLIF(btrim({data}->'additional_info'->>'{field}', E'{_TRIMMED.encode('unicode_escape').decode()}'), '')"
        for field in LISTEN_SOURCE_FIELDS
    )
    return f"COALESCE(left(COALESCE({fields}), {LISTEN_SOURCE_MAX_LENGTH}), '')"
