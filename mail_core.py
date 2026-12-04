# -*- coding: utf-8 -*-
"""
Общая логика: чтение таблицы адресатов, сборка письма, работа с Яндекс Почтой.

Таблица (.xlsx или .csv): колонка с адресом, колонка с текстом письма,
необязательные колонки с темой и именем. Колонки определяются автоматически
по заголовкам (почта/email/адрес, письмо/текст, тема/subject, имя/фио)
или по содержимому.

Для входа нужен ПАРОЛЬ ПРИЛОЖЕНИЯ Яндекса (не обычный пароль):
id.yandex.ru -> Безопасность -> Пароли приложений -> создать для "Почта".
"""

import base64
import csv
import imaplib
import json
import re
import smtplib
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from email.header import Header
from email.message import EmailMessage
from email.utils import formataddr, formatdate
from pathlib import Path

IMAP_HOST = "imap.yandex.ru"
IMAP_PORT = 993
SMTP_HOST = "smtp.yandex.ru"
SMTP_PORT = 465

USER_AGENT = "YandexDrafts/1.0"
DISK_API = "https://cloud-api.yandex.net/v1/disk/public/resources"
MAX_ATTACH_SIZE = 15 * 1024 * 1024  # больше — добавляем ссылкой в текст

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")

HEADER_KEYS = {
    "email": ("почт", "email", "e-mail", "mail", "адрес"),
    "text": ("письм", "текст", "сообщен", "letter", "text", "body"),
    "subject": ("тема", "subject"),
    "name": ("имя", "фио", "name"),
}

AUTH_ERROR_TEXT = (
    "Яндекс отклонил вход. Проверьте логин и ПАРОЛЬ ПРИЛОЖЕНИЯ "
    "(обычный пароль не подходит): id.yandex.ru -> Безопасность -> Пароли приложений."
)

CONN_ERROR_TEXT = (
    "Не удалось связаться с сервером Яндекса. Проверьте интернет. "
    "Если перед этим были неудачные попытки входа — подождите минуту и повторите. "
    "Подробности: {err}"
)


# ---------------------------------------------------------------- таблица ---

def _read_xlsx(path):
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.active
        return [
            ["" if c is None else str(c).strip() for c in row]
            for row in ws.iter_rows(values_only=True)
        ]
    finally:
        wb.close()


def _read_csv(path):
    raw = Path(path).read_bytes()
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Не удалось определить кодировку CSV-файла")
    sample = text[:4096]
    try:
        delim = csv.Sniffer().sniff(sample, delimiters=";,\t").delimiter
    except csv.Error:
        delim = ";" if sample.count(";") >= sample.count(",") else ","
    return [[c.strip() for c in row] for row in csv.reader(text.splitlines(), delimiter=delim)]


def parse_rows(rows):
    """Возвращает (список получателей, число пропущенных строк)."""
    rows = [r for r in rows if any(c for c in r)]
    if not rows:
        raise ValueError("Файл пустой")

    idx = {"email": None, "text": None, "subject": None, "name": None}
    for i, cell in enumerate(rows[0]):
        low = cell.lower()
        for key, words in HEADER_KEYS.items():
            if idx[key] is None and any(w in low for w in words):
                idx[key] = i

    if idx["email"] is not None and not EMAIL_RE.match(rows[0][idx["email"]] or ""):
        data = rows[1:]  # первая строка — заголовок
    else:
        # заголовков нет: ищем колонку, где больше всего похожих на email значений
        best_col, best_cnt = None, 0
        for i in range(max(len(r) for r in rows)):
            cnt = sum(1 for r in rows if i < len(r) and EMAIL_RE.match(r[i] or ""))
            if cnt > best_cnt:
                best_col, best_cnt = i, cnt
        if best_col is None:
            raise ValueError("В файле не найдено ни одного адреса электронной почты")
        idx["email"] = best_col
        data = rows

    if idx["text"] is None or idx["text"] == idx["email"]:
        # колонка с самым длинным суммарным текстом (кроме email-колонки)
        best_col, best_len = None, 0
        for i in range(max(len(r) for r in data)):
            if i == idx["email"]:
                continue
            total = sum(len(r[i]) for r in data if i < len(r))
            if total > best_len:
                best_col, best_len = i, total
        if best_col is None or best_len == 0:
            raise ValueError("Не найдена колонка с текстом письма")
        idx["text"] = best_col

    recipients, skipped = [], 0
    for r in data:
        def cell(key):
            i = idx[key]
            return r[i] if i is not None and i < len(r) else ""

        email = cell("email")
        if not EMAIL_RE.match(email):
            skipped += 1
            continue
        recipients.append(
            {
                "email": email,
                "text": cell("text"),
                "subject": cell("subject"),
                "name": cell("name"),
            }
        )
    if not recipients:
        raise ValueError("Не найдено ни одной строки с корректным адресом")
    return recipients, skipped


def load_recipients(path):
    ext = Path(path).suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        rows = _read_xlsx(path)
    elif ext == ".csv":
        rows = _read_csv(path)
    else:
        raise ValueError("Поддерживаются файлы .xlsx и .csv")
    return parse_rows(rows)


# ------------------------------------------------------------- яндекс диск ---

def _urlopen(req, timeout):
    """urlopen с проверкой сертификата. Если Python на Mac не смог проверить
    цепочку сертификатов Яндекса (неполная цепочка от сервера), повторяем без
    проверки — скачивается публичный файл, риск минимален."""
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.URLError as e:
        if "CERTIFICATE_VERIFY_FAILED" not in str(e):
            raise
        ctx = ssl._create_unverified_context()
        return urllib.request.urlopen(req, timeout=timeout, context=ctx)


def _disk_api_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with _urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def prepare_attachment(link, log):
    """По ссылке на публичный файл Яндекс Диска возвращает (вложение, ссылка_в_текст).

    Файл до MAX_ATTACH_SIZE скачивается и прикрепляется к письму настоящим
    вложением; больший — возвращается как ссылка для добавления в текст.
    """
    link = " ".join(str(link or "").split())
    if not link:
        return None, ""
    q = urllib.parse.urlencode({"public_key": link})
    try:
        meta = _disk_api_get(f"{DISK_API}?{q}")
    except Exception as e:
        raise RuntimeError(
            "Не удалось открыть ссылку на Яндекс Диск. Проверьте, что файл существует "
            "и у него включён доступ по ссылке (на Диске: Поделиться -> "
            "«Доступ по ссылке»). Подробности: " + str(e)
        )
    name = meta.get("name") or "file"
    size = int(meta.get("size") or 0)
    mime = meta.get("mime_type") or "application/octet-stream"
    limit_mb = MAX_ATTACH_SIZE // 1024 // 1024
    if size > MAX_ATTACH_SIZE:
        log(f"Файл «{name}» — {size // 1024 // 1024} МБ, больше {limit_mb} МБ: "
            f"вложением отправить нельзя, добавляю ссылку в текст письма.")
        return None, link
    try:
        dl = _disk_api_get(f"{DISK_API}/download?{q}")
        req = urllib.request.Request(dl["href"], headers={"User-Agent": USER_AGENT})
        with _urlopen(req, timeout=180) as r:
            data = r.read(MAX_ATTACH_SIZE + 1)
    except Exception as e:
        raise RuntimeError(f"Не удалось скачать файл с Яндекс Диска: {e}")
    if len(data) > MAX_ATTACH_SIZE:
        log(f"Файл «{name}» оказался больше {limit_mb} МБ — добавляю ссылку в текст письма.")
        return None, link
    log(f"Вложение: «{name}», {max(1, len(data) // 1024)} КБ — прикрепится к каждому письму.")
    return (name, data, mime), ""


# ----------------------------------------------------------------- письма ---

def _clean_header(value):
    """Убирает переносы строк (Alt+Enter в Excel) и лишние пробелы —
    заголовки письма не могут их содержать."""
    return " ".join(str(value or "").split())


def build_message(login, sender_name, to_addr, subject, text, link="", attachment=None, signature=""):
    msg = EmailMessage()
    sender_name = _clean_header(sender_name)
    if sender_name:
        msg["From"] = formataddr((str(Header(sender_name, "utf-8")), login))
    else:
        msg["From"] = login
    msg["To"] = to_addr
    msg["Subject"] = _clean_header(subject)
    msg["Date"] = formatdate(localtime=True)
    text = (text or "").rstrip()
    link = " ".join(str(link or "").split())
    if link:
        if "://" not in link:
            link = "https://" + link
        text += "\n\n" + link
    signature = str(signature or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if signature:
        text += "\n\n" + signature
    msg.set_content(text, charset="utf-8", cte="quoted-printable")
    if attachment:
        name, data, mime = attachment
        maintype, _, subtype = (mime or "").partition("/")
        if not maintype or not subtype:
            maintype, subtype = "application", "octet-stream"
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return msg


LIST_DRAFTS_RE = re.compile(r'\([^)]*\\Drafts[^)]*\)\s+"[^"]*"\s+"?([^"]+?)"?\s*$')


def find_drafts_folder(imap):
    """Ищет папку черновиков по флагу \\Drafts, иначе 'Drafts'.

    Ответ сервера вида: (\\HasNoChildren \\Drafts) "|" Drafts
    Разделитель у Яндекса — "|", у Gmail "/" — парсим по RFC, а не строкой.
    """
    try:
        typ, boxes = imap.list()
        if typ == "OK" and boxes:
            for box in boxes:
                line = box.decode("utf-8", "replace") if isinstance(box, bytes) else box
                m = LIST_DRAFTS_RE.search(line)
                if m and m.group(1):
                    return m.group(1)
    except Exception:
        pass
    return "Drafts"


def decode_imap_utf7(name):
    """Декодирует modified UTF-7 имена папок IMAP — только для красивого
    вывода в журнал (на сервер имя отправляется в исходном виде).
    Пример: '&BCcENQRABD0EPgQyBDgEOgQ4-' -> 'Черновики'."""
    out, i = [], 0
    while i < len(name):
        if name[i] != "&":
            out.append(name[i])
            i += 1
            continue
        j = name.find("-", i)
        if j == -1:
            out.append(name[i:])
            break
        chunk = name[i + 1:j]
        if not chunk:
            out.append("&")
        else:
            b64 = chunk.replace(",", "/")
            b64 += "=" * (-len(b64) % 4)
            try:
                out.append(base64.b64decode(b64).decode("utf-16-be"))
            except Exception:
                out.append(name[i:j + 1])
        i = j + 1
    return "".join(out)


def _append_draft(imap, folder, date, data):
    """Сохраняет письмо в папку черновиков.

    Флаг сообщения — \\Draft (RFC 3501); \\Drafts — это атрибут папки,
    Яндекс отклоняет его в APPEND с 'Command syntax error'.
    imaplib на ответ BAD бросает исключение — ловим и пробуем без флага.
    """
    for flags in ("\\Draft", ""):
        try:
            typ, resp = imap.append(f'"{folder}"', flags, date, data)
        except imaplib.IMAP4.error as e:
            typ, resp = "BAD", str(e)
        if typ == "OK":
            return typ, resp
    return typ, resp


def check_login(login, password):
    """Проверяет логин/пароль приложения. Бросает исключение при ошибке."""
    socket.setdefaulttimeout(30)
    try:
        imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
        try:
            imap.login(login, password)
        finally:
            try:
                imap.logout()
            except Exception:
                pass
    finally:
        socket.setdefaulttimeout(None)


def create_drafts(login, password, sender_name, recipients, default_subject, log, progress, link="", signature=""):
    attachment, text_link = prepare_attachment(link, log)
    socket.setdefaulttimeout(60)
    try:
        imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    except (OSError, imaplib.IMAP4.error) as e:
        raise RuntimeError(CONN_ERROR_TEXT.format(err=e))
    try:
        try:
            imap.login(login, password)
        except imaplib.IMAP4.abort as e:
            raise RuntimeError(CONN_ERROR_TEXT.format(err=e))
        except imaplib.IMAP4.error:
            raise RuntimeError(AUTH_ERROR_TEXT)
        folder = find_drafts_folder(imap)
        log(f"Папка черновиков: {decode_imap_utf7(folder)}")
        ok = 0
        for i, r in enumerate(recipients, 1):
            try:
                msg = build_message(
                    login, sender_name, r["email"], _subject_for(r, default_subject),
                    r["text"], text_link, attachment, signature,
                )
                data = msg.as_bytes()
                date = imaplib.Time2Internaldate(time.time())
                typ, resp = _append_draft(imap, folder, date, data)
                if typ == "OK":
                    ok += 1
                    log(f"[{i}/{len(recipients)}] черновик для {r['email']} — OK")
                else:
                    log(f"[{i}/{len(recipients)}] {r['email']} — ошибка: {resp}")
            except Exception as e:
                log(f"[{i}/{len(recipients)}] {r['email']} — ошибка: {e}")
            progress(i)
        try:
            imap.logout()
        except Exception:
            pass
        return ok
    finally:
        socket.setdefaulttimeout(None)


def _subject_for(recipient, default_subject):
    return recipient["subject"] or default_subject


def send_letters(login, password, sender_name, recipients, default_subject, log, progress, link="", signature=""):
    attachment, text_link = prepare_attachment(link, log)
    socket.setdefaulttimeout(60)
    try:
        smtp = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT)
    except (OSError, smtplib.SMTPException) as e:
        raise RuntimeError(CONN_ERROR_TEXT.format(err=e))
    try:
        try:
            smtp.login(login, password)
        except smtplib.SMTPAuthenticationError:
            raise RuntimeError(AUTH_ERROR_TEXT)
        except (smtplib.SMTPException, OSError) as e:
            raise RuntimeError(CONN_ERROR_TEXT.format(err=e))
        ok = 0
        for i, r in enumerate(recipients, 1):
            try:
                msg = build_message(
                    login, sender_name, r["email"], _subject_for(r, default_subject),
                    r["text"], text_link, attachment, signature,
                )
                smtp.send_message(msg, from_addr=login, to_addrs=[r["email"]])
                ok += 1
                log(f"[{i}/{len(recipients)}] отправлено: {r['email']} — OK")
            except Exception as e:
                log(f"[{i}/{len(recipients)}] {r['email']} — ошибка: {e}")
            progress(i)
            if i < len(recipients):
                time.sleep(1)  # пауза между письмами, чтобы не словить антиспам
        try:
            smtp.quit()
        except Exception:
            pass
        return ok
    finally:
        socket.setdefaulttimeout(None)
