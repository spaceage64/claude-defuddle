"""Other programs: run one and read what it prints."""

import subprocess


def run(*cmd, timeout=10):
    """What cmd prints (stdout, as text), or '' when it can't be run, fails to start or takes longer
    than timeout seconds."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ''
