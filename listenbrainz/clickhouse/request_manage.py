import click
import orjson

from data.model.common_stat import ALLOWED_STATISTICS_RANGE
from listenbrainz.clickhouse import listener_messages, sitewide_messages, yim_messages
from listenbrainz.clickhouse.jobs import add_job
from listenbrainz.clickhouse.query_worker.year_in_music import REPORTS
from listenbrainz.webserver import create_app


cli = click.Group()

STATS = ("artists", "artist_map", "release_groups", "recordings", "daily_activity", "listening_activity",
         "era_activity", "artist_evolution_activity", "genre_activity")


def send_request_to_clickhouse(query, **params):
    """Queue a persistent ClickHouse query job."""
    with create_app().app_context():
        add_job(query, params)

    click.echo(f"Request sent: {query}")


@cli.command(name="init_schema")
def init_schema():
    """Create or upgrade ClickHouse ingestion, publication and popularity tables."""
    send_request_to_clickhouse("clickhouse.schema.init")


@cli.command(name="update_metadata_cache")
def update_metadata_cache():
    """Refresh the MusicBrainz and ListenBrainz metadata tables in ClickHouse."""
    send_request_to_clickhouse("clickhouse.update_metadata_cache")


@cli.command(name="popularity")
@click.option("--incremental", is_flag=True, help="Recount changed users since the last successful publication.")
def popularity(incremental):
    """Refresh ListenBrainz popularity in the listens database."""
    send_request_to_clickhouse("clickhouse.popularity", incremental=incremental)


@cli.command(name="cron_refresh_popularity")
def cron_refresh_popularity():
    """Include changes since the last scheduled maintenance run in this week's popularity."""
    with create_app().app_context():
        add_job("clickhouse.maintain_live_stats", {})
        add_job("clickhouse.popularity", {"incremental": True})

    click.echo("Requested live stats maintenance and incremental popularity")


@cli.command(name="maintain_live_stats")
def maintain_live_stats():
    """Recount the live stats from newly ingested listens."""
    send_request_to_clickhouse("clickhouse.maintain_live_stats")


@cli.command(name="cron_refresh_live_stats")
def cron_refresh_live_stats():
    """Recount the live stats, then incrementally refresh every user stat over every range.

    The worker claims jobs in the order they were queued, so the refreshes see the new counts.
    """
    with create_app().app_context():
        add_job("clickhouse.maintain_live_stats", {})
        for stat in STATS:
            add_job(f"clickhouse.{stat}", {"stats_ranges": ALLOWED_STATISTICS_RANGE, "incremental": True})

    click.echo("Requested live stats maintenance and incremental refreshes of " + ", ".join(STATS))


@cli.command(name="sitewide_stats")
@click.option("--range", "stats_ranges", type=click.Choice(ALLOWED_STATISTICS_RANGE), multiple=True,
              help="Range to refresh. Repeat to select several. Defaults to all ranges.")
@click.option("--stat", "stats", type=click.Choice(sitewide_messages.STATS), multiple=True,
              help="Sitewide report to refresh. Repeat to select several. Defaults to all reports.")
def sitewide_stats(stats_ranges, stats):
    """Write sitewide comparisons to CouchDB from the existing live counts."""
    send_request_to_clickhouse("clickhouse.sitewide_stats", stats_ranges=stats_ranges or ALLOWED_STATISTICS_RANGE,
                               stats=stats or sitewide_messages.STATS)


@cli.command(name="cron_refresh_sitewide_stats")
def cron_refresh_sitewide_stats():
    """Refresh all sitewide reports from the existing live counts in one job."""
    send_request_to_clickhouse("clickhouse.sitewide_stats")


@cli.command(name="entity_listeners")
@click.option("--entity", "entities", type=click.Choice(listener_messages.ENTITIES), multiple=True,
              help="Entity to refresh. Repeat to select both. Defaults to both.")
@click.option("--range", "stats_ranges", type=click.Choice(ALLOWED_STATISTICS_RANGE), multiple=True,
              help="Range to refresh. Repeat to select several. Defaults to all ranges.")
def entity_listeners(entities, stats_ranges):
    """Publish top listener comparisons for artists and release groups from existing live counts."""
    send_request_to_clickhouse("clickhouse.entity_listeners", entities=entities or tuple(listener_messages.ENTITIES),
                               stats_ranges=stats_ranges or ALLOWED_STATISTICS_RANGE)


@cli.command(name="year_in_music")
@click.option("--year", type=click.IntRange(yim_messages.FIRST_YEAR, yim_messages.LAST_YEAR), required=True)
@click.option("--stat", "stats", type=click.Choice(tuple(REPORTS)), multiple=True,
              help="Include this stat. Repeat to select several. Defaults to all stats.")
def year_in_music(year, stats):
    """Build a separate Year in Music comparison for one calendar year."""
    send_request_to_clickhouse("clickhouse.year_in_music", year=year, stats=stats or None)


@cli.command(name="trim_live_stats")
def trim_live_stats():
    """Remove deleted listens past the redelivery window and day notifications no stats range needs."""
    send_request_to_clickhouse("clickhouse.trim_live_stats")


@cli.command(name="backfill_genre_counts")
def backfill_genre_counts():
    """Count the genres of the listens stored before the genre counts existed, for genre activity.

    Resumes after the last user partition it finished. Genre activity is skipped until it completes.
    """
    send_request_to_clickhouse("clickhouse.backfill_genre_counts")


@cli.command(name="backfill")
@click.option("--capture-lsn", required=True, help="Primary WAL position recorded after enabling live capture.")
@click.option("--partition", "partitions", multiple=True, help="Read only these listen partition(s).")
@click.option("--page-size", type=click.IntRange(1, 50_000), default=20_000, show_default=True)
@click.option("--max-pages-per-partition", type=click.IntRange(min=1), help="Stop after this many pages per partition.")
@click.option("--rows-per-second", type=click.IntRange(min=1), help="Most listens to read per second.")
@click.option("--status", is_flag=True, help="Show durable progress without scanning listens.")
def backfill(capture_lsn, partitions, page_size, max_pages_per_partition, rows_per_second, status):
    """Backfill ClickHouse directly from PostgreSQL or resume a previous run.

    Partitions are scanned one at a time. To scan several at once, run one command per --partition.
    """
    from listenbrainz.clickhouse.ingestion.backfill import run_backfill

    app = create_app()
    with app.app_context():
        try:
            results = run_backfill(app.config, capture_lsn, partitions, page_size=page_size,
                                   max_pages=max_pages_per_partition, rows_per_second=rows_per_second, status=status)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
    for name, rows, complete in results:
        click.echo(f"{name} {rows} rows {'complete' if complete else 'in progress'}")


@cli.command(name="verify_backfill")
@click.option("--first-user", type=click.IntRange(0, 2**31 - 1), required=True)
@click.option("--last-user", type=click.IntRange(0, 2**31 - 1), required=True)
def verify_backfill(first_user, last_user):
    """Compare effective ClickHouse listen keys and versions with the source."""
    from listenbrainz.clickhouse.ingestion.verify import verify_range

    if first_user > last_user:
        raise click.UsageError("--first-user must be at or below --last-user")
    app = create_app()
    with app.app_context():
        result = verify_range(app.config, first_user, last_user)
    click.echo(orjson.dumps(result).decode())
    if not result["matches"]:
        raise click.ClickException("Source and effective ClickHouse listens differ")


def stats_options(command):
    command = click.option("--incremental", is_flag=True,
                           help="Refresh users affected since the last published run for each range.")(command)
    return click.option("--range", "stats_ranges", type=click.Choice(ALLOWED_STATISTICS_RANGE), multiple=True,
                        help="Stats range to refresh. Repeat to select several. Defaults to all ranges.")(command)


@cli.command(name="artists")
@stats_options
def artists(stats_ranges, incremental):
    """Compute per-user top artists and store the results in CouchDB."""
    send_request_to_clickhouse("clickhouse.artists", stats_ranges=stats_ranges or ALLOWED_STATISTICS_RANGE,
                               incremental=incremental)


@cli.command(name="artist_map")
@stats_options
def artist_map(stats_ranges, incremental):
    """Compute per-user artist maps and store the results in CouchDB."""
    send_request_to_clickhouse("clickhouse.artist_map", stats_ranges=stats_ranges or ALLOWED_STATISTICS_RANGE,
                               incremental=incremental)


@cli.command(name="release_groups")
@stats_options
def release_groups(stats_ranges, incremental):
    """Compute per-user top release groups and store the results in CouchDB."""
    send_request_to_clickhouse("clickhouse.release_groups", stats_ranges=stats_ranges or ALLOWED_STATISTICS_RANGE,
                               incremental=incremental)


@cli.command(name="recordings")
@stats_options
def recordings(stats_ranges, incremental):
    """Compute per-user top recordings and store the results in CouchDB."""
    send_request_to_clickhouse("clickhouse.recordings", stats_ranges=stats_ranges or ALLOWED_STATISTICS_RANGE,
                               incremental=incremental)


@cli.command(name="daily_activity")
@stats_options
def daily_activity(stats_ranges, incremental):
    """Compute user daily activity and store it in CouchDB."""
    send_request_to_clickhouse("clickhouse.daily_activity", stats_ranges=stats_ranges or ALLOWED_STATISTICS_RANGE,
                               incremental=incremental)


@cli.command(name="listening_activity")
@stats_options
def listening_activity(stats_ranges, incremental):
    """Compute user listening activity and store it in CouchDB."""
    send_request_to_clickhouse("clickhouse.listening_activity", stats_ranges=stats_ranges or ALLOWED_STATISTICS_RANGE,
                               incremental=incremental)


@cli.command(name="era_activity")
@stats_options
def era_activity(stats_ranges, incremental):
    """Compute user listens by release year and store them in CouchDB."""
    send_request_to_clickhouse("clickhouse.era_activity", stats_ranges=stats_ranges or ALLOWED_STATISTICS_RANGE,
                               incremental=incremental)


@cli.command(name="artist_evolution_activity")
@stats_options
def artist_evolution_activity(stats_ranges, incremental):
    """Compute user listens to their top artists over time and store them in CouchDB."""
    send_request_to_clickhouse("clickhouse.artist_evolution_activity",
                               stats_ranges=stats_ranges or ALLOWED_STATISTICS_RANGE, incremental=incremental)


@cli.command(name="genre_activity")
@stats_options
def genre_activity(stats_ranges, incremental):
    """Compute user listens to their top genres by hour and store them in CouchDB."""
    send_request_to_clickhouse("clickhouse.genre_activity", stats_ranges=stats_ranges or ALLOWED_STATISTICS_RANGE,
                               incremental=incremental)


if __name__ == '__main__':
    cli()
