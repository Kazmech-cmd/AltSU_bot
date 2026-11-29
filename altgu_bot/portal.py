"""Работа с личным кабинетом: вход и получение HTML-страниц.

Сначала пробуем быстрый прямой HTTP-вход через httpx (без запуска тяжёлого Chrome).
Если портал требует JS или HTTP-вход не прошёл, клиент откатывается на облегчённый
Selenium. Дальше страницы по умолчанию берутся обычным HTTP-запросом с cookie.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

import httpx
from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from .sessions import Cookies

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
LOGIN_FIELD = "auth_user_name"
PASSWORD_FIELD = "auth_user_pass"
LOGOUT_ICON = 'img-icon[data-action="logout"]'
ALLOWED_COOKIE_KEYS = {"name", "value", "domain", "path", "expiry", "secure", "httpOnly", "sameSite"}


class PortalError(Exception):
    """Базовая ошибка работы с личным кабинетом."""


class LoginFailed(PortalError):
    """Неверный логин/пароль (или портал не показал страницу после входа)."""


class SessionExpired(PortalError):
    """Cookie больше не действуют — портал просит войти заново."""


class PortalUnavailable(PortalError):
    """Портал или браузер недоступны."""


@dataclass(frozen=True)
class Page:
    path: str
    marker_css: str  # селектор таблицы, по которому понимаем, что страница загрузилась


PLAN_PAGE = Page("/student/plan/", "table.decanat-student-plan")
MESSAGES_PAGE = Page("/messages/?limit=100", "table.list_table")
TIMETABLE_PAGE = Page("/timetable/", "table.timetable-week")
CERT_PAGE = Page("/student/cert/", "div.cert-form")
ORDERS_PAGE = Page("/student/orders/", "div.decanat-orders")
NEW_MESSAGE_PAGE = Page("/messages/?action=new", "form")


def looks_like_login_page(html: str) -> bool:
    return f'name="{LOGIN_FIELD}"' in html or f"name='{LOGIN_FIELD}'" in html


def has_marker(html: str, css: str) -> bool:
    return BeautifulSoup(html, "lxml").select_one(css) is not None


class PortalClient:

    async def fetch_path(self, path: str, cookies: Cookies) -> str:
        """Загружает произвольный относительный путь (например, конкретное письмо)."""
        if not path.startswith("/"):
            path = "/" + path
        return await self.fetch(Page(path, "body"), cookies)

    async def post_ajax(
        self,
        payload: dict[str, str],
        cookies: Cookies,
        binary: bool = False,
        referer: str = "/student/cert/",
        as_text: bool = False,
    ) -> bytes | dict | str:
        """Отправляет POST /ajax/ с cookie пользователя."""
        jar = httpx.Cookies()
        for c in cookies:
            jar.set(c["name"], c["value"], domain=c.get("domain", ""), path=c.get("path", "/"))
        headers = {
            "User-Agent": USER_AGENT,
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{self._base}{referer}",
        }
        async with httpx.AsyncClient(
            base_url=self._base,
            cookies=jar,
            headers=headers,
            timeout=self._http_timeout,
            follow_redirects=True,
        ) as client:
            resp = await client.post("/ajax/", data=payload)
            resp.raise_for_status()
            if binary:
                return resp.content
            if looks_like_login_page(resp.text):
                raise SessionExpired("Сессия истекла")
            if as_text:
                return resp.text
            return resp.json()

    async def search_users(self, query: str, cookies: Cookies) -> list[dict[str, str]]:
        """Ищет пользователей ЛК АлтГУ через /users/index_select_popup.php с параметром person_fio."""
        jar = httpx.Cookies()
        for c in cookies:
            jar.set(c["name"], c["value"], domain=c.get("domain", ""), path=c.get("path", "/"))
        headers = {"User-Agent": USER_AGENT, "Referer": f"{self._base}/messages/?action=new"}
        params = {
            "jscomponent": "users_messages",
            "jscript": "select_users",
            "jsfunction": "setUsers",
            "category": "all",
            "person_fio": query,
        }
        async with httpx.AsyncClient(
            base_url=self._base,
            cookies=jar,
            headers=headers,
            timeout=self._http_timeout,
            follow_redirects=True,
        ) as client:
            resp = await client.get("/users/index_select_popup.php", params=params)
            resp.raise_for_status()
            if looks_like_login_page(resp.text):
                raise SessionExpired("Сессия истекла")

            soup = BeautifulSoup(resp.text, "lxml")
            users: list[dict[str, str]] = []
            seen: set[str] = set()

            for row in soup.select(".dialog_popup_list table tr, table.list_table tr"):
                cb = row.select_one("input[type='checkbox'][value]")
                if not cb:
                    continue
                uid = (cb.get("value") or "").strip()
                if not uid or not uid.isdigit() or uid in seen:
                    continue

                cells = [
                    " ".join(td.get_text(" ", strip=True).split())
                    for td in row.find_all("td")
                ]
                parts = [c for c in cells if c and not c.isdigit()]
                label = " · ".join(parts) if parts else f"ID {uid}"

                seen.add(uid)
                users.append({"id": uid, "name": label[:130]})

            return users[:25]

    async def send_message(self, user_id_to: str, subject: str, body: str, cookies: Cookies, reply_to: str = "") -> None:
        """Отправляет сообщение на /messages/?action=add."""
        html = await self.fetch(NEW_MESSAGE_PAGE, cookies)
        soup = BeautifulSoup(html, "lxml")
        id_from_node = soup.select_one("input[name='id_user_from']")
        id_user_from = id_from_node["value"] if id_from_node and id_from_node.get("value") else ""

        payload = {
            "id_message": "",
            "from_status": "1",
            "id_thread": "",
            "id_origin_message": "",
            "id_reply_to": reply_to,
            "id_user_from": id_user_from,
            "ids_users_to": user_id_to,
            "title": subject,
            "message_text": body,
        }
        jar = httpx.Cookies()
        for c in cookies:
            jar.set(c["name"], c["value"], domain=c.get("domain", ""), path=c.get("path", "/"))
        async with httpx.AsyncClient(
            base_url=self._base,
            cookies=jar,
            headers={"User-Agent": USER_AGENT, "Referer": f"{self._base}/messages/?action=new"},
            timeout=self._http_timeout,
            follow_redirects=True,
        ) as client:
            resp = await client.post("/messages/?action=add", data=payload)
            resp.raise_for_status()
            if looks_like_login_page(resp.text):
                raise SessionExpired("Сессия истекла")

    def __init__(self, base_url: str, fetch_mode: str = "auto", max_browsers: int = 2,
                 page_timeout: int = 20, http_timeout: int = 15) -> None:
        self._base = base_url.rstrip("/")
        self._mode = fetch_mode
        self._slots = asyncio.Semaphore(max_browsers)  # ограничиваем число одновременных Chrome
        self._page_timeout = page_timeout
        self._http_timeout = http_timeout

    # ---------- публичный API ----------

    async def login(self, login: str, password: str) -> Cookies:
        try:
            return await self._login_http(login, password)
        except LoginFailed:
            raise
        except Exception as exc:
            logger.info("HTTP-вход не сработал (%s), пробую через браузер", type(exc).__name__)

        async with self._slots:
            return await asyncio.to_thread(self._login_sync, login, password)

    async def fetch(self, page: Page, cookies: Cookies) -> str:
        if self._mode in ("auto", "http"):
            try:
                html = await self._fetch_http(page, cookies)
            except httpx.HTTPError as exc:
                logger.warning("HTTP-запрос к %s не удался: %s", page.path, exc)
                if self._mode == "http":
                    raise PortalUnavailable("Портал не отвечает") from exc
            else:
                if looks_like_login_page(html):
                    raise SessionExpired("Сессия истекла")
                if self._mode == "http" or has_marker(html, page.marker_css):
                    return html
                logger.info("На %s нет таблицы в HTTP-ответе, пробую браузер", page.path)

        async with self._slots:
            html = await asyncio.to_thread(self._fetch_browser_sync, page, cookies)
        if looks_like_login_page(html):
            raise SessionExpired("Сессия истекла")
        return html

    # ---------- HTTP ----------

    async def _login_http(self, login: str, password: str) -> Cookies:
        jar = httpx.Cookies()
        headers = {"User-Agent": USER_AGENT, "Referer": f"{self._base}/"}
        async with httpx.AsyncClient(
            base_url=self._base,
            cookies=jar,
            headers=headers,
            timeout=self._http_timeout,
            follow_redirects=True,
        ) as client:
            get_resp = await client.get("/")
            get_resp.raise_for_status()
            soup = BeautifulSoup(get_resp.text, "lxml")

            form = soup.find("form")
            payload: dict[str, str] = {}
            action = "/"
            if form:
                if form.get("action"):
                    action = form["action"]
                for inp in form.find_all("input"):
                    name = inp.get("name")
                    if name and inp.get("type") not in ("submit", "button", "image", "reset"):
                        payload[name] = inp.get("value", "")

            payload[LOGIN_FIELD] = login
            payload[PASSWORD_FIELD] = password

            post_resp = await client.post(action, data=payload)
            post_resp.raise_for_status()

            if LOGOUT_ICON not in post_resp.text and 'data-action="logout"' not in post_resp.text:
                if looks_like_login_page(post_resp.text):
                    raise LoginFailed("Неверный логин или пароль")
                raise PortalUnavailable("Не удалось подтвердить вход по HTTP")

            return [
                {
                    "name": c.name,
                    "value": c.value,
                    "domain": c.domain or "lk.asu.ru",
                    "path": c.path or "/",
                }
                for c in client.cookies.jar
            ]

    async def _fetch_http(self, page: Page, cookies: Cookies) -> str:
        jar = httpx.Cookies()
        for c in cookies:
            jar.set(c["name"], c["value"], domain=c.get("domain", ""), path=c.get("path", "/"))
        async with httpx.AsyncClient(
            base_url=self._base, cookies=jar, headers={"User-Agent": USER_AGENT},
            timeout=self._http_timeout, follow_redirects=True,
        ) as client:
            response = await client.get(page.path)
            response.raise_for_status()
            return response.text

    # ---------- Selenium (выполняется в потоке) ----------

    @staticmethod
    def _new_driver() -> webdriver.Chrome:
        options = Options()
        for arg in (
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--blink-settings=imagesEnabled=false",
            "--disable-extensions",
        ):
            options.add_argument(arg)
        options.page_load_strategy = "eager"
        driver = webdriver.Chrome(options=options)
        driver.set_page_load_timeout(20)
        return driver

    def _login_sync(self, login: str, password: str) -> Cookies:
        driver = None
        try:
            driver = self._new_driver()
            driver.get(self._base)
            WebDriverWait(driver, self._page_timeout).until(
                EC.presence_of_element_located((By.NAME, LOGIN_FIELD))
            )
            driver.find_element(By.NAME, LOGIN_FIELD).send_keys(login)
            driver.find_element(By.NAME, PASSWORD_FIELD).send_keys(password)
            driver.find_element(By.CSS_SELECTOR, "input[type='submit']").click()
            try:
                WebDriverWait(driver, 10).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, LOGOUT_ICON))
                )
            except TimeoutException as exc:
                raise LoginFailed("После отправки формы кнопка выхода не появилась") from exc
            return driver.get_cookies()
        except WebDriverException as exc:
            # логин и пароль в логи не пишем
            logger.error("Браузер или портал недоступны при входе: %s", type(exc).__name__)
            raise PortalUnavailable("Не удалось открыть личный кабинет") from exc
        finally:
            if driver is not None:
                driver.quit()

    def _fetch_browser_sync(self, page: Page, cookies: Cookies) -> str:
        driver = None
        try:
            driver = self._new_driver()
            driver.get(self._base)  # нужен домен, чтобы добавить cookie
            for cookie in cookies:
                try:
                    driver.add_cookie({k: v for k, v in cookie.items() if k in ALLOWED_COOKIE_KEYS})
                except WebDriverException:
                    continue
            driver.get(self._base + page.path)
            try:  # ждём таблицу, а не спим фиксированные 3 секунды
                WebDriverWait(driver, self._page_timeout).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, page.marker_css))
                )
            except TimeoutException:
                pass  # вернём что есть: парсер сообщит, что данных нет
            return driver.page_source
        except WebDriverException as exc:
            logger.error("Браузер не смог открыть %s: %s", page.path, type(exc).__name__)
            raise PortalUnavailable("Не удалось загрузить страницу") from exc
        finally:
            if driver is not None:
                driver.quit()