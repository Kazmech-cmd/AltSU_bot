"""Хранение сессий и защита входа от перебора пароля."""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Any, Generic, TypeVar

import httpx
from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)
Cookies = list[dict[str, Any]]
T = TypeVar("T")


class TTLStore(Generic[T]):
    """Значения по id пользователя в памяти, с ограниченным временем жизни."""

    def __init__(self, ttl: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = ttl
        self._clock = clock
        self._items: dict[int, tuple[float, T]] = {}

    def set(self, user_id: int, value: T) -> None:
        self._items[user_id] = (self._clock() + self._ttl, value)

    def get(self, user_id: int) -> T | None:
        item = self._items.get(user_id)
        if item is None:
            return None
        expires_at, value = item
        if self._clock() >= expires_at:
            del self._items[user_id]
            return None
        return value

    def drop(self, user_id: int) -> None:
        self._items.pop(user_id, None)


class SessionStore:
    """Постоянное хранилище сессий в Upstash Redis с шифрованием и фолбэком в память."""

    def __init__(
        self,
        ttl: int,
        upstash_url: str | None = None,
        upstash_token: str | None = None,
        fernet_key: bytes | None = None,
    ) -> None:
        self._ttl = ttl
        self._url = upstash_url
        self._token = upstash_token
        self._fernet = Fernet(fernet_key) if fernet_key else None
        self._mem: dict[int, dict[str, Any]] = {}

    @property
    def persistent(self) -> bool:
        return bool(self._url and self._token)

    def _key(self, user_id: int) -> str:
        return f"altgu:session:{user_id}"

    def _encrypt(self, text: str) -> str:
        if not self._fernet:
            return text
        return self._fernet.encrypt(text.encode("utf-8")).decode("utf-8")

    def _decrypt(self, token: str) -> str | None:
        if not self._fernet:
            return token
        try:
            return self._fernet.decrypt(token.encode("utf-8")).decode("utf-8")
        except InvalidToken:
            return None

    def _redis_cmd(self, cmd: list[Any]) -> Any:
        if not self.persistent:
            return None
        try:
            resp = httpx.post(
                self._url,
                headers={"Authorization": f"Bearer {self._token}"},
                json=cmd,
                timeout=6.0,
            )
            resp.raise_for_status()
            return resp.json().get("result")
        except Exception as exc:
            logger.warning("Ошибка обращения к Upstash Redis: %s", exc)
            return None

    def _load_record(self, user_id: int) -> dict[str, Any] | None:
        if user_id in self._mem:
            return self._mem[user_id]
        raw = self._redis_cmd(["GET", self._key(user_id)])
        if not raw:
            return None
        try:
            record = json.loads(raw)
            self._mem[user_id] = record
            return record
        except Exception:
            return None

    def set(self, user_id: int, cookies: Cookies, login: str | None = None, password: str | None = None) -> None:
        existing = self._load_record(user_id) or {}
        record: dict[str, Any] = {
            "cookies": cookies,
            "login": login if login is not None else existing.get("login"),
            "password": self._encrypt(password) if password is not None else existing.get("password"),
        }
        self._mem[user_id] = record
        if self.persistent:
            self._redis_cmd(["SET", self._key(user_id), json.dumps(record, ensure_ascii=False), "EX", self._ttl])

    def get(self, user_id: int) -> Cookies | None:
        record = self._load_record(user_id)
        return record.get("cookies") if record else None

    def get_credentials(self, user_id: int) -> tuple[str, str] | None:
        record = self._load_record(user_id)
        if not record:
            return None
        login = record.get("login")
        enc_pass = record.get("password")
        if not login or not enc_pass:
            return None
        password = self._decrypt(enc_pass)
        if not password:
            return None
        return login, password

    def drop(self, user_id: int) -> None:
        self._mem.pop(user_id, None)
        if self.persistent:
            self._redis_cmd(["DEL", self._key(user_id)])


class LoginThrottle:
    """Не даёт пробовать пароль бесконечно: не более `max_attempts` ошибок за `window` секунд."""

    def __init__(self, max_attempts: int, window: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._max = max_attempts
        self._window = window
        self._clock = clock
        self._failures: dict[int, list[float]] = {}

    def _recent(self, user_id: int) -> list[float]:
        now = self._clock()
        recent = [t for t in self._failures.get(user_id, []) if now - t < self._window]
        if recent:
            self._failures[user_id] = recent
        else:
            self._failures.pop(user_id, None)
        return recent

    def allowed(self, user_id: int) -> bool:
        return len(self._recent(user_id)) < self._max

    def register_failure(self, user_id: int) -> None:
        self._recent(user_id)
        self._failures.setdefault(user_id, []).append(self._clock())

    def reset(self, user_id: int) -> None:
        self._failures.pop(user_id, None)

    def retry_after(self, user_id: int) -> int:
        recent = self._recent(user_id)
        if len(recent) < self._max:
            return 0
        return max(0, int(recent[0] + self._window - self._clock()) + 1)