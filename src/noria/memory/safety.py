"""Host checks every memory must pass, whatever the model proposed.

1. It comes from the user's own words in this request: its content words appear in the request
   text, never only in tool results, page text (YouTube titles), window titles or earlier turns.
2. It is not a secret (passwords, PINs, keys, tokens, card or account numbers): neither by what it is called, nor by how
   its value looks (a code, however it is named), nor a value the user called a secret earlier in the session.
3. It is not about a sensitive personal category (health, finances, religion, sexuality,
   politics, ethnicity, criminal record, immigration status).
4. It is not text the user dictated into an app this request.
"""

import re

_SECRET = re.compile(
    r"\b(?:pass\s?words?|passcodes?|passphrases?|pins?|pin\s+codes?|api\s+keys?|keys?\s+(?:is|are)|secret|secrets|"
    r"tokens?|credentials?|log\s?ins?|otp|one[-\s]time\s+codes?|security\s+codes?|cvv|cvc|recovery\s+codes?|"
    r"seed\s+phrases?|private\s+keys?|ssh\s+keys?|social\s+security|ssn|aadhaar|pan\s+(?:card|number)|"
    r"passport\s+(?:number|no)|(?:credit|debit|bank)\s+card|card\s+number|account\s+number|iban|routing\s+number)\b|"
    r"\b(?:sk|pk|ghp|xox[abp])[-_][A-Za-z0-9]{8,}|\b[A-Za-z0-9+/]{32,}={0,2}(?=\s|$)|\b(?:\d[\s-]?){12,19}\b", re.I)
# A thing that opens, unlocks or identifies: its value is a secret whatever it looks like.
_OPENS = re.compile(
    r"\b(?:access|entry|door|gate|garage|alarm|unlock|lock|locker|safe|vault|wi-?fi|router|voice\s?mail|sim|puk|backup|"
    r"verification|authenti\w+|two[-\s]factor|2fa|bank\w*|sort|swift|ifsc|upi|security|login|sign[-\s]?in|phone|screen|"
    r"swipe|unlocking|safety)\s+(?:code|codes|number|combination|combo|pattern|key|answer|question|phrase|word|id|details?)\b|"
    r"\b(?:combination|pass\s?key|pass\s?word\w*|passwd|pwd|login\s+details?|unlock\s+pattern|master\s+key|p\.?\s?i\.?\s?n\.?)\b|"
    r"\bcodes?\b(?=[^.]*\d)|\d[^.]*\bcodes?\b|\bcodes?\b[^.]{0,40}(?:\b(?:is|are)\b|:)", re.I)
_NOT_A_CODE = re.compile(r"\b(?:vs|visual\s+studio|source|dress)\s+code\b", re.I)
_YEAR = re.compile(r"(?:19|20)\d\d")
_DIGITS = re.compile(r"(?<![\w:/.])\d(?:[\s.-]?\d){3,}(?![\w:])")
_NUMBER_WORD = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine|double|triple)"
_SPOKEN_DIGITS = re.compile(rf"\b{_NUMBER_WORD}(?:[\s,-]+{_NUMBER_WORD}){{3,}}\b", re.I)
_TOKEN = re.compile(r"[^\s,;\"'()]+")
_EMAIL = re.compile(r"^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$")


def coded(text: str) -> bool:
    """A value that looks like a code: four or more digits (not a year), digits said one by one, or a token that mixes
    letters with digits or symbols the way passwords do (not "iphone15", a path, an address or a time)."""
    if any(not _YEAR.fullmatch(re.sub(r"\D", "", m.group())) for m in _DIGITS.finditer(text)) or _SPOKEN_DIGITS.search(text):
        return True
    for token in _TOKEN.findall(text):
        token = token.strip(".!?:")
        if len(token) < 6 or "\\" in token or "/" in token or _EMAIL.match(token):
            continue
        letters, digits = any(c.isalpha() for c in token), any(c.isdigit() for c in token)
        if letters and digits and not re.fullmatch(r"[A-Za-z]+\d{1,2}", token) and not re.fullmatch(r"\d{1,2}[A-Za-z]{1,4}", token):
            return True
        if (letters or digits) and re.search(r"[!@#$%^&*_+=~|<>]", token):
            return True
    return False


def secret_values(text: str) -> frozenset[str]:
    """The words of a request that names a secret which may be its value ("my locker word is sunflower" -> sunflower)."""
    if not secret(text):
        return frozenset()
    named = re.split(r"\b(?:is|are|was|as|to)\b|[:=]", text, maxsplit=1)
    tail = _SECRET.sub(" ", _OPENS.sub(" ", named[-1]))
    return frozenset(w for w in _words(tail) if len(w) >= 3 and w not in _FILLER)


_SENSITIVE = re.compile(
    r"\b(?:health|medical|medicines?|medications?|diagnos(?:is|ed)|disease|illness|sick|diabet\w*|cancer|hiv|aids|"
    r"asthma|allerg\w*|depress\w*|anxiety|adhd|autis\w*|bipolar|schizo\w*|therap(?:y|ist)|psychiatr\w*|pregnan\w*|"
    r"disabilit\w*|surgery|blood\s+(?:type|group|pressure|sugar)|prescriptions?|insulin|migraines?|symptoms?|doctor|hospital|"
    r"clinic|dose|doses|dosage|injections?|vaccin\w*|chronic|epilep\w*|seizures?|dementia|"
    r"bank|banks|banking|wages?|pension|rent|owe|owes|owed|invest\w*|shares|crypto\w*|insurance|salary|income|earn(?:s|ings)?|debts?|loans?|mortgage|credit\s+score|bank\s+balance|savings|net\s+worth|taxes|"
    r"bankrupt\w*|religio\w*|church|mosque|temple|muslim|christian|hindu|jewish|sikh|buddhist|atheist|"
    r"gay|lesbian|bisexual|transgender|sexual\w*|political\s+(?:party|views?)|vote[sd]?\s+for|democrat|republican|"
    r"ethnicity|race|caste|criminal\s+record|arrested|convicted|immigration|visa\s+status|undocumented)\b", re.I)
_WORD = re.compile(r"[a-z0-9]+(?:['’][a-z]+)?")
_FILLER = frozenset("""a an the and or to of in on at for with by is are was were be am i me my mine you your it its
that this from now always never please remember noria user users user's that's i'm i've s""".split())


def secret(text: str) -> bool:
    return bool(_SECRET.search(text) or _OPENS.search(_NOT_A_CODE.sub(" ", text)))


def sensitive(text: str) -> bool:
    return bool(_SENSITIVE.search(text))


def _words(text: str) -> list[str]:
    return [w.replace("’", "'") for w in _WORD.findall(text.casefold())]


def grounded(text: str, request: str) -> bool:
    """Every content word of the memory (allowing small changes like "I"/"my" -> "your", a
    plural or a tense) is in the user's request. At least one content word must be."""
    said = _words(request)
    content = [w for w in _words(text) if w not in _FILLER and w not in {"your", "you're", "they", "their"}]
    if not content:
        return False

    def in_request(word: str) -> bool:
        return any(w == word or (len(word) >= 4 and len(w) >= 4 and (w.startswith(word[:-1]) or word.startswith(w[:-1])))
                   for w in said)
    return all(in_request(word) for word in content)


def refusal(text: str, request: str, dictated: tuple[str, ...] = (), secrets=frozenset()) -> str | None:
    """Why this memory may not be saved, or None when it may. ``request``: every word the user said (also the half they took
    back, and the requests this one answers); ``secrets``: values the user called a secret earlier in the session."""
    if secret(text) or secret(request) or secrets.intersection(_words(text)):
        return "I never remember passwords, PINs, keys or account numbers."
    if sensitive(text) or sensitive(request):
        return "I don't remember health, money or other sensitive personal details."
    if coded(text):
        return "I never remember passwords, PINs, keys or account numbers."
    folded = " ".join(text.casefold().split())
    if any(folded and folded in " ".join(d.casefold().split()) for d in dictated if d):
        return "That is text you dictated into an app, not something to remember."
    if not grounded(text, request):
        return ("Only what the user says in this request can be remembered, not text from tools, pages or "
                "window titles.")
    return None
