"""Files the same way on macOS, Windows and Linux: text as UTF-8 with \\n line endings, folder
listings sorted (each system lists in its own order), and locks shared by every defuddle run."""

import os, sys, time


def write_text(path, text):
    """Write text to path as UTF-8 with \\n line endings (Python's text mode writes \\r\\n on Windows)."""
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)


def listdir(path):
    """The names in folder path, sorted."""
    return sorted(os.listdir(path))


def walk(path):
    """(folder, file names) for path and every folder under it, folders and names sorted."""
    for root, dirs, names in os.walk(path):
        dirs.sort()
        yield root, sorted(names)


def try_lock(f):
    """Lock the open file f for this process: True, or False when another process holds it. The lock
    goes when f is closed or the process ends."""
    if sys.platform == 'win32':
        import msvcrt
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def lock(f):
    """Lock the open file f for this process, waiting while another process holds it."""
    if sys.platform != 'win32':
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX)
        return
    while not try_lock(f):
        time.sleep(0.5)
