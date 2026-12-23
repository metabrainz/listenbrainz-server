import pytest
from unittest.mock import MagicMock, patch
from listenbrainz.metadata_cache.internetarchive.handler import InternetArchiveHandler


def test_original_jpeg_is_preferred():
    identifier = "3-arturo-toscanini-ro-dukas"
    fake_item = MagicMock()
    fake_item.item_metadata = {
        "metadata": {
            "title": "Test recording",
            "creator": "Arturo Toscanini",
            "description": "",
        },
        "files": [
            {
                "name": "1 Arturo Toscanini, RO - Cherubini.png",
                "format": "PNG",
                "source": "derivative",
            },
            {
                "name": "Toscanini RO - Dell'Arte DA 9007 1938 1.jpg",
                "format": "JPEG",
                "source": "original",
            },
        ],
    }
    handler = InternetArchiveHandler.__new__(InternetArchiveHandler)
    mock_conn = MagicMock()
    with patch(
        "listenbrainz.metadata_cache.internetarchive.handler.internetarchive.get_item",
        return_value=fake_item,
    ):
        handler.process_identifier(identifier, mock_conn)
    params = mock_conn.execute.call_args[0][1]
    expected = (
        f"https://archive.org/download/{identifier}/"
        "Toscanini RO - Dell'Arte DA 9007 1938 1.jpg"
    )
    assert params["artwork_url"] == expected


@pytest.mark.parametrize(
    "files, expected_artwork",
    [
        # Original JPEG should be preferred over original PNG.
        (
            [
                {
                    "name": "cover.png",
                    "format": "PNG",
                    "source": "original",
                },
                {
                    "name": "cover.jpg",
                    "format": "JPEG",
                    "source": "original",
                },
            ],
            "cover.jpg",
        ),
        # Original JPG should be preferred over derivative PNG.
        (
            [
                {
                    "name": "waveform.png",
                    "format": "PNG",
                    "source": "derivative",
                },
                {
                    "name": "cover.jpg",
                    "format": "JPG",
                    "source": "original",
                },
            ],
            "cover.jpg",
        ),
        # Original PNG should be selected when no original JPEG exists.
        (
            [
                {
                    "name": "waveform.png",
                    "format": "PNG",
                    "source": "derivative",
                },
                {
                    "name": "cover.png",
                    "format": "PNG",
                    "source": "original",
                },
            ],
            "cover.png",
        ),
        # Only derivative images: don't use a generated one as cover art.
        (
            [
                {"name": "waveform.png", "format": "PNG", "source": "derivative"},
                {"name": "thumbnail.jpg", "format": "JPEG", "source": "derivative"},
            ],
            None,
        ),
        # If there are no images, artwork_url should remain None.
        (
            [
                {
                    "name": "recording.mp3",
                    "format": "MP3",
                    "source": "original",
                },
            ],
            None,
        ),
        # Real-world shape: audio plus generated images, but no uploaded scan.
        (
            [
                {"name": "track.flac", "format": "Flac", "source": "original"},
                {"name": "track.png", "format": "PNG", "source": "derivative",
                         "original": "track.flac"},
                {"name": "track_spectrogram.png", "format": "Spectrogram",
                         "source": "derivative", "original": "track.flac"},
            ],
            None,
        ),
        # Unknown source is preferred over a derivative.
        (
            [
                {"name": "waveform.png", "format": "PNG", "source": "derivative"},
                {"name": "cover.jpg", "format": "JPEG"},
            ],
            "cover.jpg",
        ),
    ],
)
def test_artwork_fallback_cases(files, expected_artwork):
    identifier = "test-recording"
    fake_item = MagicMock()
    fake_item.item_metadata = {
        "metadata": {
            "title": "Test recording",
            "creator": "Test Artist",
            "description": "",
        },
        "files": files,
    }
    handler = InternetArchiveHandler.__new__(InternetArchiveHandler)
    mock_conn = MagicMock()
    with patch(
        "listenbrainz.metadata_cache.internetarchive.handler.internetarchive.get_item",
        return_value=fake_item,
    ):
        handler.process_identifier(identifier, mock_conn)
    params = mock_conn.execute.call_args[0][1]
    if expected_artwork is None:
        assert params["artwork_url"] is None
    else:
        assert params["artwork_url"] == (
            f"https://archive.org/download/{identifier}/{expected_artwork}"
        )


def test_audio_stream_urls_are_preserved():
    identifier = "test-recording"
    fake_item = MagicMock()
    fake_item.item_metadata = {
        "metadata": {
            "title": "Test recording",
            "creator": "Test Artist",
            "description": "",
        },
        "files": [
            {
                "name": "track.mp3",
                "format": "MP3",
                "source": "original",
            },
            {
                "name": "cover.jpg",
                "format": "JPEG",
                "source": "original",
            },
        ],
    }
    handler = InternetArchiveHandler.__new__(InternetArchiveHandler)
    mock_conn = MagicMock()
    with patch(
        "listenbrainz.metadata_cache.internetarchive.handler.internetarchive.get_item",
        return_value=fake_item,
    ):
        handler.process_identifier(identifier, mock_conn)
    params = mock_conn.execute.call_args[0][1]
    assert params["stream_urls"] == [
        f"https://archive.org/download/{identifier}/track.mp3"
    ]
