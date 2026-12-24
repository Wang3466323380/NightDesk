import time
import unicodedata
from collections import deque
from pathlib import Path
from typing import Callable, Deque, Dict, List, Optional, Tuple


class TokenBucket:
    def __init__(self, rate: float, capacity: float, now_fn: Callable[[], float] = time.time):
        self.rate = rate
        self.capacity = capacity
        self.tokens = capacity
        self.now_fn = now_fn
        self.updated_at = now_fn()

    def consume(self, amount: float = 1.0) -> Tuple[bool, float]:
        now = self.now_fn()
        elapsed = max(0.0, now - self.updated_at)
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
        self.updated_at = now
        if self.tokens >= amount:
            self.tokens -= amount
            return True, 0.0
        needed = amount - self.tokens
        retry_after = needed / self.rate if self.rate > 0 else 1.0
        return False, round(max(0.05, retry_after), 2)


class RateLimiterStore:
    """In-memory rate limiter with periodic stale-entry cleanup.

    Designed for a single-worker server supporting shared campus NAT IPs:
    authenticated actions are primarily keyed by user_id, while unauthenticated
    actions (register/login) combine IP and account with gentle progressive backoff.
    """

    def __init__(self, now_fn: Callable[[], float] = time.time):
        self.now_fn = now_fn
        self._windows: Dict[str, Deque[float]] = {}
        self._buckets: Dict[str, TokenBucket] = {}
        self._backoff: Dict[str, Tuple[int, float]] = {}  # key -> (fail_count, unlock_ts)
        self._recent_text: Dict[str, Tuple[str, float]] = {}  # user_key -> (normalized_text, ts)
        self._last_cleanup = now_fn()

    def _maybe_cleanup(self) -> None:
        now = self.now_fn()
        if now - self._last_cleanup < 120:
            return
        self._last_cleanup = now
        stale_w = [k for k, q in self._windows.items() if not q or now - q[-1] > 7200]
        for k in stale_w:
            self._windows.pop(k, None)
        stale_b = [k for k, b in self._buckets.items() if now - b.updated_at > 600]
        for k in stale_b:
            self._buckets.pop(k, None)
        stale_bo = [k for k, (_, until) in self._backoff.items() if now - until > 1800]
        for k in stale_bo:
            self._backoff.pop(k, None)
        stale_rt = [k for k, (_, ts) in self._recent_text.items() if now - ts > 60]
        for k in stale_rt:
            self._recent_text.pop(k, None)

    def check_sliding_window(self, key: str, limit: int, window_sec: float) -> Tuple[bool, float]:
        self._maybe_cleanup()
        now = self.now_fn()
        q = self._windows.setdefault(key, deque())
        cutoff = now - window_sec
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= limit:
            retry_after = max(0.1, window_sec - (now - q[0]))
            return False, round(retry_after, 2)
        q.append(now)
        return True, 0.0

    def check_token_bucket(self, key: str, rate: float, capacity: float, amount: float = 1.0) -> Tuple[bool, float]:
        self._maybe_cleanup()
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = TokenBucket(rate=rate, capacity=capacity, now_fn=self.now_fn)
            self._buckets[key] = bucket
        return bucket.consume(amount)

    def check_backoff(self, key: str) -> Tuple[bool, float]:
        self._maybe_cleanup()
        now = self.now_fn()
        entry = self._backoff.get(key)
        if not entry:
            return True, 0.0
        _, unlock_ts = entry
        if now < unlock_ts:
            return False, round(unlock_ts - now, 1)
        return True, 0.0

    def record_failure(self, key: str, base_sec: float = 2.0, max_sec: float = 120.0) -> float:
        now = self.now_fn()
        count, _ = self._backoff.get(key, (0, 0.0))
        count += 1
        delay = min(max_sec, base_sec * (2 ** min(count - 1, 6))) if count >= 3 else 0.0
        self._backoff[key] = (count, now + delay)
        return round(delay, 1)

    def reset_failures(self, key: str) -> None:
        self._backoff.pop(key, None)

    def check_duplicate_text(self, key: str, text: str, window_sec: float = 10.0) -> bool:
        """Returns True if allowed (not duplicate), False if duplicate within window."""
        self._maybe_cleanup()
        now = self.now_fn()
        norm = normalize_text(text)
        prev = self._recent_text.get(key)
        if prev and prev[0] == norm and (now - prev[1]) < window_sec:
            return False
        self._recent_text[key] = (norm, now)
        return True


def normalize_text(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").lower()
    # Strip invisible zero-width characters & collapse spaces for moderation/dedup checks
    cleaned = "".join(ch for ch in s if not unicodedata.category(ch).startswith("C"))
    return " ".join(cleaned.split())


class WordFilter:
    DEFAULT_WORDS = [
        "代考", "枪手", "刷单兼职", "办假证", "赌博网站", "色情网站",
    ]

    def __init__(self, path: Optional[Path] = None):
        self.path = path
        self.words: List[str] = []
        self.reload()

    def reload(self) -> None:
        items = list(self.DEFAULT_WORDS)
        if self.path and self.path.exists():
            try:
                for line in self.path.read_text(encoding="utf-8").splitlines():
                    w = line.strip()
                    if w and not w.startswith("#"):
                        items.append(w)
            except Exception:
                pass
        self.words = [normalize_text(w) for w in items if normalize_text(w)]

    def contains_blocked(self, text: str) -> bool:
        norm = normalize_text(text)
        compact = norm.replace(" ", "")
        for w in self.words:
            if w in norm or w.replace(" ", "") in compact:
                return True
        return False
