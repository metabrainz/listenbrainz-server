import click
import orjson

from data.model.common_stat import ALLOWED_STATISTICS_RANGE
from listenbrainz.clickhouse.jobs import add_job
from listenbrainz.webserver import create_app


cli = click.Group()


def send_request_to_clickhouse(query, **params):
    """Queue a persistent ClickHouse query job."""
    with create_app().app_context():
        add_job(query, params)

    click.echo(f"Request sent: {query}")


@cli.command(name="init_schema")
def init_schema():
    """Create the ClickHouse schema."""
    send_request_to_clickhouse("clickhouse.schema.init")


@cli.command(name="update_metadata_cache")
def update_metadata_cache():
    """Refresh the MusicBrainz and ListenBrainz metadata tables in ClickHouse."""
    send_request_to_clickhouse("clickhouse.update_metadata_cache")


@cli.command(name="maintain_live_stats")
def maintain_live_stats():
    """Recount the live stats from newly ingested listens."""
    send_request_to_clickhouse("clickhouse.maintain_live_stats")


@cli.command(name="trim_live_stats")
def trim_live_stats():
    """Remove deleted listens past the redelivery window and day notifications no stats range needs."""
    send_request_to_clickhouse("clickhouse.trim_live_stats")


@cli.command(name="import_full_dump")
@click.option("--dump-id", type=click.IntRange(min=1), default=None, help="Import this full dump; defaults to the latest.")
@click.option("--workers", type=int, default=4, help="Number of parallel workers for loading")
def import_full_dump(workers: int, dump_id: int | None):
    """Download a full dump from FTP and replace the ClickHouse listens."""
    send_request_to_clickhouse("clickhouse.import_full_dump", workers=workers, dump_id=dump_id)


@cli.command(name="import_incremental_dump")
@click.option("--dump-id", type=click.IntRange(min=1), default=None,
              help="Import only this incremental dump, requiring continuous coverage.")
@click.option("--workers", type=int, default=4, help="Number of parallel workers for loading")
@click.option("--max-dumps", type=click.IntRange(min=1), default=None,
              help="Load at most this many dumps in one run; defaults to the whole backlog.")
def import_incremental_dump(workers: int, max_dumps: int | None, dump_id: int | None):
    """Import a selected incremental dump or catch up on all pending dumps."""
    if dump_id is not None and max_dumps is not None:
        raise click.UsageError("--dump-id and --max-dumps cannot be used together")
    send_request_to_clickhouse("clickhouse.import_incremental_dump", workers=workers, max_dumps=max_dumps, dump_id=dump_id)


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


if __name__ == '__main__':
    cli()
