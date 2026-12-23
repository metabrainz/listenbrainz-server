"""Fields shared by the popularity queries and their result handlers."""

START = "clk_popularity_start"
BATCH = "clk_popularity"
END = "clk_popularity_end"

COUNTS = ("total_listen_count", "total_user_count")
COLUMNS = {
    "artist": ("artist_mbid", *COUNTS),
    "recording": ("recording_mbid", *COUNTS),
    "release_group": ("release_group_mbid", *COUNTS),
    "top_recording": ("artist_mbid", "recording_mbid", *COUNTS),
    "top_release_group": ("artist_mbid", "release_group_mbid", *COUNTS),
}
