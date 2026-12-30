# marker_json_fix.py — used by defuddle (lib/pdf_convert.py).
#
# marker asks the LLM for JSON with LaTeX in it, and the model sometimes writes a single backslash:
# '\tag', '\tau', '\text', '\nu', '\frac', '\beta', '\rho' are then valid JSON escapes (tab, newline,
# form feed, backspace, return) and the formula silently loses them; other commands ('\alpha')
# are invalid JSON, and marker retries or drops the block. Repaired before marker parses the reply.

import json, re
_LATEX = set('tag tau text textbf textit textrm textsf texttt textstyle times theta tilde to top tfrac '
             'tanh tan triangle therefore nu neq ne nabla newline not ni nonumber notin nolimits ngeq nleq '
             'frac forall flat beta bar bf big bigg bigl bigr bigm binom bullet backslash bot bmatrix begin '
             'boldsymbol bm boxed rho right rangle rightarrow rm rceil rfloor rbrace Re'.split())
_ESC = re.compile(r'\\(\\|[tnfbr][A-Za-z]*|u[0-9a-fA-F]{4}|["/]|.)', re.S)

def _fix(m):
    t = m.group(1)
    if t == '\\' or t in ('"', '/') or (t[0] == 'u' and len(t) == 5):
        return m.group(0)                      # a real JSON escape
    if t[0] in 'tnfbr' and t not in _LATEX:
        return m.group(0)                      # '\n' before text: a real newline
    return '\\\\' + t                          # a LaTeX command: keep its backslash

class _Json:
    JSONDecodeError = json.JSONDecodeError
    dumps = staticmethod(json.dumps)
    @staticmethod
    def loads(text, *a, **k):
        return json.loads(_ESC.sub(_fix, text), *a, **k)

import marker.services.gemini as _g
_g.json = _Json

# surya sends a whole step (all pages' OCR, layout, tables) to its local model server as one batch
# without a progress bar; show one per batch ('OCR pages: 25%|…| 116/464') for _run_marker to read
try:
    import sys, threading
    from tqdm import tqdm
    import surya.inference.backends.openai_client as _oc
    _STEPS = {'high_accuracy_bbox': 'OCR pages', 'block': 'OCR blocks', 'layout': 'Layout pages',
              'table_rec': 'Tables'}
    _bars, _lock = {}, threading.Lock()
    _one, _batch = _oc._generate_one, _oc.chat_completions_batch

    def _generate_one(item, *a, **k):
        result = _one(item, *a, **k)
        with _lock:
            bar = _bars.pop(id(item), None)   # retries of the same item count once
        if bar:
            bar.update(1)
        return result

    def chat_completions_batch(batch, *a, **k):
        if not batch:
            return _batch(batch, *a, **k)
        step = _STEPS.get(batch[0].prompt_type, str(batch[0].prompt_type))
        bar = tqdm(total=len(batch), desc=step, file=sys.stderr, mininterval=5)
        with _lock:
            _bars.update((id(item), bar) for item in batch)
        try:
            return _batch(batch, *a, **k)
        finally:
            with _lock:
                for item in batch:
                    _bars.pop(id(item), None)
            bar.close()

    _oc._generate_one, _oc.chat_completions_batch = _generate_one, chat_completions_batch
    for _name in ('llamacpp', 'vllm'):
        try:
            _mod = __import__(f'surya.inference.backends.{_name}', fromlist=['x'])
            _mod.chat_completions_batch = chat_completions_batch
        except Exception:
            pass
except Exception:   # another surya version: convert without these bars
    pass
