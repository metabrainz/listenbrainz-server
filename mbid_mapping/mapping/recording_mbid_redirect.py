from mapping.bulk_table import BulkInsertTable


class RecordingMBIDRedirect(BulkInsertTable):
    """Copy MusicBrainz recording merges to the listens DB for local lookups."""

    def __init__(self, select_conn, insert_conn=None, unlogged=False):
        super().__init__("mapping.recording_mbid_redirect", select_conn, insert_conn, unlogged=unlogged)

    def get_create_table_columns(self):
        return [("old_mbid", "UUID NOT NULL"), ("new_mbid", "UUID NOT NULL")]

    def get_insert_queries(self):
        return ["""
            SELECT redirect.gid AS old_mbid, recording.gid AS new_mbid
              FROM musicbrainz.recording_gid_redirect redirect
              JOIN musicbrainz.recording recording ON recording.id = redirect.new_id
        """]

    def get_index_names(self):
        return [("recording_mbid_redirect_old_mbid_idx", "old_mbid", True),
                ("recording_mbid_redirect_new_mbid_idx", "new_mbid", False)]

    def process_row(self, row):
        return [(row["old_mbid"], row["new_mbid"])]
