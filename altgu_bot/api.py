"""REST API для Telegram Mini App."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import datetime
from math import ceil
from pathlib import Path
from typing import TypeVar
from urllib.parse import parse_qsl, quote
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from openai import OpenAIError
from pydantic import BaseModel

from .formatters import timetable_to_text
from .handlers import App, MAX_QUESTION_LEN
from .parsers import (
    extract_next_week_id,
    parse_active_profile_groups,
    parse_certs,
    parse_message_detail,
    parse_messages,
    parse_orders,
    parse_study_plan,
    parse_timetable_week,
)
from .portal import (
    CERT_PAGE,
    MESSAGES_PAGE,
    ORDERS_PAGE,
    PLAN_PAGE,
    PROFILE_PAGE,
    TIMETABLE_PAGE,
    LoginFailed,
    PortalUnavailable,
    SessionExpired,
)
from .sessions import Cookies

logger = logging.getLogger(__name__)
WEBAPP_DIR = Path(__file__).resolve().parent.parent / "webapp"
T = TypeVar("T")


class LoginBody(BaseModel):
    login: str
    password: str


class AskBody(BaseModel):
    question: str


class SendMessageBody(BaseModel):
    recipient_id: str
    subject: str
    body: str
    reply_to: str = ""


class CertRequestBody(BaseModel):
    cert_form_id: str
    student_id: str
    group_id: str
    cert_type: str
    params: dict[str, str] = {}


class CertCancelBody(BaseModel):
    cert_id: str


def create_api(app_state: App) -> FastAPI:
    api = FastAPI(title="AltSU Mini App API")

    def get_telegram_user_id(authorization: str = Header(default="")) -> int:
        if not authorization:
            raise HTTPException(status_code=401, detail="Отсутствует заголовок Authorization")
        parsed = dict(parse_qsl(authorization, keep_blank_values=True))
        received_hash = parsed.pop("hash", None)
        if not received_hash:
            raise HTTPException(status_code=401, detail="Некорректный initData")

        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret_key = hmac.new(
            b"WebAppData",
            app_state.settings.bot_token.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        calculated_hash = hmac.new(
            secret_key,
            data_check_string.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        if not hmac.compare_digest(calculated_hash, received_hash):
            raise HTTPException(status_code=403, detail="Ошибка проверки подписи Telegram")

        try:
            user = json.loads(parsed.get("user", "{}"))
            return int(user["id"])
        except (KeyError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=401, detail="Не удалось определить пользователя") from exc

    def require_cookies(user_id: int = Depends(get_telegram_user_id)):
        cookies = app_state.sessions.get(user_id)
        if cookies is None:
            raise HTTPException(status_code=401, detail="Сессия не найдена или истекла")
        return user_id, cookies

    async def _run_with_relogin(user_id: int, cookies: Cookies, action: Callable[[Cookies], Awaitable[T]]) -> T:
        """Выполняет запрос к порталу; если cookie протухли, пробует прозрачно перелогиниться."""
        try:
            return await action(cookies)
        except SessionExpired as exc:
            creds = app_state.sessions.get_credentials(user_id)
            if not creds:
                app_state.sessions.drop(user_id)
                raise HTTPException(status_code=401, detail="Сессия истекла") from exc
            try:
                logger.info("Авто-обновление сессии ЛК для user_id=%s", user_id)
                new_cookies = await app_state.portal.login(creds[0], creds[1])
                app_state.sessions.set(user_id, new_cookies)
                return await action(new_cookies)
            except LoginFailed as login_exc:
                app_state.sessions.drop(user_id)
                raise HTTPException(status_code=401, detail="Пароль от ЛК изменился, войдите заново") from login_exc
            except PortalUnavailable as portal_exc:
                raise HTTPException(status_code=503, detail="Портал недоступен") from portal_exc
            except SessionExpired as retry_exc:
                app_state.sessions.drop(user_id)
                raise HTTPException(status_code=401, detail="Сессия истекла") from retry_exc

    async def _fetch_two_weeks(cookies: Cookies):
        html_curr = await app_state.portal.fetch(TIMETABLE_PAGE, cookies)
        tt_curr, current_groups = parse_timetable_week(html_curr)
        tt_next = {}
        next_groups = {}
        next_week_id = extract_next_week_id(html_curr)
        if next_week_id:
            try:
                html_next = await app_state.portal.post_ajax(
                    {"component": "profiles_timetable", "controller": "widget_week", "week": next_week_id},
                    cookies,
                    referer="/timetable/",
                    as_text=True,
                )
                tt_next, next_groups = parse_timetable_week(str(html_next), current_groups)
            except Exception as exc:
                logger.warning("Не удалось загрузить следующую неделю: %s", exc)
        groups = {name: int(group_id) for group_id, name in current_groups.items()}
        for group_id, name in next_groups.items():
            groups.setdefault(name, int(group_id))
        return tt_curr or {}, tt_next or {}, groups

    async def _fetch_timetable(cookies: Cookies):
        tt_curr, tt_next, groups = await _fetch_two_weeks(cookies)
        own_group = None
        if len(groups) > 1:
            try:
                profile = await app_state.portal.fetch(PROFILE_PAGE, cookies)
            except (PortalUnavailable, SessionExpired):
                logger.warning("Не удалось загрузить профиль для определения учебной группы")
            else:
                active_groups = parse_active_profile_groups(profile)
                if len(active_groups) == 1:
                    active = next(iter(active_groups)).casefold()
                    matches = [name for name in groups if " ".join(name.split()).casefold() == active]
                    if len(matches) == 1:
                        own_group = matches[0]
        return tt_curr, tt_next, groups, own_group

    @api.get("/api/me")
    async def api_me(user_id: int = Depends(get_telegram_user_id)):
        return {
            "authenticated": app_state.sessions.get(user_id) is not None,
            "ai_enabled": app_state.assistant.enabled,
        }

    @api.post("/api/login")
    async def api_login(body: LoginBody, user_id: int = Depends(get_telegram_user_id)):
        if not app_state.throttle.allowed(user_id):
            minutes = ceil(app_state.throttle.retry_after(user_id) / 60)
            raise HTTPException(status_code=429, detail=f"Слишком много попыток. Повторите через {minutes} мин.")
        login = body.login.strip()
        if not login or not body.password:
            raise HTTPException(status_code=400, detail="Введите логин и пароль")
        try:
            cookies = await app_state.portal.login(login, body.password)
        except LoginFailed as exc:
            app_state.throttle.register_failure(user_id)
            raise HTTPException(status_code=401, detail="Неверный логин или пароль") from exc
        except PortalUnavailable as exc:
            raise HTTPException(status_code=503, detail="Личный кабинет АлтГУ временно недоступен") from exc

        app_state.throttle.reset(user_id)
        app_state.sessions.set(user_id, cookies, login=login, password=body.password)
        app_state.plans.drop(user_id)
        return {"status": "ok"}

    @api.post("/api/logout")
    async def api_logout(user_id: int = Depends(get_telegram_user_id)):
        app_state.sessions.drop(user_id)
        app_state.plans.drop(user_id)
        return {"status": "ok"}

    @api.get("/api/timetable")
    async def api_timetable(auth=Depends(require_cookies)):
        user_id, cookies = auth
        try:
            tt_curr, tt_next, groups, own_group = await _run_with_relogin(user_id, cookies, _fetch_timetable)
        except PortalUnavailable as exc:
            raise HTTPException(status_code=503, detail="Портал недоступен") from exc

        return {
            "groups": [{"name": name, "color_index": index} for name, index in groups.items()],
            "own_group": own_group,
            "current": {
                day: [asdict(lesson) for lesson in lessons if lesson.text]
                for day, lessons in tt_curr.items()
            },
            "next": {
                day: [asdict(lesson) for lesson in lessons if lesson.text]
                for day, lessons in tt_next.items()
            },
        }

    @api.get("/api/plan")
    async def api_plan(auth=Depends(require_cookies)):
        user_id, cookies = auth
        plan = app_state.plans.get(user_id)
        if plan is None:
            try:
                html = await _run_with_relogin(
                    user_id, cookies, lambda c: app_state.portal.fetch(PLAN_PAGE, c)
                )
            except PortalUnavailable as exc:
                raise HTTPException(status_code=503, detail="Портал недоступен") from exc

            plan = parse_study_plan(html)
            if plan is None:
                return {"current_course": None, "courses": {}}
            app_state.plans.set(user_id, plan)

        today = datetime.now(ZoneInfo(app_state.settings.timezone)).date()
        return {
            "current_course": plan.current_course(today),
            "courses": {str(num): asdict(course) for num, course in sorted(plan.courses.items())},
        }

    @api.get("/api/messages")
    async def api_messages(auth=Depends(require_cookies)):
        user_id, cookies = auth
        try:
            html = await _run_with_relogin(
                user_id, cookies, lambda c: app_state.portal.fetch(MESSAGES_PAGE, c)
            )
        except PortalUnavailable as exc:
            raise HTTPException(status_code=503, detail="Портал недоступен") from exc

        return {"messages": [asdict(m) for m in parse_messages(html)[:30]]}

    @api.get("/api/messages/read")
    async def api_message_read(url: str, auth=Depends(require_cookies)):
        user_id, cookies = auth
        clean_url = url.lstrip("/")
        if not clean_url.startswith("messages") or ".." in clean_url:
            raise HTTPException(status_code=400, detail="Некорректная ссылка на сообщение")
        try:
            html = await _run_with_relogin(
                user_id, cookies, lambda c: app_state.portal.fetch_path("/" + clean_url, c)
            )
        except PortalUnavailable as exc:
            raise HTTPException(status_code=503, detail="Не удалось загрузить письмо") from exc
        return parse_message_detail(html)

    @api.get("/api/users/search")
    async def api_users_search(q: str, auth=Depends(require_cookies)):
        user_id, cookies = auth
        if len(q.strip()) < 2:
            return {"users": []}
        try:
            users = await _run_with_relogin(
                user_id, cookies, lambda c: app_state.portal.search_users(q.strip(), c)
            )
            return {"users": users}
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("Ошибка поиска пользователей: %s", exc)
            return {"users": []}

    @api.post("/api/messages/send")
    async def api_message_send(body: SendMessageBody, auth=Depends(require_cookies)):
        user_id, cookies = auth
        if not body.recipient_id.strip() or not body.body.strip():
            raise HTTPException(status_code=400, detail="Выберите получателя из поиска и введите текст")
        try:
            await _run_with_relogin(
                user_id,
                cookies,
                lambda c: app_state.portal.send_message(
                    body.recipient_id.strip(),
                    body.subject.strip() or "Без темы",
                    body.body.strip(),
                    c,
                    reply_to=body.reply_to.strip(),
                ),
            )
        except PortalUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"status": "ok"}

    @api.get("/api/certs")
    async def api_certs(auth=Depends(require_cookies)):
        user_id, cookies = auth
        try:
            html = await _run_with_relogin(
                user_id, cookies, lambda c: app_state.portal.fetch(CERT_PAGE, c)
            )
        except PortalUnavailable as exc:
            raise HTTPException(status_code=503, detail="Не удалось загрузить справки") from exc
        return parse_certs(html)

    @api.post("/api/certs/request")
    async def api_certs_request(body: CertRequestBody, auth=Depends(require_cookies)):
        user_id, cookies = auth
        payload = {
            "component": "decanat_students",
            "controller": "student_cert_action",
            "to[action]": "request",
            "to[cert_form_id]": body.cert_form_id,
            "to[student_id]": body.student_id,
            "to[group_id]": body.group_id,
            "to[cert_type]": body.cert_type,
        }
        for k, v in body.params.items():
            clean_key = k.replace("params[", "").rstrip("]")
            payload[f"to[params][{clean_key}]"] = v

        try:
            res = await _run_with_relogin(
                user_id, cookies, lambda c: app_state.portal.post_ajax(payload, c)
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail="Ошибка при заказе справки") from exc

        if isinstance(res, dict) and res.get("result") != "success":
            raise HTTPException(status_code=400, detail=res.get("message") or "Портал отклонил заявку")
        return res

    @api.post("/api/certs/cancel")
    async def api_certs_cancel(body: CertCancelBody, auth=Depends(require_cookies)):
        user_id, cookies = auth
        payload = {
            "component": "decanat_students",
            "controller": "student_cert_action",
            "to[action]": "cancel",
            "to[cert_id]": body.cert_id,
        }
        try:
            res = await _run_with_relogin(
                user_id, cookies, lambda c: app_state.portal.post_ajax(payload, c)
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail="Не удалось отменить справку") from exc
        return res

    @api.get("/api/certs/download/{cert_id}")
    async def api_certs_download(cert_id: str, filename: str = "cert.zip", auth=Depends(require_cookies)):
        user_id, cookies = auth
        payload = {
            "component": "decanat_students",
            "controller": "student_cert_action",
            "to[action]": "download",
            "to[cert_id]": cert_id,
        }
        try:
            blob = await _run_with_relogin(
                user_id, cookies, lambda c: app_state.portal.post_ajax(payload, c, binary=True)
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail="Не удалось скачать файл справки") from exc

        if not blob:
            raise HTTPException(status_code=404, detail="Файл справки недоступен")
        safe_name = quote(filename)
        return Response(
            content=blob,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{safe_name}"},
        )

    @api.get("/api/orders")
    async def api_orders(auth=Depends(require_cookies)):
        user_id, cookies = auth
        try:
            html = await _run_with_relogin(
                user_id, cookies, lambda c: app_state.portal.fetch(ORDERS_PAGE, c)
            )
        except PortalUnavailable as exc:
            raise HTTPException(status_code=503, detail="Не удалось загрузить приказы") from exc
        return parse_orders(html)

    @api.post("/api/ask")
    async def api_ask(body: AskBody, auth=Depends(require_cookies)):
        user_id, cookies = auth
        if not app_state.assistant.enabled:
            raise HTTPException(status_code=400, detail="ИИ-помощник не настроен на сервере")
        question = body.question.strip()
        if not question:
            raise HTTPException(status_code=400, detail="Введите вопрос")
        if len(question) > MAX_QUESTION_LEN:
            raise HTTPException(status_code=400, detail=f"Вопрос длиннее {MAX_QUESTION_LEN} символов")

        try:
            tt_curr, tt_next, _ = await _run_with_relogin(user_id, cookies, _fetch_two_weeks)
        except PortalUnavailable as exc:
            raise HTTPException(status_code=503, detail="Портал недоступен") from exc

        combined = "ТЕКУЩАЯ НЕДЕЛЯ:\n" + timetable_to_text(tt_curr)
        if tt_next:
            combined += "\n\nСЛЕДУЮЩАЯ НЕДЕЛЯ:\n" + timetable_to_text(tt_next)

        try:
            answer = await app_state.assistant.answer(question, combined)
        except OpenAIError as exc:
            logger.warning("Ошибка ИИ: %s", exc)
            raise HTTPException(status_code=502, detail="ИИ-сервис временно не отвечает") from exc
        return {"answer": answer}

    if WEBAPP_DIR.exists():
        api.mount("/", StaticFiles(directory=str(WEBAPP_DIR), html=True), name="webapp")

    return api
