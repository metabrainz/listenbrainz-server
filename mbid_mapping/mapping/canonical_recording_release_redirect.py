from mapping.bulk_table import BulkInsertTable


class CanonicalRecordingReleaseRedirect(BulkInsertTable):
    """
        This class creates the canonical recording releases table.
        This maps a recording mbid to the "most canonical" release that the recording appears on.

        For documentation on what each of the functions in this class does, please refer
        to the BulkInsertTable docs.
    """

    def __init__(self, select_conn, insert_conn=None, batch_size=None, unlogged=False):
        super().__init__("mapping.canonical_recording_release_redirect", select_conn, insert_conn, batch_size, unlogged)

    def get_create_table_columns(self):
        return [("id",                       "SERIAL"),
                ("recording_mbid",           "UUID NOT NULL"),
                ("release_mbid",             "UUID NOT NULL")]

    def get_insert_queries(self):
        return [
            """SELECT recording_mbid
                    , canonical_release_mbid AS release_mbid
                 FROM mapping.canonical_recording_redirect_tmp
            """,
            """SELECT recording_mbid
                    , release_mbid
                 FROM mapping.canonical_musicbrainz_data_tmp
            """
        ]

    def get_post_process_queries(self):
        # Compute the delta before taking the table-swap locks. The initial load
        # has no previous generation and is followed by a full metadata build.
        with self.insert_conn.cursor() as curs:
            curs.execute("SELECT to_regclass(%s)", (self.table_name,))
            existing = curs.fetchone()[0] is not None
        queries = ["""
            CREATE TABLE IF NOT EXISTS mapping.pending_release_changes (
                change_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                recording_mbid UUID NOT NULL
            )
        """, """
            CREATE TEMP TABLE IF NOT EXISTS release_changes (recording_mbid UUID NOT NULL)
        """, "TRUNCATE pg_temp.release_changes"]
        if existing:
            queries.append("""
                INSERT INTO pg_temp.release_changes
                     SELECT COALESCE(prev.recording_mbid, next_map.recording_mbid)
                       FROM mapping.canonical_recording_release_redirect prev
                  FULL JOIN mapping.canonical_recording_release_redirect_tmp next_map
                      USING (recording_mbid)
                      WHERE prev.release_mbid IS DISTINCT FROM next_map.release_mbid
            """)
        return queries

    def swap_into_production(self, no_swap_transaction=False, swap_conn=None):
        # Publish invalidations in the same transaction as the new mappings.
        conn = swap_conn or self.insert_conn
        with conn.cursor() as curs:
            curs.execute("""
                INSERT INTO mapping.pending_release_changes (recording_mbid)
                SELECT recording_mbid FROM pg_temp.release_changes
            """)
            curs.execute("DROP TABLE pg_temp.release_changes")
        super().swap_into_production(no_swap_transaction, conn)

    def get_index_names(self):
        return [("recording_mbid_ndx_canonical_recording_release_redirect", "recording_mbid", True)]

    def process_row(self, row):
        return [(row["recording_mbid"], row["release_mbid"])]
