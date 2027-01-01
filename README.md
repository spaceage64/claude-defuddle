# Defuddle — Claude Code Skill

A token-saving replacement for Claude Code's `WebFetch`. Paste a link and [Defuddle](https://github.com/kepano/defuddle) plus a small Python script turn it into a clean Markdown note **outside** Claude's context, so Claude only reads the finished result, not the ads, menus and raw HTML. Notes can be saved straight to your [Obsidian](https://obsidian.md) vault (or any folder), with an AI summary, tags and local images.

Works with web pages, YouTube videos, Apple Podcasts and Spotify episodes, academic papers (DOIs, arXiv, publishers, RFCs), PDFs and books.

![Example](img/example.png)

## Install

**1. Install the tools** (macOS, with [Homebrew](https://brew.sh)):

```bash
brew install defuddle yt-dlp
```

**2. Get the skill:** clone it into your agent's skills folder: `~/.claude/skills` for Claude Code, `~/.agents/skills` for agents that read the shared Agent Skills folder (Codex, Grok, Antigravity and others).

```bash
git clone https://github.com/spaceage64/claude-defuddle <skills folder>/defuddle
```

**3. Set where notes are saved:** open `settings.py` in the skill's folder and set `VAULT_PATH` near the top:

```python
VAULT_PATH = '/your/path/to/obsidian/vault'
```

**4. Allow the tools** in your agent's permission settings, for example in Claude Code's `~/.claude/settings.json`:

```json
{
  "permissions": {
    "allow": [
      "Bash(defuddle **)",
      "Bash(yt-dlp *)",
      "Bash(python3 ~/.claude/**)"
    ]
  }
}
```

**5. Recommended: add a free Gemini key** for summaries ([get one here](https://aistudio.google.com/apikey)) in `settings.py`:

```python
GEMINI_API_KEY = 'YOUR_KEY'
```

Without a key, summaries use Claude Haiku (your Claude usage).

## Usage

Just paste a link into Claude Code:

> "Can you read this? https://example.com/some-article"

Claude reads the clean version and asks whether to save it. Tell it a folder name and the note lands in `{vault}/{folder}/defuddle/`.

## Optional

- `brew install ffmpeg` — save YouTube videos locally
- `brew install uv` — converts PDFs locally with marker, set up by uv on any Python 3.10 or newer the first time (about 2 GB; without uv, `pipx install marker-pdf` or the [Datalab](https://datalab.to) API)
- `brew install uv pngquant jpegoptim` — smaller images and PDFs
- `brew install uv` — mimics your browser (and Chrome) to load pages
- `CONTACT_NAME` and `CONTACT_EMAIL` in `settings.py` (or your keys file) — for sites that only answer scripts that say who they are, like the SEC; Crossref and OpenAlex also answer faster with an email
- `SAFARI_LOAD = True` in `settings.py` (macOS) — a link that every fetch refuses is loaded in a hidden Safari window (scrolled, read as shown or from Safari's cache) while you keep working; only a human check (a captcha) opens in a tab for you to pass, and defuddle goes on by itself. Turn on Safari > Develop > Allow JavaScript from Apple Events
- `BROWSER_WAIT` — without that, a refused link opens in your browser and defuddle waits until you let it load or save it to your downloads folder (closing the tab skips it)

All other settings (images, PDFs, paywalls, AI provider) are explained in `settings.py`, from basic to advanced.

The code: `defuddle.py` starts it, `lib/` does the work (web pages in `lib/web/`).

Made for macOS; Linux may work but is untested.
