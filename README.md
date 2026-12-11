# Defuddle — Claude Code Skill

A token-saving replacement for Claude Code's `WebFetch`. Paste a link and [Defuddle](https://github.com/kepano/defuddle) plus a small Python script turn it into a clean Markdown note **outside** Claude's context, so Claude only reads the finished result, not the ads, menus and raw HTML. Notes can be saved straight to your [Obsidian](https://obsidian.md) vault (or any folder), with an AI summary, tags and local images.

Works with web pages, YouTube videos, Apple Podcasts, academic papers (DOIs, arXiv, publishers, RFCs), PDFs and books.

![Example](img/example.png)

## Install

**1. Install the tools** (macOS, with [Homebrew](https://brew.sh)):

```bash
brew install defuddle yt-dlp
```

**2. Get the skill:**

```bash
git clone https://github.com/spaceage64/claude-defuddle ~/.claude/skills/defuddle
```

**3. Set where notes are saved:** open `~/.claude/skills/defuddle/defuddle.py` and set `VAULT_PATH` near the top:

```python
VAULT_PATH = '/your/path/to/obsidian/vault'
```

**4. Allow the tools** in `~/.claude/settings.json`:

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

**5. Recommended: add a free Gemini key** for summaries ([get one here](https://aistudio.google.com/apikey)) in `defuddle.py`:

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
- `pipx install marker-pdf` — convert PDFs locally (otherwise the [Datalab](https://datalab.to) API)
- `brew install uv pngquant jpegoptim` — smaller images and PDFs; with uv, pages that refuse plain downloads are fetched again looking exactly like your own browser (Safari, Chrome, Edge, Brave or Firefox, on macOS, Windows or Linux)

All other settings (images, PDFs, paywalls, AI provider) are explained at the top of `defuddle.py`, from basic to advanced.

Made for macOS; Linux may work but is untested.
