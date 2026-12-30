"""The AI provider: summaries, tags, chapters and file names."""

import base64, json, re, subprocess, sys
from lib.config import (
    AI_API_KEY, AI_BASE_URL, AI_FALLBACK_MODEL, AI_LLM, AI_MODEL, AI_OLDER_MODELS,
    MIN_WORDS)
from lib import vault
from lib.web import http


# Gemini 4 models are named after elements instead of their family: the family each one replaces
GEMINI_ELEMENTS = {'hydrogen': 'flash'}


def older_gemini_models(alias, newest=False):
    """Older stable versions of a Gemini '-latest' alias's family, newest first, from Gemini's model
    list (e.g. gemini-flash-lite-latest → gemini-3.1-flash-lite, gemini-2.5-flash-lite); element-named
    models (gemini-4-hydrogen) count for the family in GEMINI_ELEMENTS. The newest version is left out:
    that is the one the alias points at, unless newest (the alias itself is gone, HTTP 404).
    [] for other names or when the list fails."""
    family = re.fullmatch(r'gemini-(.+)-latest', alias)
    if not family:
        return []
    try:
        r = http.curl(f'https://generativelanguage.googleapis.com/v1beta/models?key={AI_API_KEY}&pageSize=1000', max_time=10)
        listed = json.loads(r.stdout).get('models', [])
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    versions = []
    for m in listed:
        v = re.fullmatch(r'models/(gemini-(\d+(?:\.\d+)*)-([a-z-]+))', m.get('name', ''))
        if v and GEMINI_ELEMENTS.get(v.group(3), v.group(3)) == family.group(1) \
                and 'generateContent' in m.get('supportedGenerationMethods', []):
            versions.append((tuple(map(int, v.group(2).split('.'))), v.group(1)))
    return [name for _, name in sorted(versions, reverse=True)[0 if newest else 1:]]


_ai_last_model = None   # the model that last answered ai_request, for available_ai_model()


def ai_request(prompt, timeout=60, json_reply=False, image=None):
    """Send a prompt to the provider configured by AI_LLM / AI_MODEL and return the reply text.
    image: (mime type, bytes) sent along with the prompt (a page of a PDF, for example).
    With a list of models, an overloaded, rate-limited or retired one (HTTP 404/429/5xx, timeout) passes
    to the next, and then to AI_OLDER_MODELS older versions of a Gemini '-latest' alias (with the newest
    version itself when the alias is gone). json_reply asks the
    provider for valid JSON only. Raises when all fail; callers then fall back to the Claude CLI."""
    global _ai_last_model
    import urllib.request as _urlreq, urllib.error as _urlerr
    models = [AI_MODEL] if isinstance(AI_MODEL, str) else list(AI_MODEL)
    older = AI_LLM == 'gemini' and AI_OLDER_MODELS > 0   # older versions not added yet
    mime, data = (image[0], base64.b64encode(image[1]).decode()) if image else ('', '')
    i = 0
    while i < len(models):
        model = models[i]
        last = i == len(models) - 1 and not older
        if AI_LLM == 'gemini':
            url  = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={AI_API_KEY}'
            body = {'contents': [{'parts': [{'text': prompt}] + ([{'inline_data': {'mime_type': mime, 'data': data}}] if image else [])}],
                    **({'generationConfig': {'responseMimeType': 'application/json'}} if json_reply else {})}
            headers, pick = {}, lambda d: d['candidates'][0]['content']['parts'][0]['text']
        elif AI_LLM == 'openai':
            url  = (AI_BASE_URL.rstrip('/') + '/chat/completions') if AI_BASE_URL else 'https://api.openai.com/v1/chat/completions'
            content = [{'type': 'text', 'text': prompt}, {'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{data}'}}] if image else prompt
            body = {'model': model, 'messages': [{'role': 'user', 'content': content}],
                    **({'response_format': {'type': 'json_object'}} if json_reply else {})}
            headers, pick = {'Authorization': f'Bearer {AI_API_KEY}'}, lambda d: d['choices'][0]['message']['content']
        elif AI_LLM == 'ollama':
            url  = 'http://localhost:11434/api/generate'
            body = {'model': model, 'prompt': prompt, 'stream': False, **({'format': 'json'} if json_reply else {}),
                    **({'images': [data]} if image else {})}
            headers, pick = {}, lambda d: d['response']
        else:
            raise ValueError(f'Unsupported AI_LLM: {AI_LLM!r}')
        req = _urlreq.Request(url, data=json.dumps(body).encode(),
                              headers={'Content-Type': 'application/json', **headers})
        try:
            # An overloaded model can hang instead of answering 503: don't wait long when another follows
            with _urlreq.urlopen(req, timeout=timeout if last else min(timeout, 20)) as r:
                reply = pick(json.loads(r.read()))
            _ai_last_model = model
            return reply
        except (_urlerr.HTTPError, TimeoutError, _urlerr.URLError) as e:
            gone = getattr(e, 'code', 0) == 404   # model retired or renamed
            busy = gone or isinstance(e, TimeoutError) or getattr(e, 'code', 0) in (429, 500, 502, 503, 504) \
                   or isinstance(getattr(e, 'reason', None), TimeoutError)
            if busy and older and i == len(models) - 1:
                older = False
                retired = gone and model == models[0]
                models += [m for m in older_gemini_models(models[0], newest=retired)
                           if m not in models][:AI_OLDER_MODELS + retired]
            if not busy or i == len(models) - 1:
                raise
            print(f'{model} unavailable ({e}) — trying {models[i + 1]}...', file=sys.stderr)
        i += 1


def available_ai_model():
    """The first model in the AI_MODEL fallback chain that answers right now, for tools that take one
    model name (marker); the first configured model when none answers."""
    try:
        ai_request('Reply with OK.', timeout=30)
        return _ai_last_model
    except Exception:
        return AI_MODEL if isinstance(AI_MODEL, str) else AI_MODEL[0]


def ai_enrich(title, author, content, needs_chapters=False):
    """Call an AI model for description, summary, tags, and optionally chapters.

    Uses the provider configured by AI_LLM / AI_MODEL via direct API call.
    Falls back to the Claude CLI (always available in Claude Code) if the call fails.
    """
    if not content or len(content.split()) < MIN_WORDS:
        return '', '', [], []

    chapters_field = ''
    chapters_rule  = ''
    if needs_chapters:
        chapters_field = ',\n  "chapters": [{"time": "M:SS or H:MM:SS", "title": "..."}, ...]'
        chapters_rule  = '- chapters: list of logical sections with their start timecode from the transcript (5-10 chapters)\n'

    prompt = f"""Analyze this content and return ONLY a valid JSON object with exactly these fields:
{{
  "description": "a clear, neutral description in ~25 words",
  "summary": "a summary of the key points in ~110 words",
  "tags": ["lowercase-kebab-case-tag", ...]{chapters_field}
}}

Rules:
- tags: 5-10 items, lowercase kebab-case, about the content (e.g. "obsidian", "note-taking")
{chapters_rule}- Return ONLY the JSON object, no other text, no markdown code fences

Title: {title}
Author: {author}

Content:
{content}"""

    def _parse(raw):
        raw = re.sub(r'^```(?:json)?\s*', '', raw.strip())
        raw = re.sub(r'\s*```$', '', raw)
        data = json.loads(raw)
        return (
            data.get('description', ''),
            data.get('summary', ''),
            # Not every model keeps to kebab case (gemini-2.5-flash-lite: 'database systems', 'MonetDB')
            list(dict.fromkeys(t for t in (vault._slug(t) for t in data.get('tags', [])) if t)),
            data.get('chapters', [])
        )

    # Try configured provider via direct API call
    if AI_API_KEY or AI_LLM == 'ollama':
        try:
            return _parse(ai_request(prompt, json_reply=True))
        except Exception as e:
            print(f'{AI_LLM} enrichment failed ({e}) — falling back to Claude...', file=sys.stderr)

    # Fall back to Claude CLI (always available in Claude Code, no key needed)
    try:
        result = subprocess.run(
            ['claude', '-p', prompt, '--model', AI_FALLBACK_MODEL, '--output-format', 'text'] if AI_FALLBACK_MODEL else ['claude', '-p', prompt, '--output-format', 'text'],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120
        )
        return _parse(result.stdout)
    except Exception as e:
        print(f'Claude enrichment failed too ({e}) — no description, summary or tags.', file=sys.stderr)
        return '', '', [], []


def ai_json(prompt, timeout=60):
    """A JSON object from the AI provider (AI_LLM), else from the Claude CLI; {} when neither answers."""
    raw = None
    if AI_API_KEY or AI_LLM == 'ollama':
        try:
            raw = ai_request(prompt, timeout=timeout, json_reply=True)
        except Exception as e:
            print(f'{AI_LLM} failed ({e}) — falling back to Claude...', file=sys.stderr)
    if raw is None:
        cmd = ['claude', '-p', prompt, '--output-format', 'text'] + (['--model', AI_FALLBACK_MODEL] if AI_FALLBACK_MODEL else [])
        try:
            raw = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120).stdout
        except (OSError, subprocess.SubprocessError):
            return {}
    try:
        data = json.loads(re.sub(r'^```(?:json)?\s*|\s*```$', '', (raw or '').strip()))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
