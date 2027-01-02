"""Putting a finished file in place so that even a power cut leaves the old one, the new one or none, and never an empty one.

Renaming alone isn't enough: the new name can reach the storage before what's in the file does.
"""

import os


def put(written, destination):
    """Rename `written`, a finished file beside it, to `destination`, once what's in it is on the storage."""
    with open(written, "rb+") as file:
        os.fsync(file.fileno())
    os.replace(written, destination)


def there(path):
    """Whether the file is there with something in it: older versions could leave an empty one behind."""
    try:
        return path.stat().st_size > 0
    except OSError:
        return False
