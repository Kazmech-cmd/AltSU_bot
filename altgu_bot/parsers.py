"""Разбор HTML-страниц личного кабинета.

Все функции чистые: на вход HTML-строка, на выходе данные. Никакой сети и браузера —
поэтому их легко тестировать на сохранённых страницах.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from bs4 import BeautifulSoup, Tag


@dataclass(frozen=True)
class Subject:
    number: str
    code: str  # индекс дисциплины, например «Б1.О.01»
    title: str
    lecture_hours: str
    practice_hours: str
    lab_hours: str
    self_hours: str
    total_hours: str
    controls: tuple[str, ...] = ()  # виды контроля: у одной дисциплины их может быть несколько
    grades: tuple[str, ...] = ()
    dates: tuple[str, ...] = ()
    teachers: tuple[str, ...] = ()
    group: str = ""  # «Факультативные дисциплины», «Профильный модуль …» и т.п.


@dataclass(frozen=True)
class Semester:
    title: str  # «Семестр 3» или «Переаттестованные дисциплины»
    subjects: tuple[Subject, ...]


@dataclass(frozen=True)
class CoursePlan:
    course: int
    year: str  # учебный год, например «2026-2027»
    semesters: tuple[Semester, ...]
    total: int | None = None  # «Всего дисциплин с промежуточной аттестацией»
    passed: int | None = None  # «Сдано»


@dataclass(frozen=True)
class StudyPlan:
    """Учебный план целиком: на странице кабинета лежат сразу все курсы."""

    courses: dict[int, CoursePlan]
    selected_course: int | None = None  # курс, который кабинет показывает сам

    def current_course(self, today: date) -> int | None:
        """Текущий курс: выбранный на странице, иначе тот, чей учебный год сейчас идёт."""
        if self.selected_course in self.courses:
            return self.selected_course
        for number, course in sorted(self.courses.items()):
            if _year_contains(course.year, today):
                return number
        return max(self.courses) if self.courses else None


@dataclass(frozen=True)
class Message:
    subject: str
    recipient: str
    sender: str
    date: str
    url: str = ""


@dataclass(frozen=True)
class Lesson:
    number: str
    time: str
    text: str  # пустая строка — занятия нет


# день недели -> занятия по порядку
Timetable = dict[str, list[Lesson]]


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def _text(node: Tag) -> str:
    return node.get_text(" ", strip=True)


def _year_contains(year: str, today: date) -> bool:
    """Учебный год «2026-2027» идёт с 1 сентября 2026 по 31 августа 2027."""
    match = re.search(r"(\d{4})\D+(\d{4})", year)
    if not match:
        return False
    return date(int(match.group(1)), 9, 1) <= today <= date(int(match.group(2)), 8, 31)


def _divs(cell: Tag) -> tuple[str, ...]:
    return tuple(_text(div) for div in cell.find_all("div"))


def _teachers(cell: Tag) -> tuple[str, ...]:
    names = (_text(block.find("span")) for block in cell.select("div.t_gray") if block.find("span"))
    return tuple(name for name in names if name)


def _counter(block: Tag, selector: str) -> int | None:
    node = block.select_one(f"{selector} span:last-child")
    match = re.search(r"\d+", _text(node)) if node else None
    return int(match.group()) if match else None


def _parse_subject(cells: list[Tag], group: str) -> Subject:
    title_node = cells[2].select_one(".decanat-subject-title span") or cells[2]
    return Subject(
        number=_text(cells[0]),
        code=_text(cells[1]),
        title=_text(title_node),
        lecture_hours=_text(cells[3]),
        practice_hours=_text(cells[4]),
        lab_hours=_text(cells[5]),
        self_hours=_text(cells[6]),
        total_hours=_text(cells[7]),
        controls=_divs(cells[8]),
        grades=_divs(cells[9]),
        dates=_divs(cells[10]),
        teachers=_teachers(cells[11]),
        group=group,
    )


def _parse_course(number: int, block: Tag, table: Tag) -> CoursePlan:
    year_node = block.select_one(".toolbar_2 b")
    semesters: list[tuple[str, list[Subject]]] = []
    group = ""

    # Идём по строкам и «осиротевшим» ячейкам в порядке следования на странице.
    # Осиротевшая ячейка — это заголовок первого семестра: в вёрстке кабинета сломан тег <tbody
    # (нет закрывающей «>»), из-за чего строка с «Семестр N» теряет свой <tr>.
    for element in table.find_all(["tr", "td"]):
        heading = None
        if element.name == "td":
            if element.parent.name == "tr":
                continue
            heading = _text(element)
        else:
            cells = element.find_all("td", recursive=False)
            if len(cells) >= 12:
                if not semesters:
                    semesters.append(("", []))
                semesters[-1][1].append(_parse_subject(cells, group))
                continue
            if len(cells) == 1 and cells[0].get("colspan") == "12":
                heading = _text(cells[0])
        if not heading:
            continue
        if heading.startswith(("Семестр", "Переаттестованные")):
            semesters.append((heading, []))
            group = ""
        else:  # «Факультативные дисциплины», «Практикум …», «Профильный модуль …»
            group = heading

    return CoursePlan(
        course=number,
        year=_text(year_node) if year_node else "",
        semesters=tuple(Semester(title, tuple(subjects)) for title, subjects in semesters if subjects),
        total=_counter(block, ".decanat-summary_controls-total"),
        passed=_counter(block, ".decanat-summary_controls-passed"),
    )


def parse_study_plan(html: str) -> StudyPlan | None:
    """None — если на странице нет ни одного курса."""
    soup = _soup(html)
    courses: dict[int, CoursePlan] = {}
    for block in soup.select("div.tool-tab-semester"):
        match = re.search(r"tab-semester-(\d+)", block.get("data-tab", ""))
        table = block.find("table", class_="decanat-student-plan")
        if match and table is not None:
            number = int(match.group(1))
            courses[number] = _parse_course(number, block, table)
    if not courses:
        return None

    selected = soup.select_one(".decanat-student_plan-semesters .toolbar-tab.selected[data-plan-course]")
    selected_course = int(selected["data-plan-course"]) if selected and selected["data-plan-course"].isdigit() else None
    return StudyPlan(courses=courses, selected_course=selected_course)


def parse_messages(html: str) -> list[Message]:
    messages: list[Message] = []
    for row in _soup(html).select("table.list_table tr"):
        cells = row.find_all("td")
        if len(cells) < 6:
            continue
        divs = cells[3].find_all("div")
        recipient = _text(divs[-1]) if divs else _text(cells[3])

        url = ""
        link = cells[2].find("a")
        if link:
            href = (link.get("href") or "").strip()
            onclick = link.get("onclick") or ""
            m = re.search(r"['\"](/messages/\?[^'\"]+)['\"]", onclick)
            if m:
                url = m.group(1)
            elif href and href != "#":
                url = href

        messages.append(
            Message(
                subject=_text(cells[2]),
                recipient=recipient,
                sender=_text(cells[4]),
                date=_text(cells[5]),
                url=url,
            )
        )
    return messages


def parse_message_detail(html: str) -> dict[str, str]:
    """Разбирает страницу чтения письма /messages/?action=read&id=..."""
    soup = _soup(html)
    msg_box = soup.select_one("div.message-text")
    if msg_box:
        for br in msg_box.find_all("br"):
            br.replace_with("\n")
        text = msg_box.get_text().strip()
    else:
        text = "Текст сообщения не найден."

    from_id_node = soup.select_one("input[name='id_user_from']")
    msg_id_node = soup.select_one("input[name='id_message']")
    return {
        "text": text or "Сообщение без текста.",
        "sender_id": from_id_node["value"] if from_id_node and from_id_node.get("value") else "",
        "message_id": msg_id_node["value"] if msg_id_node and msg_id_node.get("value") else "",
    }


def extract_next_week_id(html: str) -> str | None:
    """Находит data-week для кнопки «следующая неделя» на странице расписания."""
    soup = _soup(html)
    next_btn = soup.select_one('.timetable-accounts-tools [title*="следующая"][data-week]')
    if next_btn and next_btn.get("data-week"):
        return str(next_btn["data-week"]).strip()
    weeks = [el.get("data-week") for el in soup.select(".timetable-accounts-tools [data-week]") if el.get("data-week")]
    return str(weeks[-1]).strip() if len(weeks) >= 3 else None


def parse_timetable(html: str) -> Timetable | None:
    """None — если таблицы расписания на странице нет."""
    table = _soup(html).find("table", class_="timetable-week")
    if table is None:
        return None

    head = table.find("thead") or table.find("tr")
    if head is None:
        return None
    days = [_text(th) for th in head.find_all("th")[2:]]
    if not days:
        return None

    timetable: Timetable = {day: [] for day in days}
    for row in table.find_all("tr"):
        cells = row.find_all("td")
        if len(cells) < len(days) + 2:
            continue
        number, time = _text(cells[0]), _text(cells[1])
        for i, day in enumerate(days):
            lines = [line for line in cells[i + 2].get_text("\n", strip=True).split("\n") if line]
            timetable[day].append(Lesson(number=number, time=time, text=" · ".join(lines)))
    return timetable

def parse_certs(html: str) -> dict:
    """Разбирает страницу /student/cert/: доступные формы заказа и список заказанных справок."""
    soup = _soup(html)

    # 1. Группы студента
    groups = []
    for dd in soup.select('[data-stage="2"] dd[data-group-id]'):
        gid = dd.get("data-group-id", "")
        sid = dd.get("data-student-id", "")
        block = soup.select_one(f'[data-selection="group"][data-group-id="{gid}"]')
        desc = [_text(d) for d in block.select(".tile-desc")] if block else []
        status_node = block.select_one(".t_green, .t_brown") if block else None
        allowed_forms = [
            f.get("data-form-id", "")
            for f in (block.select('[data-selector="form"][data-form-id]') if block else [])
        ]
        groups.append({
            "group_id": gid,
            "student_id": sid,
            "title": _text(dd),
            "status": _text(status_node) if status_node else "",
            "desc": desc,
            "allowed_forms": allowed_forms,
        })

    # 2. Формы справок и их поля
    forms = {}
    for block in soup.select('[data-selection="form"][data-form-id]'):
        fid = block.get("data-form-id", "")
        title_node = block.find("h4")
        desc_node = block.select_one(".cert-form-desc")
        form_el = block.find("form")
        fields = []
        if form_el:
            for label in form_el.find_all("label"):
                span = label.find("span")
                ctrl = label.find(["select", "input"])
                if not ctrl or not ctrl.get("name"):
                    continue
                field_info = {
                    "name": ctrl["name"],
                    "label": _text(span) if span else ctrl["name"],
                    "tag": ctrl.name,
                    "required": ctrl.has_attr("required"),
                    "placeholder": ctrl.get("placeholder", ""),
                    "value": ctrl.get("value") or ctrl.get("data-value") or "",
                }
                if ctrl.name == "select":
                    field_info["options"] = [
                        {"value": opt.get("value", ""), "label": _text(opt)}
                        for opt in ctrl.find_all("option")
                    ]
                fields.append(field_info)
        forms[fid] = {
            "form_id": fid,
            "title": _text(title_node) if title_node else f"Форма #{fid}",
            "desc": _text(desc_node) if desc_node else "",
            "fields": fields,
        }

    # 3. Заказанные справки
    items = []
    for row in soup.select("table.cert-list-table tr"):
        cells = row.find_all("td")
        if len(cells) < 4:
            continue
        title_node = cells[1].select_one(".cert-title")
        info_lines = [_text(d) for d in cells[1].select(".cert-info div")]
        status_node = cells[2].find("span")
        comment_node = cells[2].select_one(".cert-comment")
        dl_node = row.select_one('[data-cert-action="download"]')
        cancel_node = row.select_one('[data-cert-action="cancel"]')
        items.append({
            "created_at": _text(cells[0]),
            "title": _text(title_node) if title_node else _text(cells[1]),
            "info": info_lines,
            "status": _text(status_node) if status_node else "",
            "comment": _text(comment_node) if comment_node else "",
            "updated_at": _text(cells[3]),
            "download_id": dl_node.get("data-cert-id", "") if dl_node else "",
            "filename": dl_node.get("data-cert-filename", "cert.zip") if dl_node else "",
            "cancel_id": cancel_node.get("data-cert-id", "") if cancel_node else "",
        })

    return {"groups": groups, "forms": forms, "items": items}


def parse_orders(html: str) -> dict:
    """Разбирает страницу /student/orders/ по группам и учебным годам."""
    soup = _soup(html)
    groups = []
    for tab in soup.select('[data-menu-tabs="groups"] [data-menu-tab]'):
        gname = tab.get("data-menu-tab", "")
        ref = soup.select_one(f'[data-menu-tab-ref="groups:{gname}"]')
        if not ref:
            continue
        years = []
        current_year = ""
        for child in ref.find_all(["h3", "div"], recursive=False):
            if child.name == "h3" and "decanat-orders-year" in child.get("class", []):
                current_year = _text(child)
            elif child.name == "div" and "decanat-orders" in child.get("class", []):
                orders_list = []
                for card in child.find_all("div", recursive=False):
                    num_node = card.select_one(".decanat-orders-number")
                    title_node = card.select_one(".decanat-orders-title")
                    text_node = card.select_one(".decanat-orders-text")
                    orders_list.append({
                        "number": _text(num_node) if num_node else "",
                        "title": _text(title_node) if title_node else "",
                        "text": text_node.get_text("\n", strip=True) if text_node else "",
                    })
                years.append({"year": current_year, "orders": orders_list})
        groups.append({"group": gname, "years": years})
    return {"groups": groups}
