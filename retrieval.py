"""Pluggable web retrieval for the panel.

Design constraints:
- stdlib only, like the rest of the repo;
- a real search backend, not a memorized list: SearXNG-compatible JSON or Brave;
- top-k and an on-disk cache (same query twice does not spend two searches);
- fail closed: a configured-but-broken retriever raises instead of silently
  producing an ungrounded run.

Configuration is environment-only so a panel input file can never point the
retriever at an arbitrary host:

    STORM_SEARCH_PROVIDER=searx|brave
    STORM_SEARCH_URL=https://search.example.test   (SearXNG base or Brave endpoint)
    STORM_SEARCH_API_KEY=...                        (Brave only)
    STORM_CACHE_DIR=.storm-cache                    (default)
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol


class RetrievalError(RuntimeError):
    code = "retrieval_failed"


class _RetryableSearch(Exception):
    """One adapter attempt failed; ``retryable`` says whether trying again is sane."""

    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.message = message
        self.retryable = retryable


@dataclass(frozen=True)
class Source:
    title: str
    url: str
    snippet: str = ""
    # Optional longer text when a retriever returns page content rather than a
    # snippet. The citation verifier grounds quotes against it when present.
    content: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Source":
        content = str(data.get("content") or "")
        return cls(
            title=str(data.get("title", "")),
            url=str(data.get("url", "")),
            snippet=str(data.get("snippet") or content),
            content=content,
        )


class Retriever(Protocol):
    def search(self, query: str, top_k: int = 5) -> list[Source]: ...


# Keyless HTML search backends stop answering around 130 characters: the query is
# truncated or dropped and the page comes back empty, which reads downstream as "this
# seat has no sources". The budget is the search string's hard limit, not a style
# preference.
MAX_QUERY_CHARS = 120

# Words a search engine ignores anyway; they only spend characters. Question and
# second-person scaffolding is what a seat brief is mostly made of.
_QUERY_STOPWORDS = frozenset(
    """
    a an the and or but if then than that this these those there here to of in on at
    for with from by as is are was were be been being it its it's your yours you we our
    us their they them he she his her i me my mine what which who whom whose how why
    when where do does did done should would could can will just about into over under
    more most much very really also only same other such own any all both each few
    speak talk walk think say said says like make makes made get gets got go goes going
    """.split()
)

_WORD_RE = re.compile(r"[^\W_]+(?:['\u2019\-\u2013\u2014][^\W_]+)*", re.UNICODE)


def _query_words(text: str) -> list[str]:
    """Words worth searching, in order, without punctuation or markup."""
    return _WORD_RE.findall(text or "")


def compose_query(
    topic: str,
    seat_name: str = "",
    brief: str = "",
    max_chars: int = MAX_QUERY_CHARS,
) -> str:
    """Build one seat's search query: topic first, then the seat's distinctive words.

    The old template -- ``"{topic} — {seat}: {brief}"`` -- produced 200+ character
    queries that a keyless backend answered with nothing, so a seat was never actually
    searched and the run failed as if the web had no sources. A query is a search
    string: plain words, hard character budget, topic kept ahead of the seat angle so a
    truncated query still searches the question being asked.
    """
    budget = max(20, int(max_chars))
    all_topic_words = _query_words(topic)

    seen = {w.lower() for w in all_topic_words}
    extra: list[str] = []
    for word in _query_words(f"{brief} {seat_name}"):
        key = word.lower()
        if len(key) < 3 or key in _QUERY_STOPWORDS or key in seen:
            continue
        seen.add(key)
        extra.append(word)
        if len(extra) >= 8:
            break

    # Leave room for the seat angle when there is one; the topic alone is a fine query
    # when the brief carries nothing new.
    topic_budget = budget if not extra else int(budget * 0.65)

    topic_words: list[str] = []
    # A question is usually clauses joined by commas; cutting at a clause ends the query
    # on a whole thought ("...before peak") instead of mid-clause ("...what should we
    # fix"). Only fall back to word-cutting when the first clause alone is too long.
    for clause in re.split(r"[,;:\u2014\u2013?]", topic or ""):
        words = _query_words(clause)
        if not words:
            continue
        candidate = " ".join(topic_words + words)
        if len(candidate) <= topic_budget:
            topic_words += words
            continue
        if not topic_words:
            for word in words:
                if len(" ".join(topic_words + [word])) > topic_budget:
                    break
                topic_words.append(word)
        break

    parts = list(topic_words)
    length = len(" ".join(parts))
    if not parts and all_topic_words:
        parts.append(all_topic_words[0][:topic_budget])
        length = len(parts[0])

    for word in extra:
        addition = len(word) + (1 if parts else 0)
        if length + addition > budget:
            break
        parts.append(word)
        length += addition
    if not parts:
        parts.append((seat_name or "topic")[:budget])

    return " ".join(parts)


def normalize_url(url: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url.strip())
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))


class CachedRetriever:
    """Deterministic disk cache in front of any retriever (TTL, query+top_k key)."""

    def __init__(self, inner: Retriever, cache_dir, ttl_seconds: int = 86400, clock=time.time):
        self.inner = inner
        self.cache_dir = Path(cache_dir)
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, query: str, top_k: int) -> Path:
        inner = self.inner  # two search services must never share an answer
        where = f"{getattr(inner, 'provider', '')}|{getattr(inner, 'url', '') or getattr(inner, 'endpoint', '')}"
        material = f"{type(inner).__name__}|{where}|{query}|{top_k}"
        digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{digest}.json"

    def search(self, query: str, top_k: int = 5) -> list[Source]:
        path = self._path(query, top_k)
        now = self.clock()
        if path.exists():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if now - float(payload.get("created", 0)) < self.ttl_seconds:
                    return [Source.from_dict(item) for item in payload.get("sources", [])]
            except (OSError, ValueError, TypeError):
                pass  # corrupt cache entry: refetch
        sources = self.inner.search(query, top_k=top_k)
        payload = {"created": now, "sources": [s.to_dict() for s in sources]}
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return sources


def _loopback(host: str) -> bool:
    """True for localhost / 127.x / ::1 (anything else counts as remote)."""
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects instead of replaying the request (and any key) elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            newurl,
            code,
            f"Refusing redirect ({code}) to {newurl}",
            headers,
            fp,
        )


def redact(text: str, *secrets: str) -> str:
    """Error text with keys, bearer tokens and URL passwords taken out."""
    text = str(text)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[removed]")
    text = re.sub(r"(?i)\b(bearer|basic)\s+[^\s\"',;}]+", r"\1 [removed]", text)
    text = re.sub(
        r"(?i)([\w-]*(?:api[-_]?key|subscription[-_]token|access[-_]token|auth[-_]token|secret|password|\btoken)"
        r"[\"']?\s*[=:]\s*[\"']?)(?!\[removed\])[^\s\"'&,;}]+", r"\1[removed]", text)
    text = re.sub(r"(?i)(\bauthorization[\"']?\s*[=:]\s*[\"']?(?:(?:token|api[-_]?key)\s+)?)(?!bearer\b|basic\b|\[removed\])"
                  r"[^\s\"',;}]+", r"\1[removed]", text)
    text = re.sub(r"(?i)([?&](?:key|sig|signature|auth)=)(?!\[removed\])[^\s\"'&]+", r"\1[removed]", text)
    text = re.sub(r"\b(?:(?:sk|pk|rk|ghp|gho|xox[abp]|hf|gsk|xai)[-_]|AIza)[A-Za-z0-9_-]{8,}", "[removed]", text)
    return re.sub(r"(?i)\b([a-z][a-z0-9+.-]{0,20}://)[^/\s@]{1,300}@", r"\1[removed]@", text)


MAX_URL_CHARS, MAX_TITLE_CHARS, MAX_SNIPPET_CHARS = 2000, 300, 8000
MAX_TOP_K = 20


def check_top_k(value) -> int:
    if value is None:
        return 5
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_TOP_K:
        raise ValueError(f"top_k must be a whole number from 1 to {MAX_TOP_K}, not {value!r}")
    return value


class HttpSearchRetriever:
    """SearXNG-compatible JSON search, or Brave's web-search API."""

    def __init__(self, url: str, provider: str = "searx", api_key: str = "", opener=None, timeout: float = 20.0):
        try:
            parts = urllib.parse.urlsplit(url)
        except ValueError as exc:
            raise RetrievalError(f"invalid search URL: {exc}") from None
        if parts.scheme not in {"https", "http"}:
            raise RetrievalError(f"refusing search URL scheme {parts.scheme!r}")
        if parts.scheme == "http" and not _loopback(parts.hostname or ""):
            raise RetrievalError("plain http search is only allowed for loopback hosts")
        if parts.username or parts.password or "@" in parts.netloc:
            raise RetrievalError("a search URL cannot carry a user name or password; use the search key setting")
        if re.search(r"[\x00-\x20\x7f]", url):
            raise RetrievalError("a search URL cannot contain spaces or control characters")
        self.url = url
        self.provider = provider
        self.api_key = api_key
        self.timeout = timeout
        self._opener = opener

    def _build_url(self, query: str, top_k: int) -> str:
        params = {"q": query}
        if self.provider == "brave":
            params["count"] = str(max(1, min(top_k, 20)))
        else:
            params["format"] = "json"
        sep = "&" if urllib.parse.urlsplit(self.url).query else "?"
        return f"{self.url}{sep}{urllib.parse.urlencode(params)}"

    def search(self, query: str, top_k: int = 5) -> list[Source]:
        req = urllib.request.Request(self._build_url(query, top_k), method="GET")
        if self.api_key:
            header = "X-Subscription-Token" if self.provider == "brave" else "Authorization"
            # Unredirected: sent on the first request, never forwarded elsewhere.
            # Belt and braces with _NoRedirect below, which refuses redirects outright.
            req.add_unredirected_header(
                header, self.api_key if self.provider == "brave" else f"Bearer {self.api_key}"
            )
        opener = self._opener or urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                data = json.load(resp)
        except urllib.error.HTTPError as exc:
            detail = f": {exc.msg}" if exc.msg else ""
            place = self.url.split("?", 1)[0]  # a query string may hold a key
            raise RetrievalError(redact(f"search HTTP {exc.code} from {place}{detail}", self.api_key)) from None
        except urllib.error.URLError as exc:
            raise RetrievalError(redact(f"search unreachable: {exc.reason}", self.api_key)) from None
        except ValueError as exc:
            raise RetrievalError(redact(f"search returned non-JSON: {exc}", self.api_key)) from None

        if isinstance(data.get("web"), dict):
            raw = data["web"].get("results") or []
        else:
            raw = data.get("results") or []
        sources = []
        for item in raw[:top_k]:
            url = str(item.get("url") or "")
            if not url.lower().startswith(("https://", "http://")) or len(url) > MAX_URL_CHARS:
                continue
            sources.append(
                Source(
                    title=str(item.get("title") or url)[:MAX_TITLE_CHARS],
                    url=url,
                    snippet=str(item.get("content") or item.get("description") or "")[:MAX_SNIPPET_CHARS],
                )
            )
        if not sources:
            raise RetrievalError(f"search returned no usable results for: {query}")
        return sources


class DuckDuckGoRetriever:
    """Keyless HTML search (duckduckgo.com/html). Real results, no API key.

    Last-resort adapter: the HTML endpoint is rate-limited and can change shape,
    so it is not the default. It fails closed like every other adapter -- but a 429
    means "come back later", not "this query has no answer", so a retryable failure is
    retried with exponential backoff before the run is allowed to die.
    """

    # Definitive failures (400, 404) mean the request is wrong; retrying burns time and
    # hides the bug. Everything else listed here is the backend asking for a retry, or
    # the shape a bot wall takes (403) on a keyless endpoint.
    RETRYABLE_STATUS = frozenset({403, 408, 425, 429, 500, 502, 503, 504})

    def __init__(
        self,
        opener=None,
        timeout: float = 20.0,
        endpoint: str = "https://html.duckduckgo.com/html/",
        max_attempts: int = 3,
        backoff: float = 0.5,
        max_backoff: float = 5.0,
        sleep=time.sleep,
    ):
        self.endpoint = endpoint
        self.timeout = timeout
        self._opener = opener
        self.max_attempts = max(1, int(max_attempts))
        self.backoff = max(0.0, float(backoff))
        self.max_backoff = max(self.backoff, float(max_backoff))
        self._sleep = sleep

    def search(self, query: str, top_k: int = 5) -> list[Source]:
        body = urllib.parse.urlencode({"q": query}).encode()
        req = urllib.request.Request(
            self.endpoint,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "storm-panel/0.5"},
            method="POST",
        )
        delay = self.backoff
        last = "search failed"
        for attempt in range(1, self.max_attempts + 1):
            try:
                html = self._fetch(req)
                results = self._parse(html, top_k)
                if results:
                    return results
                # A rate-limited or challenge page parses to nothing; an honest
                # no-result page reads the same, so retry and let the budget decide.
                last = f"search returned no usable results for: {query}"
                retryable = True
            except _RetryableSearch as exc:
                last = exc.message
                retryable = exc.retryable
            if not retryable or attempt == self.max_attempts:
                break
            self._sleep(delay)
            delay = min(delay * 2, self.max_backoff)
        raise RetrievalError(last)

    def _fetch(self, req) -> str:
        opener = self._opener or urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = f": {exc.msg}" if exc.msg else ""
            raise _RetryableSearch(
                f"search HTTP {exc.code} from duckduckgo{detail}",
                retryable=exc.code in self.RETRYABLE_STATUS,
            ) from None
        except urllib.error.URLError as exc:
            raise _RetryableSearch(redact(f"search unreachable: {exc.reason}")) from None

    def _parse(self, html: str, top_k: int) -> list[Source]:
        results = []
        pattern = re.compile(
            r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S
        )
        snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', html, re.S)
        for i, (href, title) in enumerate(pattern.findall(html)):
            url = self._unwrap(href)
            if not url:
                continue
            results.append(
                Source(
                    title=re.sub(r"<[^>]+>", "", title).strip() or url,
                    url=url,
                    snippet=re.sub(r"<[^>]+>", "", snippets[i]).strip() if i < len(snippets) else "",
                )
            )
            if len(results) >= top_k:
                break
        return results

    @staticmethod
    def _unwrap(href: str) -> str:
        href = href.strip()
        if href.startswith("//"):
            href = "https:" + href
        if "duckduckgo.com/l/" in href:
            query = urllib.parse.urlsplit(href).query
            target = urllib.parse.parse_qs(query).get("uddg")
            if target:
                return target[0]
            return ""
        return href if href.startswith("http") else ""


def make_retriever(
    provider: str | None = None,
    url: str | None = None,
    api_key: str | None = None,
    cache_dir=None,
    ttl_seconds: int = 86400,
    use_env: bool = True,
) -> Retriever | None:
    """Build the configured retriever, or None when retrieval is off.

    ``use_env=False`` ignores process environment variables; the Hermes plugin
    path supplies profile-scoped settings only.
    """
    provider = (provider or (os.environ.get("STORM_SEARCH_PROVIDER") if use_env else "") or "none").lower()
    if provider in {"", "none", "off"}:
        return None
    if provider not in {"searx", "brave", "generic", "ddg"}:
        raise RetrievalError(f"unknown search provider {provider!r} (searx|brave|ddg)")
    api_key = api_key if api_key is not None else (os.environ.get("STORM_SEARCH_API_KEY", "") if use_env else "")
    if provider == "ddg":
        inner = DuckDuckGoRetriever()
    else:
        url = url or (os.environ.get("STORM_SEARCH_URL") if use_env else None)
        if not url:
            raise RetrievalError("retrieval is on but STORM_SEARCH_URL is not set")
        inner = HttpSearchRetriever(url, provider="brave" if provider == "brave" else "searx", api_key=api_key)
    if cache_dir in {None, ""}:
        cache_dir = os.environ.get("STORM_CACHE_DIR", ".storm-cache") if use_env else ".storm-cache"
    if str(cache_dir).lower() in {"none", "off"}:
        return inner
    return CachedRetriever(inner, cache_dir=cache_dir, ttl_seconds=ttl_seconds)
