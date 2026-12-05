"""Pure text helpers shared by indexing, search and rehashtag jobs."""
import hashlib
import os
import re

NO_TITLE_TAG = "notitle"

# Supports adjacent hashtags (#one#two), underscores, and Unicode letters.
_HASHTAG_GROUP = re.compile(r"(?<![\w/&])((?:#[\w]{1,40})+)", re.UNICODE)
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)

# Canonical tag names are stored without a leading '#'.
_AUTO_PATTERNS = (
    ("resolution", re.compile(r"(?<![a-z0-9])(480p|720p|1080p|1440p|2160p|4k|8k)(?![a-z0-9])", re.I)),
    ("source", re.compile(r"(?<![a-z0-9])(blu[ ._-]?ray|web[ ._-]?dl|webrip|brrip|hdtv|hdrip|dvdrip|camrip|cam)(?![a-z0-9])", re.I)),
    ("codec", re.compile(r"(?<![a-z0-9])(x264|x265|h264|h265|hevc|av1|aac|ac3|eac3|dts|truehd)(?![a-z0-9])", re.I)),
    ("year", re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")),
    ("language", re.compile(r"(?<![a-z])(hindi|english|tamil|telugu|malayalam|kannada|bengali|marathi|gujarati|korean|japanese)(?![a-z])", re.I)),
)


def _clean(text):
    return (text or "").replace("\x00", "")


def tokenize(text):
    """Lowercase Unicode words; punctuation, underscores and symbols separate words."""
    return _TOKEN_RE.findall(_clean(text).lower())


def extract_hashtags(text, limit=30):
    """Extract explicit caption hashtags, normalised to lowercase without '#'."""
    tags, seen = [], set()
    for group in _HASHTAG_GROUP.findall(_clean(text)):
        for raw in group.split("#"):
            tag = raw.lower().strip("_")
            if not tag or len(tag) > 40 or tag in seen:
                continue
            seen.add(tag)
            tags.append(tag)
    return tags[:limit]


def extract_auto_hashtags(*texts):
    """Infer common media metadata tags from the title, filename and caption."""
    source = " ".join(_clean(part) for part in texts).lower()
    tags, seen = [], set()
    for _kind, pattern in _AUTO_PATTERNS:
        for match in pattern.findall(source):
            value = match.lower()
            value = re.sub(r"[ ._-]+", "", value)
            if value not in seen:
                seen.add(value)
                tags.append(value)
    return tags


def make_hashtags(caption, file_name, title):
    """Combine real caption hashtags and inferred media metadata tags."""
    tags, seen = [], set()
    for tag in extract_hashtags(caption) + extract_auto_hashtags(title, file_name, caption):
        tag = tag.lower().lstrip("#").strip("_")
        if tag and tag not in seen:
            seen.add(tag)
            tags.append(tag)
    if (not title or title.strip().lower() == "untitled") and NO_TITLE_TAG not in seen:
        tags.append(NO_TITLE_TAG)
    return tags


def make_title(caption, file_name):
    """First meaningful caption line without hashtags; otherwise use filename."""
    for line in _clean(caption).splitlines():
        text = _HASHTAG_GROUP.sub(" ", line)
        text = re.sub(r"\s+", " ", text).strip(" -|:")
        if text:
            return text[:200]
    if file_name:
        name = os.path.splitext(_clean(file_name))[0]
        name = re.sub(r"[._]+", " ", name)
        name = re.sub(r"\s+", " ", name).strip()
        if name:
            return name[:200]
    return ""


def make_meta(caption, file_name):
    """Return a display title and explicit caption hashtags."""
    title = make_title(caption, file_name)
    tags = extract_hashtags(caption)
    if not title:
        title = "Untitled"
        if NO_TITLE_TAG not in tags:
            tags.append(NO_TITLE_TAG)
    return title, tags


def make_search_text(title, file_name, tags, caption=""):
    """Index all caption lines, title, filename and hashtags as searchable words."""
    content = " ".join([
        title or "",
        file_name or "",
        caption or "",
        " ".join(tags or []),
    ])
    # Stable de-duplication keeps the generated tsvector reasonably small.
    return " ".join(dict.fromkeys(tokenize(content)))


def make_fp(title, size):
    """Duplicate fingerprint: same normalised title + same size = same video."""
    key = " ".join(tokenize(title)) + "|" + str(int(size or 0))
    return hashlib.md5(key.encode("utf-8")).hexdigest()


def parse_query(q):
    """Return (exact hashtags, [(word, is_prefix), ...]) from an inline query."""
    q = _clean(q)
    tags, seen = [], set()
    for raw in re.findall(r"#([\w]{1,40})", q, re.UNICODE):
        tag = raw.lower().strip("_")
        if tag and tag not in seen:
            seen.add(tag)
            tags.append(tag)
    rest = re.sub(r"#[\w]{1,40}", " ", q, flags=re.UNICODE)
    terms = []
    for raw in rest.split():
        prefix = raw.endswith("*")
        toks = tokenize(raw[:-1] if prefix else raw)
        for i, tok in enumerate(toks):
            terms.append((tok, prefix and i == len(toks) - 1))
    return tags[:5], terms[:8]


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
