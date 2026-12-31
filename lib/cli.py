"""The command line: options and the route each link takes."""

import argparse, os, re, sys
from datetime import datetime
from lib.config import ENABLE_PAPER, ENABLE_PODCAST, ENABLE_YOUTUBE, KEEP_PDF
from lib import jobs, paper_meta, paper_note, pdf_note, podcast, spotify, state, vault, yt
from lib.web import archives, article, checks, ladder, links, page_images, saved, steps


def parse_args(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument('url_pos',    nargs='*', default=[], metavar='URL')
    parser.add_argument('--url',      default=None)
    parser.add_argument('--project',  default=None)
    parser.add_argument('--category', default=None, help=argparse.SUPPRESS)   # optional parent folder above --project
    parser.add_argument('--created',  default=None)
    # --filename, --method, --doi, --pages and --as: once = for every link, or once per link in the
    # same order ('' = none for that link); see PER_LINK
    parser.add_argument('--filename', action='append', default=None, help='name of the note (without .md)')
    parser.add_argument('--method',   action='append', default=None,
                        help='articles: one of ' + ', '.join(steps.METHODS))
    _num = lambda unit: (lambda s: int(re.sub(rf'(?i){unit}$', '', s.strip())))
    parser.add_argument('--download', action='store_true',
                        help='YouTube: also save the video to vid/ and embed the local file')
    parser.add_argument('--video-quality', type=_num('p'), default=None, metavar='HEIGHT',
                        help='max video height, e.g. 720 or 720p; 0 = audio only, saved to aud/ '
                             '(implies --download; default: highest)')
    parser.add_argument('--audio-quality', type=_num('k'), default=None, metavar='KBPS',
                        help='max audio bitrate in kbps, e.g. 64 or 64k; 0 = video without sound '
                             '(implies --download; default: highest)')
    parser.add_argument('--doi', action='append', default=None,
                        help='PDFs: the paper\'s DOI when it is known (e.g. a PDF saved from a shadow); '
                             'saves it as a paper without searching')
    parser.add_argument('--pages', action='append', default=None, metavar='FIRST-LAST',
                        help='PDFs: convert only these pages, e.g. 305-393 (1-based, as in a PDF viewer); '
                             'for debugging or filling in part of a book')
    parser.add_argument('--as', dest='as_type', action='append', default=None, metavar='{doc,paper,book}',
                        help='PDFs: save as this type instead of detecting it: doc (docs/, no DOI or book '
                             'detection), paper (papers/, also without a DOI) or book (books/, book structure)')
    parser.add_argument('--source', action='append', default=None, metavar='URL',
                        help='saved pages and PDFs: the link the file was saved from, for the note '
                             '(saved pages: else the address the file names, if any)')
    parser.add_argument('--retry-images', action='store_true',
                        help='the links are saved notes: get the images they still link to on the web again '
                             '(open the page in Safari first, so they come from its cache)')
    parser.add_argument('--keep-pdf', action=argparse.BooleanOptionalAction, default=None,
                        help='papers and PDFs: also save the original PDF next to the note, with the same name '
                             '(default: KEEP_PDF)')
    args = parser.parse_args(argv)
    args.urls = [paper_note.doi_link(u) for u in ([args.url] if args.url else []) + args.url_pos]
    if not args.urls:
        parser.error('URL required as first argument or via --url')
    args.per_link = {}
    for opt, dest, allowed in jobs.PER_LINK:
        values = getattr(args, dest) or []
        if len(values) > 1 and len(values) != len(args.urls):
            parser.error(f'give {opt} once (for every link) or once per link in the same order '
                         f'({len(args.urls)} links, {len(values)} values)')
        if allowed and (bad := [v for v in values if v and v not in allowed]):
            parser.error(f'{opt}: {bad[0]!r} is not one of {", ".join(allowed)}')
        if opt == '--filename' and values and len(args.urls) > 1:
            names = [v for v in values if v]
            if len(values) == 1 or len(set(names)) != len(names):
                parser.error('--filename: each link needs its own name')
        args.per_link[opt] = values
        setattr(args, dest, (values[0] or None) if values and len(args.urls) == 1 else None)
    if args.video_quality == args.audio_quality == 0:
        parser.error('--video-quality and --audio-quality cannot both be 0')
    # 0 is a valid value (skip that track), so test for None rather than truthiness
    if args.video_quality is not None or args.audio_quality is not None:
        args.download = True
    args.book = args.as_type == 'book'
    state.as_type = args.as_type
    state.pdf_source = args.source if args.source and len(args.urls) == 1 else None
    if args.pages:
        m = re.fullmatch(r'\s*(\d+)\s*-\s*(\d+)\s*', args.pages)
        if not m or int(m.group(1)) > int(m.group(2)):
            parser.error('--pages needs a range like 305-393')
        state.page_range = f'{m.group(1)}-{m.group(2)}'
    if args.keep_pdf is None:
        args.keep_pdf = KEEP_PDF
    if not args.created:
        args.created = datetime.now().date().isoformat()
    return args


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    args = parse_args(argv)
    if args.retry_images:
        for path in args.urls:
            page_images.retry_images(path)
        return
    if args.project and not args.category:   # an existing project folder saves under its category
        args.category = vault.project_category(args.project)
    if len(args.urls) > 1:
        if os.environ.get('DEFUDDLE_BATCH_CHILD'):   # never a batch inside a batch: that multiplies
            sys.exit(f'Error: a batch link was given {len(args.urls)} links: {" ".join(args.urls)}')
        sys.exit(jobs.run_batch(args.urls, argv, args.per_link))
    raw_url = state.raw_url = args.urls[0]

    _is_special = (
        os.path.isabs(raw_url) or
        (ENABLE_PAPER   and paper_meta.is_paper_url(raw_url)) or
        (ENABLE_PODCAST and podcast.is_apple_podcast(raw_url)) or
        (ENABLE_YOUTUBE and yt.is_youtube(raw_url))
    )
    url = raw_url if _is_special else links.clean_url(raw_url)

    academia_doi = None
    if paper_meta.is_academia_url(url):
        url, academia_doi = paper_note.route_academia(url, args)
        if not url:
            return
    url = paper_note.paper_url(url, raw_url)
    if not url:
        return

    if ENABLE_PAPER and paper_meta.is_paper_url(url):
        return paper_note.save_paper(url, args, academia_doi)   # takes its slot once it has the paper
    jobs._processing_slot()
    if os.path.isabs(url) and url.lower().endswith(saved._SAVED_PAGE):
        return saved.save_saved_page(url, args)
    if os.path.isabs(url) and paper_meta.is_pdf_url(url):
        return pdf_note.save_pdf(url, args)
    if ENABLE_PODCAST and podcast.is_apple_podcast(url):
        return podcast.save_podcast(url, args)
    if ENABLE_PODCAST and spotify.is_spotify_episode(url):
        return spotify.save_spotify(url, args)

    # YouTube: defuddle's page parse plus yt-dlp, no archive cascade. A video without subtitles
    # has only a few words but isn't JS-rendered, and archives don't have its transcript either
    if ENABLE_YOUTUBE and yt.is_youtube(url):
        d, used_method = yt.fetch_youtube(url), 'native-page'
        if not d:
            print('Could not read this video (defuddle and yt-dlp both failed).', file=sys.stderr)
            return
    elif archived := links.archived_link(url):
        d, used_method = archives.fetch_archived(url, *archived)
        if not checks.usable(d):
            print(f'No usable text in this archived copy: {url}', file=sys.stderr)
            return
        return article.save_web(archived[2] or url, args, d, used_method)
    elif args.method:
        d, used_method = ladder.fetch_for_method(url, args.method)
    else:
        d, used_method, target = article.fetch_article(url)
        if target:
            kind = ('DOI ' + target.split('doi.org/', 1)[1] if 'doi.org/' in target else
                    'its PDF' if target in paper_meta._PDF_URLS else None)
            print(f'Scholarly page detected — using {kind}...' if kind else f'Page redirects to {target} — following...',
                  file=sys.stderr)
            return main([target if a == raw_url else a for a in argv])
    if d.get('pdf'):   # the link gave a PDF, whatever its address looks like
        return pdf_note.save_pdf(url, args)
    article.save_web(url, args, d, used_method)
