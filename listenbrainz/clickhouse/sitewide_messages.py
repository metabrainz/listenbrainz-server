"""Sitewide reports share one CouchDB database and one result message per stat and range."""

RESULT = "clk_sitewide"
ENTITIES = ("artists", "releases", "release_groups", "recordings")
STATS = (*ENTITIES, "artist_map", "listening_activity", "era_activity", "artist_evolution_activity")
