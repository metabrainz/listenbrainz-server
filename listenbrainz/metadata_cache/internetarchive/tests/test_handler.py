import unittest
from listenbrainz.metadata_cache.internetarchive.handler import InternetArchiveHandler


class InternetArchiveHandlerTestCase(unittest.TestCase):

    def test_is_audio_file_accepts_audio_formats(self):

        self.assertTrue(InternetArchiveHandler.is_audio_file({"format": "VBR MP3"}))
        self.assertTrue(InternetArchiveHandler.is_audio_file({"format": "Flac"}))
        self.assertTrue(InternetArchiveHandler.is_audio_file({"format": "24bit Flac"}))

    def test_is_audio_file_rejects_non_audio_formats(self):

        self.assertFalse(InternetArchiveHandler.is_audio_file({"format": "Spectrogram"}))
        self.assertFalse(InternetArchiveHandler.is_audio_file({"format": "PNG"}))
        self.assertFalse(InternetArchiveHandler.is_audio_file({"format": "JPEG"}))
        self.assertFalse(InternetArchiveHandler.is_audio_file({"format": "Metadata"}))
        self.assertFalse(InternetArchiveHandler.is_audio_file({"format": "Columbia Peaks"}))
        self.assertFalse(InternetArchiveHandler.is_audio_file({"format": "Archive BitTorrent"}))
        self.assertFalse(InternetArchiveHandler.is_audio_file({"format": "Flac FingerPrint"}))

    def test_is_audio_file_missing_format(self):
        
        self.assertFalse(InternetArchiveHandler.is_audio_file({}))