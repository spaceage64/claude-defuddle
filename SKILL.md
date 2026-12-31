---
name: defuddle
description: "Extract clean markdown content from web pages using Defuddle CLI. ALWAYS use this instead of WebFetch when the user provides a URL to read or analyze. TRIGGER when: user provides any URL to a webpage, documentation, article, blog post, PDF link, DOI, arXiv, SSRN, Academia.edu page, publisher article page (ScienceDirect, Wiley, Springer, etc.), PubMed/NBER/bioRxiv page, university repository page, or local PDF file path. DO NOT use WebFetch for these — use defuddle."
---

# Defuddle

Use Defuddle CLI to extract clean readable content from any web page — including YouTube videos (transcript + chapters), Apple Podcasts episodes (transcript + chapters), Spotify episodes (transcript + chapters, once the user opens its Transcript tab), academic papers and books (PDF → markdown via DOI, arXiv, SSRN, Academia.edu, publisher article links like ScienceDirect, Wiley and Springer, paper indexes like PubMed and NBER, or university repository pages), plain PDF URLs, and local PDF file paths.

## Fetch and present

Run `defuddle.py` from this skill's folder (the folder that holds this SKILL.md):

```bash
python3 <skill folder>/defuddle.py "<url>" ["<url2>" ...]
```

> [!important] Several links → one command
> Pass all links — and local PDF paths — to **one** `defuddle.py` call. The script runs them in parallel (`PARALLEL_JOBS` at a time, default 4, shared by all defuddle runs, and only while enough memory is free) and prints each link's output under `=== [n] url ===`. Never loop over links in the shell or start them one after another, not even to give each its own name or DOI: `--filename`, `--doi`, `--as`, `--pages`, `--method` and `--source` can be given once per link (see below). Run that one command in the background (any link may end up waiting for the user in their browser, see below) and read its output when it is done; if it hasn't finished after about a minute, read the output so far.
> Never filter its output (`| grep saved`, `| tail -2`): the `WARNING:` lines (incomplete conversion, missing pages, skipped PDFs) only reach the user through you. Read the full output, or save it to a log and check that for `WARNING` too.

Use the output to answer the user's question or complete the task. The script automatically detects the source type (article, YouTube, podcast, paper) and handles fetching accordingly. Every link — page or PDF — is fetched by the same ladder, each step tried when the one before is refused (an HTTP error, a browser check such as Cloudflare's, a block page) or gives no usable text (JS-rendered, paywalled, an error page like "Page Not Found"): `browser` (looks exactly like the user's own browser, default browser and version; with the site's paywall rules when `BPC_SOURCE_URL` is set; needs uv), `chrome` (looks like Chrome), `contact` (Chrome with the user's `CONTACT_NAME` and `CONTACT_EMAIL` as the user agent, for sites like the SEC that want scripts to say who they are), `google` (Google's crawler), `cache` (macOS: the copy in Safari's cache of a page or image the user opened there — usually they just did, before handing you the link), then archived copies (`wayback`, `archive-is`, `arquivo`, `common-crawl`). What comes back decides the rest: a PDF becomes a PDF note, whatever the link looks like. With `SAFARI_LOAD` on (macOS), a link that every step refuses is first loaded by defuddle itself in a hidden Safari window (stderr: `Loading it in a hidden Safari window...`), scrolled through so its images load, and read as Safari shows it (also pages built by JavaScript) or from Safari's cache (a PDF); the user can keep working meanwhile. Only when Safari meets a human check (Cloudflare's, a captcha) does the link open for the user: stderr `Safari shows a human check…`. Tell them in one line to pass it (or close the tab to skip it); defuddle notices the pass (`Passed: reading it...`), reads the page itself and closes their tab. When Safari gets nothing usable either (`Safari couldn't load it either ("403 Forbidden")…`), nothing opens: report the link as not read, with that reason.

> [!warning] Every step refused — defuddle waits for the user's browser
> Without `SAFARI_LOAD` (or when Safari couldn't be used): if stderr contains "Opened in your browser", every step was refused (the "Refused:" line says why, per step), defuddle opened the link in the user's browser and is now **waiting** for it (up to `BROWSER_WAIT`; 0 = no limit), while the rest of a batch goes on. **Don't try other workarounds and don't rerun anything.** Tell the user in one line which steps were refused and why, and that they can:
> - let it load there (Safari; scrolling through it loads its images too);
> - save it: with the defuddle browser extension, or the page (⌘S) or the PDF to their Downloads folder (a `.webarchive` or Chrome's “Webpage, Complete” also brings its images);
> - or close its tab when it doesn't load for them either.
>
> defuddle notices each by itself: `Safari has it now: reading it again...` or `Saved: <file>: reading it again...` (it carries on with that, the link as the note's source), or `Its tab was closed: going on without it.` (report the link as not read, unless the user saved it with the extension: that note is already in the vault).

> [!warning] User Action Required — STOP
> If stderr contains "captcha" or "archive it" (from `--method archive-is` or `--method wayback`), **STOP immediately. Do not try other URLs or workarounds.** Show the user the URL printed in the message and ask them to visit it and let you know when done — then retry with the same command. Alternatively, ask the user if WebFetch should be used instead.

> [!warning] Paywall preview
> If stderr contains "only a preview of this paywalled article", the note holds only the start of the article (every method was tried). Tell the user, show the archive.is URL from the message and offer to save the full text once they have solved the captcha there — then retry with `--method archive-is`.

> [!warning] Apple Podcasts — Transcript Not Cached
> If stderr contains "Podcast transcript not found locally", **STOP immediately.** Show the user the `podcasts://` deep link printed in the message and ask them to open it, view the transcript in the Podcasts app, then let you know when done. Once confirmed, retry with the exact same command — the transcript will now be cached locally.

> [!note] Spotify — The User Opens the Transcript Tab
> Spotify fetches an episode's transcript only when its **Transcript** tab is opened (in the Spotify app or the logged-in web player). On macOS defuddle reads it, with times, from the Spotify app's or Safari's cache: an episode whose transcript the user opened already is read at once. Otherwise the link opens in the Spotify app (macOS, when installed; stderr `Opened in the Spotify app: …`) or the user's browser (`Opened in your browser: …`), and defuddle waits: tell them in one line to open the episode's Transcript tab (no scrolling needed). In Safari or the app that is enough (`The transcript has loaded: reading it...`); in another browser, or outside macOS, they save the page to Downloads too and defuddle goes on with that file (no times). A page saved without the transcript says so (`doesn't hold the episode's transcript`). A saved Spotify page given as a file path works the same way.

## Save to Vault

1. Ask: "Want to save this to the vault?"
2. If yes: determine the folder to save in from context — a project, and optionally the category (parent folder) it lives in — or ask if unclear. An existing project folder (`{vault}/{Category}/{project}/`) is saved under its category automatically, so `--project` alone is enough; `--category` is only needed for a new folder. Either `--project` or `--category` is enough to save.
3. Run the script — it writes the file and prints the saved path:

```bash
python3 <skill folder>/defuddle.py \
  "<url>" ["<url2>" ...] [--project "{project}"] [--category "{Category}"] --created "{YYYY-MM-DD}" \
  [--filename "kebab-case-name"] [--method browser|chrome|contact|google|cache|wayback|archive-is|arquivo|common-crawl] \
  [--source "<url>"] [--download] [--video-quality 720p] [--audio-quality 64k] [--keep-pdf | --no-keep-pdf] [--doi "<doi>"]
```

- `--project` / `--category`: the folder inside the vault, and an optional parent folder above it (e.g. `--category Research --project llms` → `{vault}/Research/llms/`); with only one of them the note goes directly under that folder
- `--filename`: optional override; script auto-generates from the title via AI if omitted; with several links, give one `--filename` per link in the same order (see “Several links” below)
- `--method`: use only this step of the ladder (the steps are described above)
- `--source` (a local `.html`/`.webarchive` page or PDF the user saved): the link it was saved from, used as the note's source; give it once per file in a batch. A saved page without it uses the address the file names (Chrome's “saved from” comment, a webarchive's URL, the canonical link), if any.
- `--keep-pdf` / `--no-keep-pdf` (papers and PDFs): save the original PDF next to the note, with the same name (`{filename}.pdf`), compressed when `ENABLE_PDF_COMPRESSION` is on. The default comes from `KEEP_PDF` in `settings.py`; pass `--keep-pdf` or `--no-keep-pdf` when the user asks otherwise.
- `--download` (YouTube only): also save the video to `vid/{filename}-001.mp4` next to the note (subtitles, chapters, metadata, thumbnail embedded) and embed the local file instead of YouTube. Use only when the user asks to download/keep a local copy. Takes several minutes for long videos — run it in the background.
- `--video-quality` / `--audio-quality`: optional caps (max height e.g. `720p`; max audio kbps e.g. `64k` — ~48–64k is plenty for speech). `0` skips that track: `--video-quality 0` saves audio only to `aud/{filename}-001.m4a`; `--audio-quality 0` saves video without sound. Either option implies `--download`. Omitted → highest quality.
- Several links: one command with all of them (see “Several links → one command” above). Progress lines are prefixed with the link's number. `--filename`, `--doi`, `--as`, `--pages`, `--method` and `--source` are given either **once** (applies to every link; not `--filename`) or **once per link, in the same order as the links**; `''` means none for that link (e.g. `--doi '' --doi 10.1/x`). Every other option applies to the whole batch. Example: `defuddle.py a.pdf "b c.pdf" --project kurisu --as doc --filename iso-a --filename iso-b`.
- `--doi` (local PDFs and PDF links): when you know the paper's DOI — e.g. the user already saved the PDF for a DOI you gave them, or named the paper — pass it, and the PDF is saved as a paper with full metadata without any search.
- `--as doc|paper|book` (PDFs): save the PDF as that type instead of letting defuddle decide; only when the user asks or the detection gets it wrong. It applies to every link in the command: with several links, each is detected on its own, so a mix of docs, papers and books needs no `--as`; to override some of them, put those in a separate command with their `--as`. Without it: a PDF with a DOI (printed on its first pages, or found in Crossref) is a **paper**; a PDF with an ISBN and 50+ pages, or 100+ pages with chapters, is a **book**; anything else is a **doc**. `doc` skips the DOI/Crossref lookup and book detection; `paper` saves to papers/ even without a DOI; `book` gives the book treatment: structure from the PDF's bookmarks and printed table of contents (Part / chapter / section headings, lost section headings put back), a linked Contents table with page numbers, the back-of-book index rebuilt as a nested list, code listings repaired from the PDF, exercises as text, blank pages left out, and author, publisher, year and ISBN-13 from the printed ISBN (Open Library, Library of Congress, Google Books) or, failing that, read from the title and copyright pages by the AI model; the note is named `{author}-{a few words}` like a paper.
- `--pages FIRST-LAST` (PDFs): convert only those pages (1-based, as in a PDF viewer), e.g. to fill in pages a conversion lost or to test a few pages of a long book before converting all of it. Book mode still reads the structure from the whole PDF.
- PDFs without a printed DOI are looked up in Crossref (file name IDs, Elsevier PIIs, then title; for scans without a text layer, again with the converted text) and saved as papers when the found title appears on the PDF's first pages; a local PDF is reused, not downloaded again. Content `WARNING:` lines are handled by the next bullet.
- **Content warnings: check and fix them yourself, without asking first.** When the run ends, go through every `WARNING:` about the note's content, compare the note with the PDF (saved next to the note, or the source), fix what is really wrong, and leave what turns out to be right. Then report in a few lines what you checked, what you fixed and what you left. Ask the user only when the PDF doesn't settle it, or when a fix would be large (re-converting more than a few pages).
  - *Equations with unbalanced brackets, closed brackets, or equations that won't render*: find each one in the PDF, correct the LaTeX in the note (closed brackets may be in the wrong place, or the bracket may have been lost elsewhere), and check it renders.
  - *Missing equations (by number), missing appendices or sections*: look them up in the PDF; if the note really lacks them, convert those pages with `--pages X-Y` (another `--filename`, in a test folder) and merge the result into the note at the right place, or copy a single equation by hand.
  - *`PDF pages X–Y seem to be missing`*: the conversion stopped or skipped that stretch; convert just those pages the same way and merge them in.
  - *`conversion looks incomplete`* (under 70% of the PDF's words): find which part is missing by comparing headings and page text, then convert and merge those pages as above.
  - *Structure clean-up would drop words, figure labels not typeset, EPS/image not converted*: check the spot in the note; fix it when you can, otherwise tell the user what is needed (e.g. Ghostscript).
- Before running defuddle on a paper (DOI, publisher, index or repository link, or a PDF without a known DOI), tell the user first, in one line: *"If a browser tab opens, save the PDF to your Downloads folder — I'll continue automatically."* defuddle may open a page (e.g. a free version) that the user has to save the PDF from, and the tab should never come as a surprise. Skip this for arXiv links and local PDFs given with `--doi`.
- Papers that the user has to download: the script opens the page (e.g., for a site that blocks scripts) in the user's browser and waits (up to `SHADOW_WAIT`; 0 = until the PDF appears) for a new PDF in their downloads folder, then continues. In a batch every link fetches its paper first, so all pages open at the start. Run paper commands in the background and check their output after about 30 seconds: each opened page shows as `Browser opened for DOI …`, and a batch sums them up in one line, `Browser: N pages opened, for DOIs …`. Tell the user how many pages opened and for which DOIs, in one line. As soon as a matching PDF appears it is renamed to its DOI (`10.1080_14697688.2014.917806.pdf`) and stripped of its download attributes (where from, quarantine), and the run prints `PDF for DOI … ready: <path>`: read that file if you need the paper before the note is done. Once the note is saved, use the note and its PDF copy in the vault; the file in Downloads is no longer needed.
- **Images that couldn't be got** (`WARNING: N of M images could not be got (…)`): images are fetched like pages (a saved page's own copies, then curl, then the same ladder: browser, Chrome, contact, Google, Safari's cache, archived copies of the image); the ones still missing stay as links to the website. They weren't in Safari's cache either — usually because Safari loads images only as they come into view. With `SAFARI_LOAD` on, defuddle has already loaded the page in a hidden Safari window for them (`From Safari's cache: N of M images`) and the warning says so: just report the missing count. Otherwise offer, in one line: the user opens the page in Safari and scrolls through all of it, then you run the `--retry-images` command the warning prints (`defuddle.py --retry-images "<note.md>"`). It gets the images again (now from Safari's cache), processes them like any other image (type, compression, dark-mode `#invert`), numbers them after the note's existing images and rewrites their links; report how many it saved and whether any are still missing.
- Relay any other `WARNING:` lines to the user: a failed download (note keeps the YouTube embed), or a non-H.264 video — the warning includes a ready-made ffmpeg command converting to H.264 (<1080p) or H.265 (1080p+); offer to run it.

Notes are saved by source type (category and project each optional):
- Articles and PDFs → `{vault}/[{Category}/][{project}/]docs/`
- YouTube, Apple Podcasts & Spotify → `{vault}/[{Category}/][{project}/]transcripts/`
- Papers → `{vault}/[{Category}/][{project}/]papers/`
- RFCs (DOI `10.17487/RFC…`, also IETF draft links that became an RFC) → `{vault}/[{Category}/][{project}/]rfcs/`, named `{number, 5 digits}-{first author}-{a few words}` (e.g. `08633-reilly-ntp-best-practices`)
- Books → `{vault}/[{Category}/][{project}/]books/`

The vault path comes from `VAULT_PATH` in `settings.py` (see README).

4. Confirm the path printed by the script: "Saved to `{path}`"
