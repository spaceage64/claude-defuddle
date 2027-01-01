"""defuddle's settings. defuddle.py reads them from here (lib/config.py)."""

# ══════════════════════════════════════════════════════════════════════════════
#  SETTINGS
#  Change the values after the = sign. Text goes between quotes: 'like this'.
#  True / False switch a feature on or off.
# ══════════════════════════════════════════════════════════════════════════════

# ── 1. BASICS: most people only need these two ────────────────────────────────

# Where notes are saved: the folder of your Obsidian vault, or any other folder.
# Example: '/Users/you/Documents/Obsidian'. Leave '' for ~/Documents/Obsidian.
VAULT_PATH = ''

# Gemini key, for the summary, tags and file name of each note. It's free:
# get one at https://aistudio.google.com/apikey and paste it between the quotes.
# Without a key, Claude writes them instead (this uses your Claude usage).
GEMINI_API_KEY = ''

# ── 2. OPTIONAL FEATURES ──────────────────────────────────────────────────────

# Images: save the images of a page next to the note (in an img/ folder).
# False leaves them as links to the website.
ENABLE_IMAGES = True
# Make saved images smaller. Needs: brew install pngquant jpegoptim
ENABLE_IMAGE_COMPRESSION = True
# Shrink figures further (needs: brew install uv). Grey figures (scans, line
# art) and charts or diagrams in colour become PNGs with only a few colours.
# Photos are left alone.
GRAYSCALE_FIGURES = False
COLOR_FIGURES     = False
# Dark mode: add #invert to the embeds of black-ink figures (line art, plots, diagrams on white or
# transparent), and of flat-colour charts from PDFs, so Obsidian 1.16+ shows them light on dark
# (needs uv). Photos, screenshots and colour images from web pages are left alone.
INVERT_FIGURES = False

# PDFs (papers, books, PDF links)
KEEP_PDF = False                 # also save the original PDF next to the note
ENABLE_PDF_COMPRESSION = True    # make that saved PDF smaller (needs uv)
OCR_PDF = False                  # make scanned PDFs searchable (needs: brew install tesseract uv)
# How PDFs are turned into text:
#   'local_first'   — on your computer with marker (through uv, or pipx install marker-pdf),
#                     or Datalab when marker isn't installed; when marker fails
#                     or loses part of the PDF, defuddle stops and says so
#                     instead of paying for Datalab
#   'datalab_first' — Datalab first, marker when Datalab fails
#   'local'         — marker only
#   'datalab'       — Datalab only
PDF_PROCESSOR = 'local_first'
# Datalab is an online PDF converter: about 10–15 cents per paper, and new
# accounts get $10 free. Key from https://datalab.to
DATALAB_API_KEY = ''

# Paywalled papers: the web address of a shadow library, e.g.
# 'https://science-library-example.box'. A paper that isn't free is opened there in
# your browser; save the PDF to your Downloads folder and defuddle continues.
# Leave '' to switch this off.
SHADOW_BASE_URL = ''
SHADOW_WAIT   = 600   # seconds to wait for that PDF (0 = keep waiting)
DOWNLOADS_DIR = ''    # your Downloads folder; '' finds it by itself

# Paywalled articles: the download link of the BPC Chrome master zip file, e.g.
# 'https://gitexample.ru/project/dev1234/bpc_uploads/blob/raw?file=bypass-chrome-clean-master.zip'.
# Its per-site rules (which browser name and referrer a site lets in) are tried
# before archives. The rules are downloaded again every BPC_UPDATE_DAYS days.
# '' switches it off.
BPC_SOURCE_URL  = ''
BPC_UPDATE_DAYS = 7

# Archives: copies of pages that can't be read directly (Wayback Machine,
# archive.is, Arquivo.pt, Common Crawl). With an Internet Archive key,
# defuddle can also make a new Wayback copy: 'access:secret' from
# https://archive.org/account/s3.php
INTERNET_ARCHIVE_API_KEY = ''

# Link types: False treats that kind of link as an ordinary web page.
ENABLE_YOUTUBE = True
ENABLE_PODCAST = True
ENABLE_PAPER   = True
ENABLE_PDF     = True   # links that point straight to a PDF

# ── 3. ADVANCED ───────────────────────────────────────────────────────────────

# AI provider for summaries, tags, chapters and file names:
#   'gemini' — Google Gemini (GEMINI_API_KEY above). '-latest' names always
#              use Google's newest model: gemini-flash-lite-latest,
#              gemini-flash-latest, gemini-pro-latest
#   'openai' — OpenAI, or any service that works like it: set AI_BASE_URL,
#              e.g. https://api.groq.com/openai/v1 ('' = OpenAI itself)
#   'ollama' — a local Ollama model (https://ollama.com), no key needed;
#              set AI_MODEL to a model you pulled, e.g. 'llama3.2'
# AI_MODEL can also be a list: the next one is tried when a model is busy or
# gone. AI_OLDER_MODELS: for a '-latest' name, also try this many older
# versions (they are often less busy).
AI_LLM          = 'gemini'
AI_MODEL        = 'gemini-flash-lite-latest'
AI_OLDER_MODELS = 2
AI_BASE_URL     = ''
OPENAI_API_KEY  = ''
# When the provider fails or has no key, Claude takes over with this model:
# 'haiku' (fast, cheap), 'sonnet' (better, slower), or '' for Claude's default.
AI_FALLBACK_MODEL = 'haiku'
# Most words the AI uses for a file name (papers add the author in front).
FILENAME_WORDS = 3

# Links are fetched looking exactly like your browser (needs uv), then like
# Chrome when a site refuses that. 'auto' = your default browser and its
# version; or one of 'safari', 'chrome', 'edge', 'brave', 'firefox'.
BROWSER = 'auto'

# macOS: when every step is refused, load the link in a hidden Safari window
# (scrolled through, so its images load too) and read it from Safari's cache,
# while you keep working; also for a page's images that can't be got. Needs
# Safari's Develop menu > Allow JavaScript from Apple Events. Off: the link
# opens in your browser, for you to load or save it.
SAFARI_LOAD = False

# A link that opens in your browser for you: seconds defuddle waits (0 = no
# limit) until you let it load there (Safari: read from its cache) or save it
# to your downloads folder, then it goes on by itself. Closing the tab (Safari,
# Chrome, Edge, Brave) tells it the page didn't load for you either: it stops
# waiting and goes on without it.
BROWSER_WAIT = 600

# Your name and email address, for sites that ask scripts to say who they are
# (the SEC only answers a user agent like 'Your Name you@example.com'); Crossref
# and OpenAlex answer faster with the email. Leave '' to keep them in KEYS_FILE
# (CONTACT_NAME=…, CONTACT_EMAIL=…) or the environment. Without an email that
# step is skipped.
CONTACT_NAME  = ''
CONTACT_EMAIL = ''

# Keeping keys out of this file: leave a key (or CONTACT_NAME, CONTACT_EMAIL)
# '' above and put it in a text file instead, one per line, like
# GEMINI_API_KEY=your-key. Set KEYS_FILE to that file. An environment variable
# with the same name also works.
KEYS_FILE = ''   # e.g. '~/.config/claude/keys.env'

# Speed and memory. PARALLEL_JOBS: links converted at the same time (shared by
# every defuddle run on this computer). FETCH_JOBS: links that start fetching
# at once, so every browser tab for a PDF opens at the start of a batch.
# IMAGE_JOBS: images downloaded at the same time. MIN_FREE_MEMORY: % of memory
# that must be free before a conversion starts (0 = don't check).
PARALLEL_JOBS   = 4
FETCH_JOBS      = 16
IMAGE_JOBS      = 6
MIN_FREE_MEMORY = 25

# marker (local PDF conversion). MARKER_PRECISE: False = quick (inline math can
# break); True = precise (slower; reads every page again and fixes the math);
# 'auto' = precise, except for PDFs that clearly contain no math.
# MARKER_NICE: CPU priority, 0 (normal) to 19 (lowest, other work goes first).
# MARKER_THREADS: CPU threads per run (0 = all performance cores).
# MARKER_TIMEOUT: hours before a run is stopped (0 = never: a long book at low
# priority can take more than 4 hours, and stopping it loses all of that work).
MARKER_PRECISE = False
MARKER_NICE    = 19
MARKER_THREADS = 4
MARKER_TIMEOUT = 4

# Archives: seconds to wait for a new Wayback copy, and how many of Common
# Crawl's newest monthly crawls to search (about 5 s each; 0 = off).
WAYBACK_SAVE_WAIT    = 120
COMMON_CRAWL_INDEXES = 2

# A fetch with fewer words than this counts as failed, and the next method is tried.
MIN_WORDS = 25
# PDF images that differ less than this (mean pixel difference, 0–255) from the
# one next to them count as the same image.
DUPLICATE_IMAGE_DIFF = 9
# ══════════════════════════════════════════════════════════════════════════════

SAVE_SUBFOLDER = 'defuddle'   # subfolder that notes are saved in
