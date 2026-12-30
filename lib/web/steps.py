"""The fetch ladder's step names: data only, so any module can import it (no imports here)."""

LIVE_STEPS = ('browser', 'chrome', 'contact', 'google')       # the link itself, fetched in different guises
ARCHIVE_NAMES = ('wayback', 'archive-is', 'arquivo', 'common-crawl')
STEPS = [*LIVE_STEPS, 'cache', *ARCHIVE_NAMES]
METHODS = tuple(STEPS) + ('native', 'native-md', 'native-page')   # --method: a step; native* = browser (older name)
