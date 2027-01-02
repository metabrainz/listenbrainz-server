import ftplib
import logging
import os
import time

from listenbrainz_spark import config
from listenbrainz_spark.constants import PUBLIC_LISTENBRAINZ_API_URL
from listenbrainz_spark.dump import DumpType, ListenbrainzDumpLoader
from listenbrainz_spark.exceptions import DumpInvalidException

logger = logging.getLogger(__name__)


class ListenBrainzFtpDumpLoader(ListenbrainzDumpLoader):

    def __init__(self):
        self.connect()

    def connect(self):
        """ Connect to FTP server.
        """
        try:
            self.connection = ftplib.FTP(config.FTP_SERVER_URI)
            self.connection.login()
        except ftplib.error_perm:
            logger.critical("Couldn't connect to FTP Server, try again...")
            raise SystemExit

    def close(self):
        self.connection.close()

    def list_dir(self, path=None, verbose=False):
        """ Lists the current directory
        Args:
            path (str): the directory to list, lists the current working dir if not provided
            verbose (bool): whether to return file properties or just file names
        Returns:
            [str]: a list of contents of the directory
        """
        files = []

        def callback(x):
            files.append(x)

        cmd = 'LIST' if verbose else 'NLST'
        if path:
            cmd += ' ' + path
        self.connection.retrlines(cmd, callback=callback)
        return files

    def list_dump_directories(self, dump_type: DumpType):
        if dump_type == DumpType.INCREMENTAL:
            dump_dir = os.path.join(config.FTP_LISTENS_DIR, 'incremental/')
        elif dump_type == DumpType.FULL:
            dump_dir = os.path.join(config.FTP_LISTENS_DIR, 'fullexport/')
        else:
            dump_dir = os.path.join(config.FTP_LISTENS_DIR, 'sample/')

        self.connection.cwd(dump_dir)
        directories = self.list_dir()
        if dump_type == DumpType.FULL:
            # the fullexport dir also contains the database dumps which have no listens in them
            directories = [x for x in directories if not x.replace('/', '').endswith('-db')]
        return directories

    def download_file_binary(self, src, dest):
        """ Download file `src` from the FTP server to `dest`

            Args:
                src (str): Path on FTP server to download file.
                dest (str): Path to save file locally.
        """
        with open(dest, 'wb') as f:
            try:
                self.connection.retrbinary('RETR {}'.format(src), f.write)
            except ftplib.error_perm as e:
                logger.critical("Could not download file: {}".format(str(e)))

    def download_dump(self, filename, directory):
        """ Download file with `filename` from FTP.

            Args:
                filename (str): File name of FTP dump.
                directory (str): Dir to save dump locally.

            Returns:
                dest_path (str): Local path where dump has been downloaded.
        """
        # Check if sha256 is present to validate the download, if not present don't download
        sha_filename = filename + '.sha256'
        dir_content = self.list_dir()
        sha_dest_path = os.path.join(directory, sha_filename)
        if sha_filename in dir_content:
            self.download_file_binary(sha_filename, sha_dest_path)
        else:
            raise DumpInvalidException("SHA256 checksum for the given file missing, aborting download.")
        dest_path = os.path.join(directory, filename)
        self.download_file_binary(filename, dest_path)

        logger.info("Verifying dump integrity...")
        calculated_sha = self._calc_sha256(dest_path)
        received_sha = self._read_sha_file(sha_dest_path)

        os.remove(sha_dest_path)
        if calculated_sha != received_sha:
            # Cleanup
            os.remove(dest_path)
            raise DumpInvalidException("""Received SHA256 checksum doesn't match the calculated checksum, aborting.
                                       Calculated SHA: {calculated_sha}. Received SHA: {received_sha}""".format(
                calculated_sha=calculated_sha, received_sha=received_sha))

        self.connection.cwd('/')
        return dest_path

    def download_listens(self, directory, listens_dump_id=None, dump_type: DumpType = DumpType.FULL) -> tuple[str, str, int]:
        """ Download listens to dir passed as an argument.

            Args:
                directory (str): Dir to save listens locally.
                listens_dump_id (int): Unique identifier of listens to be downloaded.
                    If not provided, most recent listens will be downloaded.
                dump_type: type of dump, full or incremental

            Returns:
                dest_path (str): Local path where listens have been downloaded.
                listens_file_name (str): name of downloaded listens dump.
                dump_id (int): Unique identifier of downloaded listens dump.
        """
        dump_directories = self.list_dump_directories(dump_type)

        listens_dump_list = sorted(dump_directories, key=lambda x: int(x.split('-')[2]))
        req_listens_dump = self.get_dump_name_to_download(listens_dump_list, listens_dump_id, 2)
        listens_file_name = self.get_listens_dump_file_name(req_listens_dump)
        dump_id = int(req_listens_dump.split('-')[2])

        self.connection.cwd(req_listens_dump)

        t0 = time.monotonic()
        logger.info('Downloading {} from FTP...'.format(listens_file_name))
        dest_path = self.download_dump(listens_file_name, directory)
        logger.info('Done. Total time: {:.2f} sec'.format(time.monotonic() - t0))
        return dest_path, listens_file_name, dump_id

    def load_listens(self, directory, listens_dump_id=None, dump_type: DumpType = DumpType.FULL) -> tuple[str, str, int]:
        return self.download_listens(directory, listens_dump_id, dump_type)

    def download_sample_dump(self, directory):
        dump_directories = self.list_dump_directories(DumpType.SAMPLE)
        dump_list = sorted(dump_directories, key=lambda x: int(x.split("-")[2]))
        if len(dump_list) == 0:
            raise Exception("No sample dump found")

        latest_dump = dump_list[-1]
        self.connection.cwd(latest_dump)

        parts = latest_dump.split("-")
        filename = f"listenbrainz-sample-dump-{parts[2]}-{parts[3]}.tar.zst"

        t0 = time.monotonic()
        logger.info(f"Downloading {latest_dump} from FTP...")
        dest_path = self.download_dump(filename , directory)
        logger.info(f"Done. Total time: {time.monotonic() - t0:.2f} sec")
        return dest_path

    def get_api_base_url(self):
        return PUBLIC_LISTENBRAINZ_API_URL
