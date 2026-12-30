"""Where notes go: the vault, project folders and file names."""

import os, re, shutil, subprocess, sys, unicodedata
from lib.config import (
    AI_API_KEY, AI_FALLBACK_MODEL, AI_LLM, DOWNLOADS_DIR, FILENAME_WORDS, SAVE_SUBFOLDER,
    VAULT_PATH)
from lib import files, llm


def downloads_dir():
    """The folder the browser saves to: DOWNLOADS_DIR, else the system default."""
    if DOWNLOADS_DIR:
        return os.path.expanduser(DOWNLOADS_DIR)
    if sys.platform == 'win32':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r'Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders') as key:
                return winreg.QueryValueEx(key, '{374DE290-123F-4565-9164-39C4925E467B}')[0]
        except OSError:
            pass
    elif sys.platform.startswith('linux'):
        try:
            # Prints $HOME when no download dir is configured
            path = subprocess.run(['xdg-user-dir', 'DOWNLOAD'], capture_output=True,
                                  text=True, timeout=5).stdout.strip()
            if path and os.path.normpath(path) != os.path.expanduser('~'):
                return path
        except (OSError, subprocess.SubprocessError):
            pass
    return os.path.join(os.path.expanduser('~'), 'Downloads')


def get_vault_path():
    """Return vault path: VAULT_PATH setting, else ~/Documents/Obsidian."""
    return os.path.expanduser(VAULT_PATH or '~/Documents/Obsidian')


def project_category(project):
    """The category of an existing project folder: the one top-level vault folder that has a folder
    named project in it, or '' (none, or more than one)."""
    vault = get_vault_path()
    try:
        found = [c for c in files.listdir(vault)
                 if not c.startswith('.') and os.path.isdir(os.path.join(vault, c, project))]
    except OSError:
        return ''
    return found[0] if len(found) == 1 else ''


def get_save_dir(vault, category, project, subdir):
    """Build save directory path. category and project are optional; SAVE_SUBFOLDER, when set,
    replaces the per-type subdir (docs, papers, transcripts)."""
    parts = [vault] + ([category] if category else []) + ([project] if project else []) + [SAVE_SUBFOLDER or subdir]
    return os.path.join(*parts)


def format_saved_path(category, project, subdir, filename):
    """Format the 'Saved to ...' confirmation string."""
    parts = ([category] if category else []) + ([project] if project else []) + [SAVE_SUBFOLDER or subdir, filename]
    return '/'.join(parts)


_TRANSLIT = str.maketrans({'ß': 'ss', 'æ': 'ae', 'œ': 'oe', 'ø': 'o', 'ł': 'l', 'đ': 'd',
                            'ð': 'd', 'þ': 'th', 'ı': 'i'})
_APOSTROPHES = re.compile("['\u2018\u2019\u02bc\u0060\u00b4]")


_ABBREVIATION = re.compile(r'(?<![\w.])(?:[^\W\d_]{1,2}\.){2,}')   # U.S., Ph.D., e.g.


_GREEK = '\u0370-\u03ff\u1f00-\u1fff\u00b5'
_LONE_GREEK = re.compile(f'(?<![{_GREEK}])[{_GREEK}](?![{_GREEK}])')


def _greek_name(c):
    """The name of a Greek letter: φ, ϕ -> phi, Δ -> delta, ς -> sigma, µ -> mu ('' if not a letter)."""
    words = re.sub(r' WITH .*', '', unicodedata.name(unicodedata.normalize('NFKC', c), '')).split()
    words = [w for w in words if w not in ('GREEK', 'SMALL', 'CAPITAL', 'LETTER', 'SYMBOL', 'FINAL')]
    return words[0].lower() if unicodedata.category(c).startswith('L') and words else ''


def _slug(text):
    """Kebab-case slug. Latin letters become plain ASCII (Guéant -> gueant, ß -> ss); other scripts
    (Greek, Cyrillic, kanji…) are kept as they are, but lone Greek letters in a text without Greek
    words are written out (the φ accrual -> the-phi-accrual). Apostrophes and abbreviation dots join words instead of
    splitting them (O'Hara -> ohara, U.S. -> us); & becomes 'and'."""
    text = _APOSTROPHES.sub('', text)
    text = _ABBREVIATION.sub(lambda m: m.group(0).replace('.', ''), text)
    text = unicodedata.normalize('NFC', text.replace('&', ' and ').lower().translate(_TRANSLIT))
    if not re.search(f'[{_GREEK}]{{2}}', text):           # no Greek words: lone letters are symbols
        text = _LONE_GREEK.sub(lambda m: f' {_greek_name(m.group(0)) or m.group(0)} ', text)
    out = []
    for c in text:
        if c.isascii():
            out.append(c if c.isalnum() else '-')
        elif unicodedata.category(c)[0] == 'M':          # mark left over after NFC
            out.append(c if out and not out[-1].isascii() else '')
        else:
            base = ''.join(b for b in unicodedata.normalize('NFKD', c) if not unicodedata.combining(b))
            if base and base.isascii():                  # é -> e, ﬁ -> fi, ² -> 2, full-width letters
                out.append(''.join(b if b.isalnum() else '-' for b in base.lower()))
            elif unicodedata.category(c)[0] == 'L' and not unicodedata.name(c, '').startswith('LATIN'):
                out.append(c)                            # other scripts
            else:
                out.append('-')                          # symbols, Latin letters without an ASCII form
    return re.sub(r'-+', '-', ''.join(out)).strip('-')


def generate_filename(title, max_words=None):
    """Generate a kebab-case filename from a title using the configured AI provider.
    Falls back to filtering title words by length if the AI call fails."""
    n = max_words or FILENAME_WORDS
    ai_prompt = f'Give me a 1 to {n} word kebab-case filename (no extension) for an article titled "{title}". Drop apostrophes instead of hyphenating them (O\'Hara -> ohara). Return ONLY the filename, nothing else.'

    def _clean(raw):
        name = raw.strip().lower().splitlines()[0]
        return _slug(name)

    if title and (AI_API_KEY or AI_LLM == 'ollama'):
        try:
            name = _clean(llm.ai_request(ai_prompt, timeout=30))
            if name:
                return name
        except Exception:
            pass

    # Fallback: try Claude CLI
    if title and shutil.which('claude'):
        try:
            result = subprocess.run(
                ['claude', '-p', ai_prompt, '--output-format', 'text']
                + (['--model', AI_FALLBACK_MODEL] if AI_FALLBACK_MODEL else []),
                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30
            )
            name = _clean(result.stdout)
            if name:
                return name
        except Exception:
            pass

    # Fallback: filter words by decreasing minimum length until we get 3.
    # Transliterate accents first (e.g. "Rosé" -> "Rose") — plain
    # [a-zA-Z0-9] matching would otherwise silently truncate a word at its
    # first accented character.
    words = [w for w in _slug(title or '').split('-') if w]
    for min_len in (4, 3, 2, 0):
        filtered = [w.lower() for w in words if len(w) > min_len]
        if len(filtered) >= 3:
            return '-'.join(filtered[:3])

    return '-'.join(w.lower() for w in words[:3]) if words else 'untitled'
