"""What can keep Sanjuro from being installed or started. The page tells anyone who opens it the kind of problem; the log has the rest."""

import errno

INTERNET = "internet"  # this server can't reach what it needs
DOWNLOAD = "download"  # it was reached, and what came isn't right, or isn't there
ROOM = "room"  # the disk with the data folder is full
FOLDER = "folder"  # the data folder can't be written
LAUNCHER = "launcher"  # the release needs a newer launcher
RELEASE = "release"  # the release to install doesn't run on this Python
PYTHON = "python"  # the version that's installed doesn't run on this Python
DATA = "data"  # the database is from another version


class Problem(Exception):
    def __init__(self, kind, why):
        super().__init__(why)
        self.kind = kind


def of_disk(error):
    """An OSError from writing to the data folder, as a Problem."""
    return Problem(ROOM if error.errno in (errno.ENOSPC, errno.EDQUOT) else FOLDER, str(error))
