"""Other programs: run one and read what it prints."""

import os, subprocess
from lib.config import HELPERS


def run(*cmd, timeout=10):
    """What cmd prints (stdout, as text), or '' when it can't be run, fails to start or takes longer
    than timeout seconds."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ''


def helper(name):
    """The path of one of defuddle's helper scripts (helpers/): small programs in another language
    (Python with its own packages through uv, JavaScript, AppleScript) that defuddle runs."""
    return os.path.join(HELPERS, name)
