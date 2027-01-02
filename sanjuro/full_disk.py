"""When there's no free space left where Sanjuro keeps its data. Pages can still be read and videos watched, but nothing can be saved."""

import errno
import shutil
from contextlib import contextmanager

from sqlalchemy.exc import OperationalError

WHY = "There’s no free space left where Sanjuro keeps its data."

# Less free space than this is none: a picture wouldn't fit, or only part of it.
NONE_LEFT = 1_000_000


def look(folder):
    """Raise what a full disk would, if `folder`'s is full: for after a program of its own wrote there, which only says that it
    failed."""
    if shutil.disk_usage(folder).free < NONE_LEFT:
        raise OSError(errno.ENOSPC, "No space left on device", str(folder))


def caused(error):
    """Whether an error says that the disk is full: a file's, or the database's."""
    if isinstance(error, OperationalError):
        return "disk is full" in str(error.orig)
    return isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT)


@contextmanager
def without_it():
    """For something a page saves on the side: when the disk is full, go on without it."""
    try:
        yield
    except (OSError, OperationalError) as error:
        if not caused(error):
            raise


def words(error):
    """What a run that ended with this error says on its page."""
    return WHY if caused(error) else f"{type(error).__name__}: {error}"
