"""Per-user listen counts by the service or program the listens were played with."""
from collections import defaultdict

from listenbrainz.clickhouse.query_worker.daily_activity import activity_window
from listenbrainz.clickhouse.query_worker.listens.aggregate_tables import DAILY_LISTEN_SOURCE_COUNTS
from listenbrainz.clickhouse.query_worker.stats import StatsRange, refresh_stats

# The canonical music service domains and their names, as documented for submissions in
# docs/users/json.rst. Clients may send other subdomains, such as open.spotify.com.
MUSIC_SERVICE_NAMES = {
    "spotify.com": "Spotify",
    "bandcamp.com": "Bandcamp",
    "youtube.com": "YouTube",
    "music.youtube.com": "YouTube Music",
    "deezer.com": "Deezer",
    "tidal.com": "TIDAL",
    "music.apple.com": "Apple Music",
    "archive.org": "Internet Archive",
    "soundcloud.com": "SoundCloud",
    "jamendo.com": "Jamendo Music",
    "play.google.com": "Google Play Music",
}

# Names that clients send in music_service_name, the deprecated listening_from or media_player.
SOURCE_ALIASES = {
    **{name.casefold(): name for name in MUSIC_SERVICE_NAMES.values()},
    "jamendo": "Jamendo Music",
    "listenbrainz web": "Added manually",
}

UNKNOWN_SOURCE = "Unknown"
OTHER_SOURCES = "Other"
# Users can have hundreds of distinct free-text sources. Keep the largest and sum the rest.
MAX_SOURCES = 25


def _service_name(value):
    """The name of a music service given by a domain or URL, or None."""
    host = value.split("://", 1)[-1].split("/", 1)[0].removeprefix("www.")
    # Match the most specific known domain first, so music.youtube.com stays YouTube Music.
    labels = host.split(".")
    for i in range(len(labels) - 1):
        name = MUSIC_SERVICE_NAMES.get(".".join(labels[i:]))
        if name is not None:
            return name
    return None


def normalize_source(value):
    """Map a submitted source to the name shown to users, and a key that groups its spellings."""
    value = value.strip()
    if not value:
        return UNKNOWN_SOURCE, UNKNOWN_SOURCE.casefold()
    key = value.casefold()
    name = SOURCE_ALIASES.get(key) or _service_name(key)
    if name is not None:
        return name, name.casefold()
    return value, key


def summarize_sources(counts):
    """Merge the spellings of each source and order the sources by listens.

    ``counts`` holds (submitted source, listen count) pairs. A source that is not a known
    service is shown with its most frequent spelling. Sources beyond MAX_SOURCES are summed
    into OTHER_SOURCES, so the counts always add up to the user's listens in the range.
    """
    totals = defaultdict(int)
    spellings = defaultdict(lambda: defaultdict(int))
    for source, listen_count in counts:
        name, key = normalize_source(source)
        totals[key] += listen_count
        spellings[key][name] += listen_count

    sources = [
        # Prefer the most used spelling, then the alphabetically first for a stable result.
        (min(spellings[key].items(), key=lambda item: (-item[1], item[0]))[0], total)
        for key, total in totals.items()
    ]
    sources.sort(key=lambda source: (-source[1], source[0].casefold(), source[0]))

    if len(sources) > MAX_SOURCES:
        kept = sources[:MAX_SOURCES - 1]
        other = sum(total for name, total in sources[MAX_SOURCES - 1:])
        # A user's own source called "Other" joins the remainder rather than appearing twice.
        other += sum(total for name, total in kept if name.casefold() == OTHER_SOURCES.casefold())
        sources = [(name, total) for name, total in kept if name.casefold() != OTHER_SOURCES.casefold()]
        sources.append((OTHER_SOURCES, other))
    return [{"source": name, "listen_count": total} for name, total in sources]


def listen_source_rows(client, start_day, end_day, users=None):
    user_filter = "AND user_id IN {users:Array(UInt32)}" if users is not None else ""
    query = f"""
        SELECT user_id, groupArray((listen_source, total))
          FROM (
                SELECT user_id, listen_source, sum(listen_count) AS total
                  FROM {{{DAILY_LISTEN_SOURCE_COUNTS.name}:Identifier}}
                 WHERE day >= {{start:Date}} AND day < {{end:Date}} {user_filter}
                 GROUP BY user_id, listen_source
                HAVING total > 0
          )
      GROUP BY user_id
    """
    parameters = {"start": start_day, "end": end_day, "users": users}
    with client.query_rows_stream(query, parameters=parameters) as rows:
        for user_id, counts in rows:
            yield {"user_id": user_id, "data": summarize_sources(counts)}


def _listen_sources_range(client, stats_range, as_of):
    start, end, end_day = activity_window(stats_range, as_of)
    return StatsRange(start, end, end_day, lambda users: listen_source_rows(client, start.date(), end_day, users))


def listen_sources(stats_ranges=None, incremental=False):
    def prepare_ranges(client, as_of):
        return lambda stats_range: _listen_sources_range(client, stats_range, as_of)

    yield from refresh_stats("listen_sources", stats_ranges, DAILY_LISTEN_SOURCE_COUNTS, prepare_ranges, incremental)
