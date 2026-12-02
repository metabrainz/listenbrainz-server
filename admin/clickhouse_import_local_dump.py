"""Load a local full Spark dump into the development ClickHouse database.

Run with ``python -m admin.clickhouse_import_local_dump --help``.
Stop the query worker before running this development-only helper.
"""

from contextlib import closing
from pathlib import Path

import click
from flask import current_app

from listenbrainz.clickhouse.query_worker.client import ClickHouseConnection
from listenbrainz.clickhouse.query_worker.listens.ftp import DumpType
from listenbrainz.clickhouse.query_worker.listens.import_state import set_import_state
from listenbrainz.clickhouse.query_worker.listens.load_dump import (
    COVERAGE_STATE, _load_parquet_files, _prepare_import, dump_coverage, read_archive,
)
from listenbrainz.db import listens
from listenbrainz.webserver import create_app


@click.command()
@click.argument("archive", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--replace", is_flag=True, required=True,
              help="Replace ALL ClickHouse listens and rebuild aggregates from this local dump.")
def main(archive, replace):
    """Import an uncompressed listenbrainz-spark-dump-*-full.tar without FTP.

    This uses internal importer functions from this checkout. Local dump IDs must
    not be mixed with public FTP imports; use another ClickHouse database for those.
    """
    with create_app().app_context():
        connection = ClickHouseConnection.from_config()
        if connection.host not in {"clickhouse", "localhost", "127.0.0.1"}:
            raise click.ClickException("This helper is only for local ClickHouse development.")
        files, timestamps = read_archive(archive)
        _, end = dump_coverage(timestamps, DumpType.FULL)
        if not files:
            raise click.ClickException("No Parquet files found; refusing to replace listens.")
        _prepare_import(connection, listens.engine, full_replacement=True)
        result = _load_parquet_files(files, connection, DumpType.FULL, workers=1)
        if result["errors"]:
            raise click.ClickException(str(result["errors"]))
        with closing(connection.connect()) as client:
            set_import_state(client, COVERAGE_STATE, end)
        current_app.logger.info("Local full dump imported: %s", result)
        click.echo(f"Imported {result['added']} listens; aggregates rebuilt.")


if __name__ == "__main__":
    main()
