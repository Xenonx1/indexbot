"""Pure helper functions (no third-party imports, easy to test)."""
import os
import re

_TAG_RE = re.compile(r"(?<!\w)#\w+", re.UNICODE)
_TAG_FIND = re.compile(r"(?<!\w)#(\w+)", re.UNICODE)
_WORD_RE = re.compile(r"[^\W_]{3,}", re.UNICODE)
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)

STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "you",
    "your", "not", "but", "his", "her", "its", "has", "have", "had", "all",
    "full", "video", "videos", "mp4", "mkv", "avi", "webm", "www", "com",
    "http", "https", "part", "new", "out", "get", "can", "who", "how",
}


def make_title(caption, file_name):
    """First caption line without #tags; falls back to the file name."""
    for line in (caption or "").splitlines():
        text = _TAG_RE.sub("", line)
        text = re.sub(r"\s+", " ", text).strip(" -|:")
        if text:
            return text[:200]
    if file_name:
        name = os.path.splitext(file_name)[0]
        name = re.sub(r"[._]+", " ", name)
        name = re.sub(r"\s+", " ", name).strip()
        if name:
            return name[:200]
    return "Untitled"


def make_hashtags(caption, title, limit=12):
    """Explicit #tags from the caption first, then keywords from the title."""
    tags, seen = [], set()

    def add(tag):
        tag = tag.lower()
        if tag and tag not in seen and len(tag) <= 30:
            seen.add(tag)
            tags.append(tag)

    for t in _TAG_FIND.findall(caption or ""):
        add(t)
    for w in _WORD_RE.findall((title or "").lower()):
        if w in STOPWORDS:
            continue
        if w.isdigit() and len(w) != 4:
            continue
        add(w)
    return tags[:limit]


def tokenize(text):
    """Lowercase words of a text. '_', '.', '-' and other symbols separate words."""
    return _TOKEN_RE.findall((text or "").lower())


def make_search_text(title, file_name, tags):
    """Normalised text stored in the database; searches match whole words in it."""
    return " ".join(tokenize(" ".join([title or "", file_name or "", " ".join(tags or [])])))


def fmt_dur(seconds):
    seconds = int(seconds or 0)
    if seconds <= 0:
        return ""
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
