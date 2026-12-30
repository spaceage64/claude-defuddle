#!/usr/bin/env python3
"""
defuddle: a link (web page, YouTube video, Apple Podcasts episode, paper, PDF, book) or a local
PDF or saved page to a clean Markdown note.

    python3 defuddle.py "<url>" ["<url2>" ...] [--project <project>] [--created YYYY-MM-DD] ...

Settings: settings.py. The code: lib/ (web pages: lib/web/).
"""

import io, sys

if isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout.reconfigure(encoding='utf-8')

from lib.cli import main   # noqa: E402

if __name__ == '__main__':
    main()
