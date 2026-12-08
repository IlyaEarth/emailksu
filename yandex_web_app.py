# -*- coding: utf-8 -*-
"""
Веб-версия «Рассылки»: бэкенд на стандартной библиотеке Python.
Раздаёт React-интерфейс из папки static/ и API для работы с Яндекс Почтой.

Запуск:  python yandex_web_app.py
Настройки через переменные окружения:
  ACCESS_PASSWORD — пароль на вход (если задан; логин любой)
  BIND_HOST       — адрес привязки (по умолчанию 0.0.0.0; за nginx — 127.0.0.1)
"""

import base64
import hmac
import imaplib
import json
import mimetypes
import os
import socket
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from mail_core import (
    AUTH_ERROR_TEXT,
    CONN_ERROR_TEXT,
    MAX_ATTACH_SIZE,
    check_login,
    create_drafts,
    generate_letter,
    load_recipients,
    render_template,
    send_letters,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

VERSION = "2.2"

STATE = {
    "recipients": [],
    "filename": "",
    "attachment": None,       # (имя, байты, mime) или None
    "running": False,
    "log": [],
    "done": 0,
    "total": 0,
    "finished": False,
    "error": "",
}
LOCK = threading.Lock()

ACCESS_PASSWORD = os.environ.get("ACCESS_PASSWORD", "")
BIND_HOST = os.environ.get("BIND_HOST", "0.0.0.0")

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}


def _shutdown_and_exit(server):
    time.sleep(0.3)
    try:
        server.shutdown()
    except Exception:
        pass
    os._exit(0)  # гарантированно завершаем процесс


def _job(mode, login, password, sender_name, subject, signature, attachment, recipients,
         use_template, template):
    def log(msg):
        with LOCK:
            STATE["log"].append(str(msg))

    def progress(i):
        with LOCK:
            STATE["done"] = i

    if use_template:
        recipients = [dict(r, text=render_template(template, r)) for r in recipients]
        log("Текст писем — из ИИ-шаблона (одинаковый для всех).")

    title = "Создание черновиков" if mode == "drafts" else "Отправка писем"
    log(f"— {title}: {len(recipients)} шт., аккаунт {login} —")
    try:
        func = create_drafts if mode == "drafts" else send_letters
        ok = func(login, password, sender_name, recipients, subject, log, progress,
                  attachment, signature)
        log(f"Готово: успешно {ok} из {len(recipients)}.")
    except Exception as e:
        log(f"ОШИБКА: {e}")
        with LOCK:
            STATE["error"] = str(e)
    finally:
        with LOCK:
            STATE["running"] = False
            STATE["finished"] = True


class Handler(BaseHTTPRequestHandler):
    server_version = "Rassylka/2.0"

    def log_message(self, *args):  # не засоряем консоль
        pass

    # ----- служебное -----
    def _check_auth(self):
        """Если задан ACCESS_PASSWORD — требуем вход (Basic Auth, логин любой)."""
        if not ACCESS_PASSWORD:
            return True
        hdr = self.headers.get("Authorization", "")
        if hdr.startswith("Basic "):
            try:
                decoded = base64.b64decode(hdr[6:]).decode("utf-8", "replace")
                _, _, pwd = decoded.partition(":")
                if hmac.compare_digest(pwd.encode("utf-8"), ACCESS_PASSWORD.encode("utf-8")):
                    return True
            except Exception:
                pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Rassylka", charset="UTF-8"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def _json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _static(self, path):
        if path in ("/", ""):
            path = "/index.html"
        rel = path.lstrip("/")
        file = (STATIC_DIR / rel).resolve()
        try:
            file.relative_to(STATIC_DIR.resolve())
        except ValueError:
            self.send_error(403)
            return
        if not file.is_file():
            file = STATIC_DIR / "index.html"  # SPA: неизвестные пути -> index
            if not file.is_file():
                self.send_error(404)
                return
        data = file.read_bytes()
        ctype = CONTENT_TYPES.get(file.suffix.lower(), "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if file.suffix.lower() in (".js", ".css", ".woff2", ".png", ".svg"):
            self.send_header("Cache-Control", "max-age=86400")
        self.end_headers()
        self.wfile.write(data)

    # ----- маршруты -----
    def do_GET(self):
        if not self._check_auth():
            return
        path = urlparse(self.path).path
        if path == "/api/status":
            with LOCK:
                att = STATE["attachment"]
                snap = {
                    "version": VERSION,
                    "running": STATE["running"],
                    "done": STATE["done"],
                    "total": STATE["total"],
                    "log": list(STATE["log"]),
                    "loaded": len(STATE["recipients"]),
                    "filename": STATE["filename"],
                    "attachment_name": att[0] if att else "",
                    "attachment_size": len(att[1]) if att else 0,
                    "finished": STATE["finished"],
                    "error": STATE["error"],
                }
            self._json(snap)
        elif path.startswith("/api/"):
            self.send_error(404)
        else:
            self._static(path)

    def do_POST(self):
        if not self._check_auth():
            return
        path = urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 25 * 1024 * 1024:
            self._json({"ok": False, "error": "Файл слишком большой (максимум 15 МБ)"}, 413)
            return
        body = self.rfile.read(length)
        if path == "/api/upload":
            self._upload_table(body)
        elif path == "/api/generate":
            self._generate(body)
        elif path == "/api/upload_attachment":
            self._upload_attachment(body)
        elif path == "/api/clear_attachment":
            with LOCK:
                STATE["attachment"] = None
            self._json({"ok": True})
        elif path == "/api/start":
            self._start(body)
        elif path == "/api/check":
            self._check(body)
        elif path == "/api/shutdown":
            self._json({"ok": True})
            threading.Thread(target=_shutdown_and_exit, args=(self.server,), daemon=True).start()
        else:
            self.send_error(404)

    # ----- обработчики -----
    def _upload_table(self, body):
        fname = unquote(self.headers.get("X-Filename", "table.csv"))
        ext = Path(fname).suffix.lower()
        if ext not in (".xlsx", ".xlsm", ".csv"):
            self._json({"ok": False, "error": "Таблица должна быть .xlsx или .csv"})
            return
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=ext)
        try:
            tmp.write(body)
            tmp.close()
            recipients, skipped = load_recipients(tmp.name)
        except Exception as e:
            self._json({"ok": False, "error": str(e)})
            return
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass
        with LOCK:
            STATE["recipients"] = recipients
            STATE["filename"] = fname
        has_text = any(r["text"] for r in recipients)
        self._json({"ok": True, "count": len(recipients), "skipped": skipped,
                    "has_text": has_text})

    def _upload_attachment(self, body):
        fname = unquote(self.headers.get("X-Filename", "file"))
        if not body:
            self._json({"ok": False, "error": "Пустой файл"})
            return
        if len(body) > MAX_ATTACH_SIZE:
            self._json({"ok": False,
                        "error": f"Файл больше {MAX_ATTACH_SIZE // 1024 // 1024} МБ — "
                                 f"почта такое вложение не пропустит"})
            return
        mime = mimetypes.guess_type(fname)[0] or "application/octet-stream"
        with LOCK:
            STATE["attachment"] = (fname, body, mime)
        self._json({"ok": True, "name": fname, "size": len(body)})

    def _generate(self, body):
        try:
            params = json.loads(body.decode("utf-8"))
        except Exception:
            self._json({"ok": False, "error": "Некорректный запрос"})
            return
        prompt = (params.get("prompt") or "").strip()
        if not prompt:
            self._json({"ok": False, "error": "Опишите, о чём должно быть письмо"})
            return
        try:
            text = generate_letter(prompt)
        except Exception as e:
            self._json({"ok": False, "error": str(e)})
            return
        self._json({"ok": True, "text": text})

    def _start(self, body):
        try:
            params = json.loads(body.decode("utf-8"))
        except Exception:
            self._json({"ok": False, "error": "Некорректный запрос"})
            return
        login = (params.get("login") or "").strip()
        password = (params.get("password") or "").strip().replace(" ", "")
        mode = params.get("mode")
        use_template = bool(params.get("use_template"))
        template = (params.get("template") or "").strip()
        if "@" not in login:
            self._json({"ok": False, "error": "Введите адрес почты (логин)"})
            return
        if not password:
            self._json({"ok": False, "error": "Введите пароль приложения"})
            return
        if mode not in ("drafts", "send"):
            self._json({"ok": False, "error": "Неизвестный режим"})
            return
        if use_template and not template:
            self._json({"ok": False, "error": "Шаблон пуст — сгенерируйте письмо ИИ"})
            return
        with LOCK:
            if STATE["running"]:
                self._json({"ok": False, "error": "Уже выполняется другая задача"})
                return
            recipients = list(STATE["recipients"])
            if not recipients:
                self._json({"ok": False, "error": "Сначала загрузите файл с таблицей"})
                return
            if not use_template and not any(r["text"] for r in recipients):
                self._json({"ok": False, "error": "В таблице нет колонки с текстом — "
                             "сгенерируйте письмо ИИ или добавьте колонку с текстом"})
                return
            attachment = STATE["attachment"]
            STATE.update(
                running=True, log=[], done=0, total=len(recipients), finished=False, error=""
            )
        threading.Thread(
            target=_job,
            args=(
                mode,
                login,
                password,
                (params.get("sender_name") or "").strip(),
                (params.get("subject") or "").strip(),
                (params.get("signature") or "").strip(),
                attachment,
                recipients,
                use_template,
                template,
            ),
            daemon=True,
        ).start()
        self._json({"ok": True})

    def _check(self, body):
        try:
            params = json.loads(body.decode("utf-8"))
        except Exception:
            self._json({"ok": False, "error": "Некорректный запрос"})
            return
        login = (params.get("login") or "").strip()
        password = (params.get("password") or "").strip().replace(" ", "")
        if "@" not in login or not password:
            self._json({"ok": False, "error": "Введите логин и пароль приложения"})
            return
        try:
            check_login(login, password)
        except imaplib.IMAP4.abort as e:
            self._json({"ok": False, "error": CONN_ERROR_TEXT.format(err=e)})
            return
        except imaplib.IMAP4.error:
            self._json({"ok": False, "error": AUTH_ERROR_TEXT})
            return
        except Exception as e:
            self._json({"ok": False, "error": f"Нет связи с сервером Яндекса: {e}"})
            return
        self._json({"ok": True})


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def main():
    if not (STATIC_DIR / "index.html").is_file():
        print("ВНИМАНИЕ: не найдена папка static с интерфейсом.")
        print("Соберите фронтенд: cd frontend && npm install && npm run build")
    server = None
    for port in (8000, 8080, 8765):
        try:
            server = ThreadingHTTPServer((BIND_HOST, port), Handler)
            break
        except OSError:
            continue
    if server is None:
        print("Не удалось найти свободный порт (пробовал 8000, 8080, 8765).")
        sys.exit(1)

    port = server.server_address[1]
    print("=" * 60)
    print("Сервер запущен. НЕ закрывайте это окно, пока работаете.")
    print(f"  На этом компьютере:  http://127.0.0.1:{port}")
    print(f"  С iPad/телефона (та же Wi-Fi сеть):  http://{lan_ip()}:{port}")
    print("Остановка: Ctrl+C или просто закройте окно.")
    print("=" * 60)
    if not ACCESS_PASSWORD:
        t = threading.Timer(0.5, lambda: webbrowser.open(f"http://127.0.0.1:{port}"))
        t.daemon = True
        t.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    print("Сервер остановлен.")


if __name__ == "__main__":
    main()
