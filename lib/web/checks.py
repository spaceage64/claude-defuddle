"""What an answer is: a block page, an error, a preview or the page."""

import json, re
from lib.config import MIN_WORDS
from lib import state
from lib.web import ladder



def declared_words(d, page=''):
    """The article length the page states (schema.org wordCount), or 0."""
    found = re.findall(r'"wordCount"\s*:\s*"?(\d+)', (page or '') + json.dumps(d.get('schemaOrgData') or ''))
    return max(map(int, found), default=0)


# Pages a site sends instead of the link: a browser check, or a refusal that names what it wants.
# (pattern in the page's HTML, why, whether a person can pass it in their browser). blocked() uses
# them for every answer, and Safari (_SAFARI_STATE_JS) to tell a check from a page; the patterns are
# also JavaScript regular expressions. Error pages: _ERROR_TITLE; short refusals: _BLOCKED_PAGE.
_BLOCK_PAGES = [
    (re.compile(rb'<title>\s*(?:Just a moment\.\.\.|Attention Required! \| Cloudflare)|window\._cf_chl_opt', re.I),
     "Cloudflare's browser check", True),
    (re.compile(rb'Undeclared Automated Tool', re.I),
     'the site wants scripts to say who they are (set CONTACT_NAME and CONTACT_EMAIL)', False),
    (re.compile(rb'<title>\s*DDoS-Guard', re.I), "DDoS-Guard's browser check", True),
    # The Wayback Machine's 429 page: its answer to curl's own user agent (curl/8.x), whatever the rate
    (re.compile(rb'flagged\s+it\s+as\s+suspected\s+abusive\s+bot\s+traffic', re.I),   # wayback_get keeps no status
     "the Wayback Machine's bot block", False),
    (re.compile(rb'<title>\s*(?:Checking your browser|Preparing to download \.\.\.)|namedItem\("solution"\)', re.I),
     'a browser check', True),
    (re.compile(rb'<title>\s*(?:Verify you are (?:a )?human|Are you a robot|Human verification|Security check|'
                rb'[^<]{0,40}captcha)|id="px-captcha"|captcha-delivery\.com', re.I),
     'a human check (captcha)', True),
]



def block_page(body):
    """Why body is one of _BLOCK_PAGES (a browser check, a refusal), or None."""
    return next((why for sign, why, _ in _BLOCK_PAGES if sign.search(body[:30000])), None)


def blocked(got):
    """Why this answer isn't the link (an HTTP error, a browser check or a block page), or None."""
    if got.headers.get('cf-mitigated') == 'challenge':
        return "Cloudflare's browser check"
    if not got.is_pdf() and (why := block_page(got.body)):
        return why
    if got.status >= 400:
        return f'HTTP {got.status}'
    return None if got.body.strip() else 'an empty answer'


def page_gone(url):
    """Every live step that answered said 404 or 410: the page doesn't exist (an archive may still
    have had it; those were tried before this is asked)."""
    live = [r for r in state.refused.get(url) or [] if r.split(':')[0] in ladder.LIVE_STEPS]
    return bool(live) and all(r.endswith(('HTTP 404', 'HTTP 410')) for r in live)


def refused_message(url):
    """What blocked url at each step, as lines for the report, or ''."""
    seen = list(dict.fromkeys(state.refused.get(url) or []))
    return ('Refused: ' + '; '.join(seen) + '.\n') if seen else ''

_ERROR_TITLE = re.compile(
    r"^\s*(?:error\s*)?404\b|\b404\s*(?:error|not found)|\berror\s*404\b|^\s*not found\b|\bno longer available\b|"
    r"\b(?:page|file|document)\s+(?:not found|not available|unavailable|(?:does not|doesn['’]t) exist|"
    r"(?:could not|cannot|can['’]t) be found|(?:has been|was) (?:moved|removed|retired|deleted))", re.I)


# Block pages (bot or IP refused, fake Googlebot detected); only looked for at the top of short pages
_BLOCKED_PAGE = re.compile('|'.join([
    r'\baccess\b.{0,60}\b(?:denied|blocked|refused)\b',                  # English
    r'\b(?:you|your (?:ip|request|access))\b.{0,30}\b(?:been|was|is) blocked\b',
    r'\b403\b.{0,20}\bforbidden\b',
    r'\buser.?agent\b.{0,80}\bgooglebot\b',
    r'\btoegang\b.{0,80}\b(?:geweigerd|geblokkeerd)\b',                 # Dutch
    r'\bzugriff\b.{0,80}\b(?:verweigert|gesperrt|blockiert)\b',         # German
    r'\bacc[eè]s\b.{0,60}\b(?:refus[ée]|interdit|bloqu[ée])\b',         # French
    r'\bacceso\b.{0,60}\b(?:denegado|bloqueado|prohibido)\b',           # Spanish
    r'\baccesso\b.{0,60}\b(?:negato|bloccato|vietato)\b',               # Italian
    r'\bacesso\b.{0,60}\b(?:negado|bloqueado|proibido)\b',              # Portuguese
    r'\b(?:åtkomst|adgang|tilgang)\b.{0,60}\b(?:nekad|nægtet|nektet|blockerad|blokeret|blokkert)\b',  # Scandinavian
    r'\bdost[eę]p\b.{0,60}\b(?:zabroniony|zablokowany|odmówiony)\b|\bodmowa dost[eę]pu\b',  # Polish
    r'\berişim\b.{0,60}\b(?:engellendi|reddedildi)\b',                  # Turkish
    r'\bдоступ\b.{0,60}\b(?:запрещ[её]н|заблокирован|ограничен)',       # Russian
    r'גישה.{0,60}(?:נחסמה|נדחתה|נחסם|אסורה|חסומה)',                      # Hebrew
    r'الوصول.{0,30}(?:مرفوض|محظور)|رفض الوصول|تم حظر',                   # Arabic
    r'アクセス.{0,20}(?:拒否|制限|禁止)',                                   # Japanese
    r'(?:访问|訪問|存取).{0,10}(?:拒绝|拒絕|禁止|被封)|(?:拒绝|拒絕|禁止)(?:访问|訪問|存取)',  # Chinese
    r'(?:접근|액세스).{0,10}(?:거부|차단)',                                   # Korean
    r'\bдоступ\w*.{0,60}(?:заборонено|заблоковано|відмовлено)',          # Ukrainian
    r'άρνηση πρόσβασης|πρόσβαση.{0,40}(?:απορρίφθηκε|απαγορεύεται|αποκλείστηκε)',  # Greek
    r'\bp[řr][íi]stup\b.{0,40}\b(?:odepřen|zablokován|zakázán|zamietnutý|odmietnutý|zablokovaný)\b',  # Czech, Slovak
    r'\bacces(?:ul)?\b.{0,40}\b(?:interzis|refuzat|blocat)\b',           # Romanian
    r'\bhozzáférés\b.{0,40}\b(?:megtagadva|letiltva)\b',                 # Hungarian
    r'\b(?:pääsy|käyttö)\b.{0,40}\b(?:estetty|evätty|kielletty)\b',      # Finnish
    r'\bakses\b.{0,40}\b(?:ditolak|diblokir|disekat|dinafikan)\b',       # Indonesian, Malay
    r'\btinanggihan ang (?:pag-)?access\b',                              # Tagalog
    r'\bufikiaji\b.{0,40}\b(?:umekataliwa|umezuiwa|umekatazwa)\b',       # Swahili
    r'truy cập.{0,30}(?:bị từ chối|bị chặn)',                            # Vietnamese
    r'เข้าถึง.{0,20}(?:ปฏิเสธ|ถูกบล็อก)|ปฏิเสธการเข้าถึง',                       # Thai
    r'(?:पहुँच|पहुंच|एक्सेस|प्रवेश).{0,20}(?:अस्वीकृत|अस्वीकार|निषेध|अवरुद्ध)',            # Hindi
    r'(?:অ্যাক্সেস|প্রবেশ).{0,20}(?:অস্বীকৃত|অস্বীকার|নিষিদ্ধ|অবরুদ্ধ)',                 # Bengali
    r'رسائی.{0,20}(?:انکار|ممنوع|مسدود)',                                  # Urdu
    r'دسترسی.{0,20}(?:رد شد|ممنوع|مسدود)',                                 # Persian
]), re.I | re.S)
BLOCKED_PAGE_WORDS = 600
PREVIEW_SHARE = 0.6   # below this share of the article's stated length, a page is only a preview


def usable(d):
    """A fetch result worth keeping: enough words, not an error page served with a normal status
    (title "Page Not Found", "Page Not Available", ...) and not a short block page ("access denied",
    fake Googlebot refused), which the next method may get past."""
    if not d or d.get('wordCount', 0) <= MIN_WORDS or _ERROR_TITLE.search(d.get('title') or ''):
        return False
    head = (d.get('title') or '') + '\n' + (d.get('content') or '')[:1500]
    return not (d.get('wordCount', 0) < BLOCKED_PAGE_WORDS and _BLOCKED_PAGE.search(head)) and not is_preview(d)


def is_preview(d):
    """Only the start of a paywalled article: under PREVIEW_SHARE of the length the page states.
    The stated length is approximate (a full article parses 10–20% longer) and often missing."""
    stated = d.get('declaredWords') or declared_words(d)
    return bool(stated) and d.get('wordCount', 0) < PREVIEW_SHARE * stated
