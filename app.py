import argparse
import calendar
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
from secrets import token_urlsafe
import sqlite3
from urllib.parse import parse_qs, urlencode, urlsplit

ROOT = Path(__file__).resolve().parent
DATABASE = ROOT / "balance.sqlite3"
MONTHS = "Январь Февраль Март Апрель Май Июнь Июль Август Сентябрь Октябрь Ноябрь Декабрь".split()
DAYS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
CATEGORIES = {
    "expense": ("Продукты", "Транспорт", "Дом", "Здоровье", "Развлечения", "Прочее"),
    "income": ("Зарплата", "Подработка", "Подарки", "Прочее"),
}
NAV = (("/", "Обзор", "home"), ("/operations", "Операции", "list"), ("/budget", "Бюджет", "pie"))
ICONS = {
    "home": '<path d="m3 10 9-7 9 7v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    "list": '<path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01"/>',
    "pie": '<path d="M21 12a9 9 0 1 1-9-9v9zM15 3a8 8 0 0 1 6 6h-6z"/>',
    "cart": '<path d="M2 3h3l3 13h11l3-10H6"/><circle cx="9" cy="21" r="1"/><circle cx="19" cy="21" r="1"/>',
    "bus": '<rect x="4" y="3" width="16" height="16" rx="3"/><path d="M4 11h16M7 19v2m10-2v2M8 15h.01M16 15h.01"/>',
    "wallet": '<rect x="3" y="5" width="18" height="15" rx="3"/><path d="M21 10h-6a3 3 0 0 0 0 6h6"/>',
    "back": '<path d="m12 19-7-7 7-7M5 12h14"/>',
    "plus": '<path d="M5 12h14M12 5v14"/>',
    "minus": '<path d="M5 12h14"/>',
}
STATIC = {
    "/static/app.css": ("app.css", "text/css"),
    "/static/app.js": ("app.js", "text/javascript"),
    "/sw.js": ("sw.js", "text/javascript"),
    "/static/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/static/icon-192.png": ("icon-192.png", "image/png"),
    "/static/icon-512.png": ("icon-512.png", "image/png"),
}
MAX_AMOUNT = 100_000_000_00


@contextmanager
def database():
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def initialize():
    with database() as connection:
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS operations (
                id INTEGER PRIMARY KEY,
                kind TEXT NOT NULL CHECK(kind IN ('income', 'expense')),
                amount INTEGER NOT NULL CHECK(amount > 0),
                category TEXT NOT NULL,
                occurred TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS operations_date ON operations(occurred DESC, id DESC);
            CREATE TABLE IF NOT EXISTS budgets (
                month TEXT NOT NULL,
                category TEXT NOT NULL,
                amount INTEGER NOT NULL CHECK(amount > 0),
                PRIMARY KEY (month, category)
            );
            CREATE TABLE IF NOT EXISTS forecast_settings (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                next_income TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS planned_payments (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                amount INTEGER NOT NULL CHECK(amount > 0),
                due TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS wishlist_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                amount INTEGER NOT NULL CHECK(amount > 0)
            );
        """)
        connection.execute("BEGIN IMMEDIATE")
        if "undo_token" not in {column["name"] for column in connection.execute("PRAGMA table_info(operations)")}:
            connection.execute("ALTER TABLE operations ADD COLUMN undo_token TEXT")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS operations_undo_token ON operations(undo_token) WHERE undo_token IS NOT NULL"
        )


def seed_demo():
    today = date.today()
    month = today.strftime("%Y-%m")
    with database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM operations LIMIT 1").fetchone():
            raise SystemExit("Демонстрационные данные добавляются только в пустой журнал.")
        connection.executemany(
            "INSERT INTO operations(kind, amount, category, occurred, note) VALUES (?, ?, ?, ?, '')",
            [
                ("income", 7_200_000, "Зарплата", today.replace(day=1).isoformat()),
                ("expense", 1_318_000, "Продукты", today.replace(day=1).isoformat()),
                ("expense", 540_000, "Транспорт", today.replace(day=1).isoformat()),
                ("expense", 85_000, "Транспорт", today.isoformat()),
                ("expense", 432_000, "Продукты", today.isoformat()),
            ],
        )
        connection.executemany(
            "INSERT OR IGNORE INTO budgets VALUES (?, ?, ?)",
            [(month, "", 4_000_000), (month, "Продукты", 3_000_000), (month, "Транспорт", 1_000_000)],
        )


def money(cents):
    rubles, remainder = divmod(abs(cents), 100)
    number = f"{rubles:,}".replace(",", " ")
    suffix = f",{remainder:02d}" if remainder else ""
    return f'{"−" if cents < 0 else ""}{number}{suffix} ₽'


def amount(value, allow_empty=False):
    value = value.strip().replace(",", ".")
    if allow_empty and not value:
        return 0
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", value):
        raise ValueError("Введите сумму в рублях, до двух знаков после запятой.")
    cents = int(Decimal(value) * 100)
    if not 0 < cents <= MAX_AMOUNT:
        raise ValueError("Сумма должна быть больше нуля и не превышать 100 000 000 ₽.")
    return cents


def month_start(value):
    if not re.fullmatch(r"\d{4}-\d{2}", value):
        raise ValueError("Выберите месяц.")
    start = date.fromisoformat(value + "-01")
    if not 1900 <= start.year <= 9998:
        raise ValueError("Выберите месяц с 1900 по 9998 год.")
    return start


def icon(name, size="h-6 w-6"):
    return f'<svg aria-hidden="true" class="{size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">{ICONS[name]}</svg>'


def link(url, label, style="primary"):
    return f'<a class="{style}" href="{escape(url, quote=True)}">{escape(label)}</a>'


def button(label, style="primary", pending="Сохранение…"):
    return f'<button type="submit" class="{style}" data-label="{label}" data-pending="{pending}">{label}</button>'


def layout(title, main, *, active=None, action="", back=None, error="", overview_header=False):
    navigation = ""
    if active:
        tabs = []
        for url, label, symbol in NAV:
            state = (
                "bg-accent-200 font-semibold text-neutral-950 hover:bg-accent-300"
                if url == active else "font-medium text-neutral-700 hover:bg-neutral-200"
            )
            current = ' aria-current="page"' if url == active else ""
            tabs.append(f'<a href="{url}"{current} class="flex min-h-12 min-w-0 flex-1 flex-col items-center justify-center gap-1 rounded-[1.25rem] px-1 py-1 text-[0.8125rem] leading-4 active:bg-accent-200 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-700 {state}">{icon(symbol, "h-5 w-5")}{label}</a>')
        navigation = f'<nav aria-label="Разделы" class="mx-auto flex w-full max-w-sm gap-1 rounded-[1.5rem] bg-neutral-100 p-1 shadow-sm">{"".join(tabs)}</nav>'
    heading = f'<h1 class="text-3xl font-bold tracking-tight">{title}</h1>'
    if back:
        heading = f'<div class="flex items-center gap-3"><a class="icon hover:bg-accent-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-700" href="{back}" aria-label="Назад">{icon("back")}</a>{heading}</div>'
    brand = '<a href="/" class="inline-flex rounded text-lg font-bold text-accent-800 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-700">Баланс</a>'
    header_spacing = "space-y-5 px-5 pb-5 pt-6"
    if overview_header:
        brand = ""
        heading = '<h1 class="text-2xl font-bold tracking-tight">Баланс</h1>'
        header_spacing = "px-5 pb-6 pt-10"
    alert = f'<p role="alert" class="rounded-lg border border-red-300 bg-red-50 p-4 text-sm text-red-900">{escape(error)}</p>' if error else ""
    action_alignment = "flex justify-end" if overview_header else ""
    action_block = f'<div class="px-1 {action_alignment}">{action}</div>' if action else ""
    footer = f'<footer class="sticky bottom-0 grid gap-4 bg-white/95 px-4 pb-[max(0.75rem,env(safe-area-inset-bottom))] pt-2">{action_block}{navigation}</footer>' if navigation else ""
    return f"""<!doctype html>
<html lang="ru" class="[scrollbar-gutter:stable]"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#ffffff"><title>{title} · Баланс</title>
<link rel="manifest" href="/static/manifest.webmanifest">
<link rel="apple-touch-icon" href="/static/icon-192.png">
<link rel="icon" href="/static/icon-192.png">
<link rel="stylesheet" href="/static/app.css"><script defer src="/static/app.js"></script>
</head><body class="bg-neutral-100 text-neutral-950 accent-accent-700 antialiased">
<div class="mx-auto flex min-h-dvh w-full max-w-[480px] flex-col bg-white">
<header class="{header_spacing}">
{brand}{heading}
</header><main class="flex-1 space-y-6 px-5 pb-4">{alert}{main}</main>
{footer}
</div></body></html>"""


def section(title):
    return f'<h2 class="text-xl font-bold tracking-tight">{title}</h2>'


def operation_rows(rows, selected=None):
    parts = []
    for row in rows:
        kind, category = row["kind"], row["category"]
        symbol = {"Продукты": "cart", "Транспорт": "bus"}.get(category, "wallet")
        value = row["amount"] if kind == "income" else -row["amount"]
        signed = ("+" if value > 0 else "") + money(value)
        note = f'<p class="break-words text-sm text-neutral-600">{escape(row["note"])}</p>' if row["note"] else ""
        edit_path = f'/operations/{row["id"]}/edit'
        if selected is None:
            badge = "w-8 shrink-0 text-neutral-800"
            edit = query_link(edit_path, source="overview")
            row_style = "min-h-12"
        else:
            badge = "icon"
            edit = query_link(edit_path, filter=selected)
            row_style = ""
        content = f'<span class="{badge}">{icon(symbol)}</span><div class="min-w-0 flex-1"><p class="break-words font-medium">{escape(category)}</p>{note}</div><span class="shrink-0 text-sm font-semibold tabular-nums sm:text-base">{signed}</span>'
        parts.append(f'<li><a href="{edit}" class="row {row_style} rounded-sm hover:bg-accent-50 active:bg-accent-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-700"><span class="sr-only">Изменить операцию</span>{content}</a></li>')
    return f'<ul>{"".join(parts)}</ul>'


def operations_by_date(rows, selected=None):
    groups = defaultdict(list)
    for row in rows:
        groups[row["occurred"]].append(row)
    heading = "h3" if selected is None else "h2"
    style = "text-sm font-medium text-neutral-600" if selected is None else "text-base font-bold"
    parts = []
    for day, entries in groups.items():
        current = date.fromisoformat(day)
        date_label = f"{current.day} {DAYS[current.month - 1]} {current.year}"
        date_heading = f'<{heading} class="{style}"><time datetime="{day}">{date_label}</time></{heading}>'
        if selected is not None:
            total = sum(row["amount"] if row["kind"] == "income" else -row["amount"] for row in entries)
            sign = "+" if total > 0 else ""
            label = {"income": "Доходы", "expense": "Расходы"}.get(selected, "Итог")
            date_heading = f'<div class="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">{date_heading}<p class="text-sm font-medium text-neutral-700 tabular-nums">{label} {sign}{money(total)}</p></div>'
        parts.append(f'<section class="space-y-1">{date_heading}{operation_rows(entries, selected)}</section>')
    return "".join(parts)


def empty(message):
    return f'<p class="rounded-xl bg-neutral-50 p-4 text-sm leading-relaxed text-neutral-700">{message}</p>'


def undo_notice(connection, token, source="", selected=""):
    if not token or not connection.execute(
        "SELECT 1 FROM operations WHERE undo_token = ?", (token,)
    ).fetchone():
        return ""
    action = escape(query_link("/operations/undo", source=source, filter=selected), quote=True)
    restore = button("Отменить", "undo-action", "Восстанавливаем…")
    return f'<div class="flex flex-wrap items-center justify-between gap-x-4 rounded-xl bg-accent-50 px-4 py-1"><p role="status" class="py-2 text-sm text-neutral-800">Операция удалена</p><form method="post" action="{action}"><input type="hidden" name="token" value="{escape(token, quote=True)}">{restore}</form></div>'


def operation_totals(connection):
    totals = dict(connection.execute("SELECT kind, SUM(amount) FROM operations WHERE undo_token IS NULL GROUP BY kind"))
    return totals.get("income", 0), totals.get("expense", 0)


def overview(connection, undo=""):
    income, expense = operation_totals(connection)
    recent = connection.execute("SELECT * FROM operations WHERE undo_token IS NULL ORDER BY occurred DESC, id DESC LIMIT 5").fetchall()
    main = f'''
{undo_notice(connection, undo, source="overview")}
<section aria-label="Общий баланс" class="space-y-6 rounded-2xl bg-accent-50 p-5">
<div><p class="text-base text-neutral-700">Общий баланс</p><p class="mt-2 break-words text-[clamp(2rem,10vw,3rem)] font-bold leading-tight tracking-tight tabular-nums">{money(income - expense)}</p></div>
<dl class="grid grid-cols-2 divide-x divide-accent-200">
<div class="pr-3"><dt class="text-sm text-neutral-700">Доходы</dt><dd class="mt-1 break-words text-lg font-semibold tabular-nums">{money(income)}</dd></div>
<div class="pl-4"><dt class="text-sm text-neutral-700">Расходы</dt><dd class="mt-1 break-words text-lg font-semibold tabular-nums">{money(expense)}</dd></div>
</dl></section>
{link("/forecast", "Проверить покупку", "forecast-link")}
<section class="space-y-4 pt-2">{section("Последние операции")}
{operations_by_date(recent) or empty("Добавьте доход или расход, чтобы начать учёт.")}
</section>'''
    action = link("/new", "+ Операция", "overview-action")
    return layout("Обзор", main, active="/", action=action, overview_header=True)


def operations(connection, selected, undo=""):
    if selected not in ("all", *CATEGORIES):
        selected = "all"
    filters = []
    for key, name in (("all", "Все"), ("expense", "Расходы"), ("income", "Доходы")):
        colors = "bg-accent-300 text-neutral-950 hover:bg-accent-400 active:bg-accent-500" if key == selected else "bg-accent-50 text-neutral-800 hover:bg-accent-100 active:bg-accent-200"
        current = ' aria-current="true"' if key == selected else ""
        filters.append(f'<a class="chip {colors}" href="/operations?kind={key}"{current}>{name}</a>')
    rows = connection.execute(
        "SELECT * FROM operations WHERE undo_token IS NULL AND (? = 'all' OR kind = ?) ORDER BY occurred DESC, id DESC",
        (selected, selected),
    )
    main = undo_notice(connection, undo, selected=selected)
    main += f'<nav aria-label="Тип операций" class="flex gap-2">{"".join(filters)}</nav>'
    groups = operations_by_date(rows, selected) or empty("В этой категории пока нет операций.")
    main += f'<div class="space-y-8">{groups}</div>'
    return layout("Операции", main, active="/operations", action=link("/new?back=operations", "Добавить операцию"))

def recent_categories(connection):
    rows = connection.execute(
        """SELECT kind, category FROM operations WHERE undo_token IS NULL
           GROUP BY kind, category ORDER BY MAX(id) DESC"""
    )
    categories = defaultdict(list)
    for row in rows:
        if row["category"] in CATEGORIES[row["kind"]]:
            categories[row["kind"]].append(row["category"])
    return categories


def transaction_form(data, error="", *, operation_id=None, suggestions=None):
    kind = data.get("kind", "expense")
    back = "/operations" if data.get("back") == "operations" else "/"
    action = "/new"
    title = "Новая операция"
    delete_form = ""
    if operation_id is not None:
        action = query_link(f"/operations/{operation_id}/edit", filter=data.get("filter", "all"))
        back = operation_list_url(data.get("filter"))
        if data.get("source") == "overview":
            action = query_link(f"/operations/{operation_id}/edit", source="overview")
            back = "/"
        title = "Редактирование"
        delete_url = escape(query_link(f"/operations/{operation_id}/delete", source=data.get("source", ""), filter=data.get("filter", "")), quote=True)
        remove = button("Удалить операцию", "delete-action", "Удаляем…")
        delete_form = f'<form class="border-t border-neutral-200 pt-2" method="post" action="{delete_url}"><input type="hidden" name="operation" value="{operation_id}">{remove}</form>'
    toggles, selects = [], []
    for key, label in (("expense", "Расход"), ("income", "Доход")):
        checked = " checked" if kind == key else ""
        toggles.append(f'<label class="flex flex-1 cursor-pointer"><input type="radio" name="kind" value="{key}" class="peer sr-only"{checked}><span class="chip bg-accent-50 text-neutral-800 hover:bg-accent-100 peer-checked:bg-accent-300 peer-checked:text-neutral-950 peer-checked:hover:bg-accent-400 peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-accent-700">{label}</span></label>')
        ordered = dict.fromkeys([*(suggestions or {}).get(key, ()), *CATEGORIES[key]])
        options = [f'<option value="{name}"{" selected" if name == data.get("category") else ""}>{name}</option>' for name in ordered]
        inactive = "" if kind == key else " hidden disabled"
        selects.append(f'<select class="field" aria-label="Категория" name="category" data-kind-options="{key}"{inactive}>{"".join(options)}</select>')
    saved = lambda key, default="": escape(data.get(key, default), quote=True)
    autofocus = ' autofocus data-focus-amount' if operation_id is None and not error else ""
    main = f'''
<form method="post" action="{action}" id="transaction" class="space-y-5">
<input type="hidden" name="back" value="{saved("back")}">
<fieldset><legend class="sr-only">Тип операции</legend><div class="flex gap-2">{"".join(toggles)}</div></fieldset>
<label class="block text-center text-sm font-medium text-neutral-700">Сумма, ₽
<input class="field text-center text-3xl font-bold" name="amount" inputmode="decimal" placeholder="0" maxlength="13" value="{saved("amount")}" required{autofocus}></label>
<div><p class="text-sm font-medium">Категория</p>{"".join(selects)}</div>
<label class="block text-sm font-medium">Дата<input class="field block" type="date" name="date" value="{saved("date", date.today().isoformat())}" required></label>
<label class="block text-sm font-medium">Комментарий <span class="font-normal text-neutral-600">(необязательно)</span>
<textarea class="field block resize-y" name="note" rows="2" maxlength="200">{saved("note")}</textarea></label>
<div class="pt-2">{button("Сохранить")}</div>
</form>{delete_form}'''
    return layout(title, main, back=back, error=error)


def query_link(path, **values):
    return path + "?" + urlencode(values)


def operation_list_url(selected):
    return query_link("/operations", kind=selected) if selected in CATEGORIES else "/operations"


def operation_path_id(path, action):
    match = re.fullmatch(rf"/operations/([1-9][0-9]{{0,18}})/{action}", path)
    return match[1] if match else None


def progress(used, limit, label):
    width = min(100, used * 100 // limit)
    color = "bg-red-700" if used > limit else "bg-accent-600"
    return f'<div role="meter" aria-label="{label}" aria-valuenow="{width}" aria-valuetext="{money(used)} из {money(limit)}" aria-valuemin="0" aria-valuemax="100" class="mt-2 h-3 overflow-hidden rounded-full bg-accent-100"><div class="h-full rounded-full {color}" style="width:{width}%"></div></div>'


def budget(connection, month):
    start = month_start(month)
    end = start.replace(day=calendar.monthrange(start.year, start.month)[1])
    counts = dict(connection.execute(
        "SELECT category, SUM(amount) FROM operations WHERE undo_token IS NULL AND kind = 'expense' AND occurred BETWEEN ? AND ? GROUP BY category",
        (start.isoformat(), end.isoformat()),
    ))
    limits = dict(connection.execute("SELECT category, amount FROM budgets WHERE month = ?", (month,)))
    total, used = limits.pop("", 0), sum(counts.values())
    edit = query_link("/limits", month=month)
    main = f'<form class="flex items-end gap-2" action="/budget"><label class="flex-1 text-sm font-medium">Месяц<input type="month" name="month" class="field block" value="{month}" min="1900-01" max="9998-12" required></label><button class="chip mb-0 min-h-12 flex-none bg-accent-50 px-3 text-accent-800 hover:bg-accent-100 active:bg-accent-200">Показать</button></form>'
    if total:
        remaining = total - used
        title = "Осталось по бюджету" if remaining >= 0 else "Превышение бюджета"
        main += f'<section><p class="text-sm text-neutral-600">{title}</p><p class="mt-1 break-words text-4xl font-bold tabular-nums">{money(abs(remaining))}</p>{progress(used, total, "Общий бюджет")}<p class="mt-2 text-sm text-neutral-700">{money(used)} из {money(total)}</p></section>'
    else:
        main += f'<section><p class="text-sm text-neutral-600">Расходы за месяц</p><p class="mt-1 break-words text-4xl font-bold tabular-nums">{money(used)}</p><p class="mt-2 text-sm text-neutral-700">Укажите общий лимит, чтобы видеть остаток.</p></section>'
    details = []
    for category in CATEGORIES["expense"]:
        spent, limit = counts.get(category, 0), limits.get(category, 0)
        if not spent and not limit:
            continue
        description = f"{money(spent)} из {money(limit)}" if limit else money(spent)
        bar = progress(spent, limit, category) if limit else ""
        symbol = {"Продукты": "cart", "Транспорт": "bus"}.get(category, "wallet")
        details.append(f'<li class="row"><span class="icon">{icon(symbol)}</span><div class="flex-1 py-1"><p class="font-semibold">{category}</p><p class="text-sm text-neutral-700">{description}</p>{bar}</div></li>')
    main += f'<section class="space-y-2 border-t border-neutral-200 pt-4">{section("По категориям")}'
    main += f'<ul>{"".join(details)}</ul>' if details else empty("В этом месяце пока нет расходов или лимитов по категориям.")
    main += "</section>"
    return layout("Бюджет", main, active="/budget", action=link(edit, "Изменить лимиты"))


def limits_form(month, data, error=""):
    start = month_start(month)
    fields = []
    for index, name in enumerate(("Общий лимит", *CATEGORIES["expense"])):
        key = f"limit{index}"
        value = escape(str(data.get(key, "")), quote=True)
        fields.append(f'<label class="block text-sm font-medium">{name}<input class="field block" name="{key}" inputmode="decimal" maxlength="13" value="{value}" placeholder="Без лимита"></label>')
    main = f'<p class="text-neutral-700">{MONTHS[start.month - 1]} {start.year}. Суммы в рублях. Пустое поле снимает лимит.</p><form method="post" action="/limits" class="space-y-4"><input type="hidden" name="month" value="{month}">{"".join(fields)}{button("Сохранить лимиты")}</form>'
    return layout("Лимиты", main, back=query_link("/budget", month=month), error=error)


def forecast_amounts(balance, reserved, days, purchase=0):
    free = balance - reserved
    after = free - purchase
    return max(0, free) // days, max(0, after) // days, max(0, -after)


def forecast_window(connection, today, payments):
    saved_income = connection.execute("SELECT next_income FROM forecast_settings WHERE id = 1").fetchone()
    next_income = saved_income["next_income"] if saved_income else ""
    days = max(0, (date.fromisoformat(next_income) - today).days) if next_income else 0
    reserved = sum(payment["amount"] for payment in payments if payment["due"] < next_income)
    return next_income, days, reserved


def parse_day(value):
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return day
    except ValueError:
        pass
    raise ValueError("Укажите корректную дату.")


def forecast(connection, data=None, error="", *, purchase=None):
    data = data or {}
    today = date.today()
    payments = connection.execute("SELECT * FROM planned_payments ORDER BY due, id").fetchall()
    next_income, days, reserved = forecast_window(connection, today, payments)
    income, expense = operation_totals(connection)

    def field_value(key, default=""):
        return escape(data.get(key, default), quote=True)

    if days > 0:
        before, after, shortage = forecast_amounts(income - expense, reserved, days, purchase or 0)
        comparison = f'<div><dt class="text-sm text-neutral-700">До покупки</dt><dd class="mt-1 break-words text-xl font-bold tabular-nums">{money(before)}</dd></div>'
        if purchase is not None:
            comparison += f'<div><dt class="text-sm text-neutral-700">После покупки</dt><dd class="mt-1 break-words text-xl font-bold tabular-nums">{money(after)}</dd></div>'
        shortfall = f'<p class="text-sm font-medium text-red-800">На покупку и платежи не хватает {money(shortage)}.</p>' if shortage and purchase is not None else ""
        if shortage and purchase is None:
            shortfall = f'<p class="text-sm font-medium text-red-800">На платежи не хватает {money(shortage)}.</p>'
        overview_text = f'<section aria-label="Прогноз дневного бюджета" class="space-y-4 rounded-2xl bg-accent-50 p-4"><h2 class="font-bold">Бюджет на день</h2><dl class="grid grid-cols-2 gap-3">{comparison}</dl><p class="text-sm text-neutral-700">Дней до дохода: {days}. Зарезервировано на платежи: {money(reserved)}.</p>{shortfall}</section>'
        checker = f'''
<form method="post" action="/forecast/check" class="space-y-3">
<label class="block text-sm font-medium">Стоимость покупки, ₽<input class="field block" name="purchase" inputmode="decimal" maxlength="13" value="{field_value("purchase")}" required></label>
{button("Рассчитать", pending="Считаем…")}
</form>'''
    else:
        overview_text = empty("Укажите будущую дату дохода, чтобы рассчитать дневной бюджет.")
        checker = ""

    plan = []
    for payment in payments:
        due = date.fromisoformat(payment["due"])
        label = f"{due.day} {DAYS[due.month - 1]} {due.year}"
        if due < today:
            label += " · просрочен"
        elif days > 0 and payment["due"] >= next_income:
            label += " · после расчётного периода"
        remove = button("Убрать", "undo-action", "Убираем…")
        plan.append(f'''
<li class="row"><div class="min-w-0 flex-1"><p class="break-words font-medium">{escape(payment["title"])}</p><p class="text-sm text-neutral-700">{label}</p><p class="mt-1 text-sm font-semibold tabular-nums">{money(payment["amount"])}</p></div>
<form method="post" action="/forecast/remove" aria-label="Платёж {escape(payment["title"], quote=True)}"><input type="hidden" name="payment" value="{payment["id"]}">{remove}</form></li>''')
    planned_list = f'<ul>{"".join(plan)}</ul>' if plan else empty("В плане пока нет платежей.")
    main = f'''
{overview_text}
{checker}
<nav aria-label="Инструменты прогноза" class="grid gap-2 min-[380px]:grid-cols-2">
{link("/wishlist", "Список желаний", "forecast-link")}
{link("/cashflow", "Календарь остатка", "forecast-link")}
</nav>
<section class="space-y-3 border-t border-neutral-200 pt-4">
{section("Следующий доход")}
<form method="post" action="/forecast/income" class="space-y-3">
<label class="block text-sm font-medium">Дата<input class="field block" type="date" name="next_income" min="{(today + timedelta(days=1)).isoformat()}" value="{field_value("next_income", next_income)}" required></label>
{button("Сохранить дату")}
</form>
</section>
<section class="space-y-3 border-t border-neutral-200 pt-4">
{section("Предстоящие платежи")}
{planned_list}
<p class="text-sm leading-relaxed text-neutral-700">В расчёт входят неоплаченные платежи до даты дохода, включая просроченные. Когда внесёте платёж в журнал, уберите его из плана.</p>
<details class="group rounded-xl bg-accent-50 p-3"{" open" if any(key in data for key in ("title", "due", "planned_amount")) else ""}>
<summary class="min-h-11 cursor-pointer list-none rounded-lg px-2 py-3 text-sm font-semibold text-accent-800 hover:bg-accent-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-700 [&::-webkit-details-marker]:hidden">
<span class="flex items-center justify-between gap-2">Добавить платёж
{icon("plus", "h-5 w-5 shrink-0 group-open:hidden")}{icon("minus", "hidden h-5 w-5 shrink-0 group-open:block")}
</span>
</summary>
<form method="post" action="/forecast/payment" class="space-y-3 px-2 pb-2">
<label class="block text-sm font-medium">Название<input class="field block" name="title" maxlength="80" value="{field_value("title")}" required></label>
<label class="block text-sm font-medium">Сумма, ₽<input class="field block" name="planned_amount" inputmode="decimal" maxlength="13" value="{field_value("planned_amount")}" required></label>
<label class="block text-sm font-medium">Дата платежа<input class="field block" type="date" name="due" value="{field_value("due", today.isoformat())}" required></label>
{button("Сохранить платёж")}
</form>
</details>
</section>'''
    return layout("Проверить покупку", main, back="/", error=error)


def wishlist(connection, data=None, error=""):
    data = data or {}
    items = connection.execute("SELECT * FROM wishlist_items ORDER BY id DESC").fetchall()
    payments = connection.execute("SELECT amount, due FROM planned_payments").fetchall()
    _, days, reserved = forecast_window(connection, date.today(), payments)
    income, expense = operation_totals(connection)
    free = income - expense - reserved
    before = forecast_amounts(income - expense, reserved, days)[0] if days else 0
    comparison = f'''
<dl class="grid grid-cols-2 gap-3">
<div><dt class="text-sm text-neutral-700">До покупок</dt><dd class="mt-1 break-words text-lg font-bold tabular-nums">{money(before)}</dd></div>
<div><dt class="text-sm text-neutral-700">После покупок</dt><dd data-wishlist-after class="mt-1 break-words text-lg font-bold tabular-nums">{money(before)}</dd></div>
</dl>
<p class="text-sm text-neutral-700">Дней до дохода: {days}. На платежи: {money(reserved)}.</p>
<p data-wishlist-shortage hidden class="text-sm font-medium text-red-800"></p>
''' if days else '''
<p class="text-sm text-neutral-700">Сохраните будущую дату дохода в разделе «Проверить покупку», чтобы увидеть дневной бюджет.</p>
'''
    rows = []
    for item in items:
        title = escape(item["title"])
        remove = button("Убрать", "undo-action", "Убираем…")
        rows.append(f'''
<li class="row gap-2">
<label class="flex min-h-11 min-w-0 flex-1 cursor-pointer items-center gap-3 rounded-lg px-1 hover:bg-accent-50">
<input type="checkbox" class="h-5 w-5 shrink-0 rounded accent-accent-700 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-700" value="{item["id"]}" data-wishlist-amount="{item["amount"]}">
<span class="min-w-0 flex-1"><span class="block break-words font-medium">{title}</span><span class="block text-sm tabular-nums text-neutral-700">{money(item["amount"])}</span></span></label>
<form method="post" action="/wishlist/remove" aria-label="Покупка {escape(item["title"], quote=True)}"><input type="hidden" name="item" value="{item["id"]}">{remove}</form>
</li>''')
    listing = f'<ul>{"".join(rows)}</ul>' if rows else empty("Добавьте первую желаемую покупку.")
    title = escape(data.get("title", ""), quote=True)
    value = escape(data.get("amount", ""), quote=True)
    main = f'''
<div data-wishlist data-free="{free}" data-days="{days}" class="space-y-6">
<section class="space-y-3 rounded-2xl bg-accent-50 p-4" aria-label="Прогноз выбранных покупок" aria-live="polite">
<h2 class="font-bold">Бюджет на день</h2>
{comparison}
<p class="text-sm font-medium text-neutral-800">Выбрано на <span data-wishlist-total class="font-bold tabular-nums">{money(0)}</span></p>
</section>
<section class="space-y-2">{section("Желаемые покупки")}
{'<p class="text-sm text-neutral-700">Отметьте покупки, которые хотите сравнить.</p>' if items else ""}
{listing}
</section>
<form data-wishlist-calendar hidden method="post" action="/cashflow">
<input type="hidden" name="choices" value="">
{button("Сравнить в календаре", pending="Открываем…")}
</form>
</div>
<form method="post" action="/wishlist/add" class="space-y-3 border-t border-neutral-200 pt-4">
{section("Добавить покупку")}
<label class="block text-sm font-medium">Название<input class="field block" name="title" maxlength="80" value="{title}" required></label>
<label class="block text-sm font-medium">Стоимость, ₽<input class="field block" name="amount" inputmode="decimal" maxlength="13" value="{value}" required></label>
{button("Добавить в список")}
</form>'''
    return layout("Список желаний", main, back="/forecast", error=error)


def cashflow_timeline(balance, payments, scenario, today):
    events = [
        (max(today, parse_day(row["due"])), row["title"], row["amount"],
         "Просроченный платёж" if row["due"] < today.isoformat() else "Платёж")
        for row in payments
    ]
    events += [(when, title, cost, "Пробная покупка") for when, title, cost in scenario]
    events.sort(key=lambda event: event[0])
    remaining = balance
    entries = []
    for when, title, cost, kind in events:
        remaining -= cost
        entries.append((when, title, cost, kind, remaining))
    return entries


def calendar_day(day):
    return f"{day.day} {DAYS[day.month - 1]} {day.year}"


def cashflow(connection, data=None):
    data = data or {}
    today = date.today()
    payments = connection.execute("SELECT title, amount, due FROM planned_payments ORDER BY due, id").fetchall()
    income_day, days, _ = forecast_window(connection, today, payments)
    if not days:
        main = empty("Сначала укажите будущую дату дохода в разделе «Проверить покупку».")
        main += link("/forecast", "Настроить прогноз")
        return layout("Календарь остатка", main, back="/forecast")

    income, expense = operation_totals(connection)
    balance = income - expense
    choice_ids = set(data.get("choices", "").split(","))
    wishes = [
        row for row in connection.execute("SELECT id, title, amount FROM wishlist_items ORDER BY id")
        if str(row["id"]) in choice_ids
    ] if data.get("choices") else []
    end = parse_day(income_day) - timedelta(days=1)
    purchase_day = today
    error = ""
    if wishes and data.get("purchase_day"):
        try:
            purchase_day = parse_day(data["purchase_day"])
            if not today <= purchase_day <= end:
                raise ValueError("Выберите дату покупки в пределах прогноза.")
        except ValueError as issue:
            purchase_day = today
            error = str(issue)
    scenario = [(purchase_day, wish["title"], wish["amount"]) for wish in wishes] if not error else []
    due = (row for row in payments if row["due"] < income_day)
    entries = cashflow_timeline(balance, due, scenario, today)
    first_shortfall = next((entry for entry in entries if entry[-1] < 0), None)

    if balance < 0:
        message = f'Уже сегодня не хватает {money(-balance)}.'
    elif first_shortfall:
        when, title, _, _, remaining = first_shortfall
        message = f'{calendar_day(when)} не хватит {money(-remaining)} после «{escape(title)}».'
    elif not entries:
        message = "В календаре пока нет событий."
    else:
        message = "На учтённые платежи и покупки денег хватает."
    tone = "bg-red-50 text-red-900" if balance < 0 or first_shortfall else "bg-accent-50 text-neutral-900"
    result = f'''
<section class="space-y-2 rounded-2xl p-4 {tone}">
<h2 class="font-bold">{message}</h2>
<p class="text-sm">Прогноз до {calendar_day(end)} включительно.</p>
<p class="text-sm">Текущий остаток: <strong>{money(balance)}</strong></p>
</section>'''

    controls = ""
    if wishes:
        choices = ",".join(str(wish["id"]) for wish in wishes)
        total = sum(wish["amount"] for wish in wishes)
        value = escape(data.get("purchase_day", purchase_day.isoformat()), quote=True)
        calculate = button("Пересчитать", pending="Считаем…")
        controls = f'''
<form method="post" action="/cashflow" class="space-y-3">
<p class="text-sm text-neutral-700">Выбрано покупок: {len(wishes)} на {money(total)}.</p>
<input type="hidden" name="choices" value="{choices}">
<label class="block text-sm font-medium">Пробная дата покупки<input class="field block" type="date" name="purchase_day" min="{today.isoformat()}" max="{end.isoformat()}" value="{value}" required></label>
{calculate}
</form>'''
        if error:
            return layout("Календарь остатка", controls, back="/wishlist", error=error)
    else:
        controls = link("/wishlist", "Сравнить покупки из списка", "forecast-link")

    groups = defaultdict(list)
    for when, title, cost, kind, remaining in entries:
        style = "text-red-800" if remaining < 0 else "text-neutral-950"
        groups[when].append(f'''
<li class="row gap-2">
<div class="min-w-0 flex-1"><p class="break-words font-medium">{escape(title)}</p><p class="text-sm text-neutral-700">{kind} · {money(-cost)}</p></div>
<div class="text-right"><p class="text-xs text-neutral-700">Остаток</p><p class="text-sm font-bold tabular-nums {style}">{money(remaining)}</p></div>
</li>''')
    timeline = "".join(
        f'<section class="space-y-1"><h3 class="font-semibold"><time datetime="{when.isoformat()}">{calendar_day(when)}</time></h3><ul>{"".join(rows)}</ul></section>'
        for when, rows in groups.items()
    )
    main = result + controls
    if timeline:
        main += f'''<section class="space-y-4 border-t border-neutral-200 pt-4">{section("По датам")}
{timeline}
</section>
<p class="text-sm leading-relaxed text-neutral-700">Учтены платежи и выбранные покупки. Просроченные платежи отнесены на сегодня. Если события выпадают на один день, сначала учитываются платежи.</p>'''
    return layout("Календарь остатка", main, back="/wishlist" if wishes else "/forecast")


class BalanceHandler(BaseHTTPRequestHandler):
    def send_content(self, content, status=200, mime="text/html; charset=utf-8"):
        payload = content.encode() if isinstance(content, str) else content
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def redirect(self, url):
        self.send_response(303)
        self.send_header("Location", url)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        target = urlsplit(self.path)
        if target.path in STATIC:
            filename, mime = STATIC[target.path]
            self.send_content((ROOT / "static" / filename).read_bytes(), mime=mime)
            return
        query = {key: values[0] for key, values in parse_qs(target.query).items()}
        month = query.get("month", date.today().strftime("%Y-%m"))
        with database() as connection:
            try:
                operation_id = operation_path_id(target.path, "edit")
                if operation_id is not None:
                    row = connection.execute(
                        "SELECT * FROM operations WHERE id = ? AND undo_token IS NULL", (operation_id,)
                    ).fetchone()
                    if row is None:
                        self.operation_not_found()
                        return
                    data = {
                        "kind": row["kind"], "category": row["category"],
                        "date": row["occurred"], "note": row["note"],
                        "amount": f'{Decimal(row["amount"]) / 100:f}', "filter": query.get("filter", "all"),
                        "source": query.get("source", ""),
                    }
                    self.send_content(transaction_form(data, operation_id=operation_id))
                    return
                match target.path:
                    case "/":
                        page = overview(connection, query.get("undo", ""))
                    case "/operations":
                        page = operations(connection, query.get("kind", "all"), query.get("undo", ""))
                    case "/new":
                        page = transaction_form({"back": query.get("back", "")}, suggestions=recent_categories(connection))
                    case "/budget":
                        page = budget(connection, month)
                    case "/forecast":
                        page = forecast(connection)
                    case "/wishlist":
                        page = wishlist(connection)
                    case "/cashflow":
                        page = cashflow(connection)
                    case "/limits":
                        month_start(month)
                        limits = dict(connection.execute("SELECT category, amount FROM budgets WHERE month = ?", (month,)))
                        data = {f"limit{index}": f"{Decimal(limits[category]) / 100:f}" for index, category in enumerate(("", *CATEGORIES["expense"])) if category in limits}
                        page = limits_form(month, data)
                    case _:
                        self.send_content(layout("Страница не найдена", link("/", "На главную")), 404)
                        return
            except ValueError as error:
                self.send_content(layout("Некорректный запрос", link("/budget", "Открыть бюджет"), error=str(error)), 400)
                return
        self.send_content(page)

    def do_POST(self):
        target = urlsplit(self.path)
        path = target.path
        operation_id = operation_path_id(path, "edit")
        delete_id = operation_path_id(path, "delete")
        forecast_actions = ("/forecast/check", "/forecast/income", "/forecast/payment", "/forecast/remove")
        wishlist_actions = ("/wishlist/add", "/wishlist/remove")
        if path not in ("/new", "/limits", "/operations/undo", "/cashflow", *forecast_actions, *wishlist_actions) and operation_id is None and delete_id is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8192:
                raise ValueError
            fields = parse_qs(self.rfile.read(length).decode(), keep_blank_values=True, max_num_fields=20)
        except (ValueError, UnicodeError):
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        data = {key: values[0] for key, values in fields.items()}
        query = parse_qs(target.query)
        data["filter"] = query.get("filter", ["all"])[0]
        data["source"] = query.get("source", [""])[0]
        if path == "/new" or operation_id is not None:
            self.save_operation(data, operation_id=operation_id)
        elif delete_id is not None:
            self.remove_operation(data, delete_id)
        elif path == "/operations/undo":
            self.restore_operation(data)
        elif path in forecast_actions:
            self.check_forecast(path, data)
        elif path in wishlist_actions:
            self.save_wishlist(path, data)
        elif path == "/cashflow":
            with database() as connection:
                page = cashflow(connection, data)
            self.send_content(page)
        else:
            self.save_limits(data)

    def save_wishlist(self, path, data):
        with database() as connection:
            if path == "/wishlist/remove":
                connection.execute("DELETE FROM wishlist_items WHERE id = ?", (data.get("item", ""),))
            else:
                try:
                    title = data.get("title", "").strip()
                    if not 0 < len(title) <= 80:
                        raise ValueError("Введите название покупки до 80 символов.")
                    value = amount(data.get("amount", ""))
                except ValueError as error:
                    self.send_content(wishlist(connection, data, str(error)), 422)
                    return
                connection.execute("INSERT INTO wishlist_items(title, amount) VALUES (?, ?)", (title, value))
        self.redirect("/wishlist")

    def check_forecast(self, path, data):
        page = None
        with database() as connection:
            try:
                match path:
                    case "/forecast/check":
                        purchase = amount(data.get("purchase", ""))
                        page = forecast(connection, data, purchase=purchase)
                    case "/forecast/income":
                        value = data.get("next_income", "")
                        if parse_day(value) <= date.today():
                            raise ValueError("Укажите дату дохода позже сегодняшнего дня.")
                        connection.execute(
                            """INSERT INTO forecast_settings (id, next_income) VALUES (1, ?)
                               ON CONFLICT(id) DO UPDATE SET next_income = excluded.next_income""",
                            (value,),
                        )
                    case "/forecast/payment":
                        title = data.get("title", "").strip()
                        if not 0 < len(title) <= 80:
                            raise ValueError("Введите название платежа до 80 символов.")
                        value = amount(data.get("planned_amount", ""))
                        due = parse_day(data.get("due", ""))
                        connection.execute(
                            "INSERT INTO planned_payments(title, amount, due) VALUES (?, ?, ?)",
                            (title, value, due.isoformat()),
                        )
                    case "/forecast/remove":
                        connection.execute("DELETE FROM planned_payments WHERE id = ?", (data.get("payment", ""),))
            except ValueError as error:
                self.send_content(forecast(connection, data, str(error)), 422)
                return
        if page is not None:
            self.send_content(page)
        else:
            self.redirect("/forecast")

    def operation_not_found(self):
        self.send_content(layout("Операция не найдена", link("/operations", "Открыть журнал")), 404)

    def remove_operation(self, data, operation_id):
        token = token_urlsafe(18)
        with database() as connection:
            updated = connection.execute(
                "UPDATE operations SET undo_token = ? WHERE id = ? AND undo_token IS NULL", (token, operation_id)
            ).rowcount
        if not updated:
            self.operation_not_found()
            return
        if data.get("source") == "overview":
            self.redirect(query_link("/", undo=token))
        else:
            self.redirect(query_link("/operations", kind=data.get("filter", "all"), undo=token))

    def restore_operation(self, data):
        with database() as connection:
            connection.execute("UPDATE operations SET undo_token = NULL WHERE undo_token = ?", (data.get("token", ""),))
        back = "/" if data.get("source") == "overview" else operation_list_url(data.get("filter"))
        self.redirect(back)

    def save_operation(self, data, *, operation_id=None):
        kind = data.get("kind", "")
        category = data.get("category", "")
        note = data.get("note", "").strip()
        occurred = data.get("date", "")
        try:
            value = amount(data.get("amount", ""))
            if category not in CATEGORIES.get(kind, ()):
                raise ValueError("Выберите категорию операции.")
            parse_day(occurred)
            if len(note) > 200:
                raise ValueError("Комментарий должен содержать не больше 200 символов.")
        except ValueError as error:
            if kind not in CATEGORIES:
                data["kind"] = "expense"
            self.send_content(transaction_form(data, str(error), operation_id=operation_id), 422)
            return
        with database() as connection:
            values = (kind, value, category, occurred, note)
            if operation_id is None:
                connection.execute(
                    "INSERT INTO operations(kind, amount, category, occurred, note) VALUES (?, ?, ?, ?, ?)",
                    values,
                )
            else:
                updated = connection.execute(
                    "UPDATE operations SET kind = ?, amount = ?, category = ?, occurred = ?, note = ? WHERE id = ? AND undo_token IS NULL",
                    (*values, operation_id),
                )
                if not updated.rowcount:
                    self.operation_not_found()
                    return
        if operation_id is None:
            self.redirect("/operations" if data.get("back") == "operations" else "/")
        elif data.get("source") == "overview":
            self.redirect("/")
        else:
            selected = data.get("filter")
            self.redirect(operation_list_url(selected if selected == kind else None))

    def save_limits(self, data):
        month = data.get("month", "")
        try:
            month_start(month)
        except ValueError:
            self.send_content(layout("Некорректный месяц", link("/budget", "Открыть бюджет")), 400)
            return
        try:
            values = [
                (month, category, amount(data.get(f"limit{index}", ""), allow_empty=True))
                for index, category in enumerate(("", *CATEGORIES["expense"]))
            ]
        except ValueError as error:
            self.send_content(limits_form(month, data, str(error)), 422)
            return
        with database() as connection:
            connection.execute("DELETE FROM budgets WHERE month = ?", (month,))
            connection.executemany("INSERT INTO budgets VALUES (?, ?, ?)", (row for row in values if row[2]))
        self.redirect(query_link("/budget", month=month))


def main():
    global DATABASE
    parser = argparse.ArgumentParser(description="Личный бюджет «Баланс»")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", type=Path, default=DATABASE)
    parser.add_argument("--demo", action="store_true", help="Добавить примеры в пустой журнал")
    args = parser.parse_args()
    DATABASE = args.db
    initialize()
    if args.demo:
        seed_demo()
    print(f"http://{args.host}:{args.port}/", flush=True)
    with ThreadingHTTPServer((args.host, args.port), BalanceHandler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
