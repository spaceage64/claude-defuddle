# isbn13.py — run by defuddle (lib/books.py) with uv:
#     uv run --no-project --with isbnlib python isbn13.py CANDIDATE...   (prints JSON: the valid ISBN-13s)

import sys, json, isbnlib
out = []
for raw in sys.argv[1:]:
    c = isbnlib.canonical(raw)
    c = isbnlib.to_isbn13(c) if isbnlib.is_isbn10(c) else c
    if isbnlib.is_isbn13(c) and c not in [x[0] for x in out]:
        out.append([c, isbnlib.mask(c) or c])
print(json.dumps(out))
