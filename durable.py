"""Writes that survive a power cut. A file's contents and its name are saved separately: fsync() on the file covers the
first, and the second needs one on the folder."""
import os

def sync_folder(path):
    """Put the folder entry of `path` on disk. Best effort: not every filesystem allows it, and the file is written by then."""
    try:
        fd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
        try: os.fsync(fd)
        finally: os.close(fd)
    except OSError: pass

def replace(tmp, path):
    """os.replace() that lasts. The caller has already fsynced `tmp`."""
    os.replace(tmp, path); sync_folder(path)
