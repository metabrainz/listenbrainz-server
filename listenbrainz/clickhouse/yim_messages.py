"""Year in Music job and result names shared by the CLI, worker and consumer."""

from listenbrainz.db.year_in_music import LAST_FM_FOUNDING_YEAR


START = "clk_yim_start"
BATCH = "clk_yim_batch"
END = "clk_yim_end"

# Both UTC boundaries must fit in a ClickHouse Date (last day 2149-06-06).
FIRST_YEAR = LAST_FM_FOUNDING_YEAR
LAST_YEAR = 2148


def validate_year(year):
    if type(year) is not int or not FIRST_YEAR <= year <= LAST_YEAR:
        raise ValueError(f"Invalid Year in Music year: {year}")
