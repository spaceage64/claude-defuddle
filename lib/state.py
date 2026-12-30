"""What this run knows: its options and what the steps found so far. One process reads one link
(a batch runs each link in a process of its own), so this is module-level state; main() sets
the options, the steps fill in the rest."""

# Options (main, from the command line)
raw_url = None      # the link as given; a rerun (handoff._rerun) replaces it in the arguments
page_range = None   # --pages, e.g. '305-393': convert only these pages of a PDF
as_type = None      # --as doc/paper/book: the type a PDF is saved as, instead of detecting it
pdf_source = None   # --source: the link a local PDF was saved from

# Found while fetching
refused = {}          # url → why each step failed ('chrome: Cloudflare's browser check'), for the report
fetched_pdf = {}      # url → its Got, when the PDF came with the link's first fetch
refresh_seen = set()  # links already followed as a redirect stub (<meta http-equiv="refresh">)
safari_loaded = set() # links loaded in the hidden Safari window (once per run)
safari_pages = {}     # url → what the hidden window got for it ({'state', 'url', 'html'})
pdf_name = ''         # file name of the PDF as it was found (server, Downloads, local file): 'filename' field
