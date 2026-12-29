"""CouchDB document keys for the two entity listener reports."""

ENTITIES = {"artists": "artist_mbid", "release_groups": "release_group_mbid"}
KEYS = {f"{entity}_listeners": key for entity, key in ENTITIES.items()}
