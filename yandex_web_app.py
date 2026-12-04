# -*- coding: utf-8 -*-
"""
Веб-версия: запускается на компьютере, интерфейс открывается в браузере.
С этого же Wi-Fi к ней можно подключиться с iPad/телефона/другого компьютера.

Запуск:  python yandex_web_app.py   (или готовый YandexDraftsWeb / .exe / .app)
Остановка: кнопка «Выключить сервер» на странице, Ctrl+C или закрыть окно.
"""

import base64
import hmac
import imaplib
import json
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
    check_login,
    create_drafts,
    load_recipients,
    send_letters,
)

STATE = {
    "recipients": [],
    "filename": "",
    "running": False,
    "log": [],
    "done": 0,
    "total": 0,
    "finished": False,
    "error": "",
}
LOCK = threading.Lock()
LAN_IP = "127.0.0.1"

# Для публикации в интернете: пароль на вход (логин любой) и адрес привязки.
# Локально переменные не задаются — программа работает без пароля, как раньше.
ACCESS_PASSWORD = os.environ.get("ACCESS_PASSWORD", "")
BIND_HOST = os.environ.get("BIND_HOST", "0.0.0.0")

PAGE = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Яндекс Почта: черновики и рассылка</title>
<style>
 body{font-family:-apple-system,'Segoe UI',Arial,sans-serif;max-width:640px;margin:20px auto;padding:0 14px;color:#222}
 h1{font-size:20px}
 label{display:block;margin:10px 0 4px;font-size:14px}
 input[type=text],input[type=password],textarea{width:100%;padding:8px;border:1px solid #bbb;border-radius:6px;box-sizing:border-box;font-size:15px;font-family:inherit}
 .hint{font-size:12px;color:#777;margin-top:2px}
 button{padding:11px 14px;border:0;border-radius:6px;background:#fc3f1d;color:#fff;font-size:15px;cursor:pointer}
 button.secondary{background:#555}
 button:disabled{opacity:.5}
 .row{display:flex;gap:8px;margin-top:14px}
 .row button{flex:1}
 #bar{height:8px;background:#eee;border-radius:4px;margin:14px 0 8px;overflow:hidden}
 #fill{height:100%;width:0;background:#fc3f1d;transition:width .3s}
 #log{background:#111;color:#c8f0c8;font:12px/1.5 Menlo,Consolas,monospace;padding:10px;border-radius:6px;height:220px;overflow:auto;white-space:pre-wrap}
 #fileinfo{font-size:13px;margin-top:6px;color:#2a7d2a}
 #foot{margin:16px 0 30px;font-size:13px;color:#555}
</style>
</head>
<body>
<h1>Черновики и отправка по таблице — Яндекс Почта</h1>

<label>Почта (логин)</label>
<input id="login" type="text" autocapitalize="off" autocomplete="username">
<label>Пароль приложения</label>
<input id="password" type="password" autocomplete="current-password">
<div class="hint">Не обычный пароль! Создаётся тут: id.yandex.ru &rarr; Безопасность &rarr; Пароли приложений</div>

<label>Ваше имя (необязательно)</label>
<input id="name" type="text">
<label>Тема (если нет в файле)</label>
<input id="subject" type="text">
<label>Ссылка на файл с Яндекс Диска (необязательно)</label>
<input id="link" type="text" placeholder="https://disk.yandex.ru/...">
<div class="hint">Файл прикрепится к каждому письму как вложение (до 15 МБ; больший — добавится ссылкой в текст). На Диске должен быть включён доступ по ссылке.</div>

<label>Подпись (необязательно)</label>
<textarea id="signature" rows="3" placeholder="С уважением,&#10;Илья Липаков&#10;Eco Friendly Fest 2027"></textarea>
<div class="hint">Добавится в конец каждого письма.</div>

<label>Файл с таблицей (.xlsx или .csv)</label>
<input id="file" type="file" accept=".xlsx,.csv">
<div id="fileinfo"></div>

<div class="row">
  <button class="secondary" id="check" onclick="checkLogin()">Проверить вход</button>
</div>
<div class="row">
  <button id="drafts" onclick="startJob('drafts')">Создать черновики</button>
  <button id="send" onclick="startJob('send')">Отправить письма</button>
</div>
<div id="bar"><div id="fill"></div></div>
<div id="log"></div>

<div id="foot">
  Этот же интерфейс с iPad/телефона (та же Wi-Fi сеть): <b>%%LAN_URL%%</b><br>
  <button class="secondary" style="margin-top:10px" onclick="shutdown()">Выключить сервер</button>
</div>

<script>
var polling = null, logShown = 0, recipientsLoaded = false;

function setButtons(dis){
  ['drafts','send','check'].forEach(function(id){ document.getElementById(id).disabled = dis; });
}

function appendLog(lines){
  var el = document.getElementById('log');
  for(var i = logShown; i < lines.length; i++){ el.textContent += lines[i] + "\\n"; }
  logShown = lines.length;
  el.scrollTop = el.scrollHeight;
}

async function refresh(){
  try {
    var r = await fetch('/api/status');
    var s = await r.json();
    appendLog(s.log);
    if(s.total){ document.getElementById('fill').style.width = Math.round(100 * s.done / s.total) + '%'; }
    if(!s.running && polling){ clearInterval(polling); polling = null; setButtons(false); }
  } catch(e) {}
}

document.getElementById('file').addEventListener('change', async function(e){
  var f = e.target.files[0];
  if(!f) return;
  var info = document.getElementById('fileinfo');
  info.textContent = 'Загружаю…';
  try {
    var buf = await f.arrayBuffer();
    var r = await fetch('/api/upload', {method:'POST', headers:{'X-Filename': encodeURIComponent(f.name)}, body: buf});
    var s = await r.json();
    if(s.ok){
      recipientsLoaded = true;
      info.textContent = 'Файл загружен: адресов — ' + s.count + (s.skipped ? ', пропущено строк: ' + s.skipped : '');
    } else {
      recipientsLoaded = false;
      info.textContent = 'Ошибка: ' + s.error;
    }
  } catch(e2) {
    recipientsLoaded = false;
    info.textContent = 'Ошибка загрузки файла';
  }
  refresh();
});

function creds(){
  return {
    login: document.getElementById('login').value,
    password: document.getElementById('password').value,
    sender_name: document.getElementById('name').value,
    subject: document.getElementById('subject').value,
    link: document.getElementById('link').value,
    signature: document.getElementById('signature').value
  };
}

async function checkLogin(){
  var r = await fetch('/api/check', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(creds())});
  var s = await r.json();
  alert(s.ok ? 'Вход выполнен успешно — логин и пароль приложения подходят.' : s.error);
}

async function startJob(mode){
  if(!recipientsLoaded){ alert('Сначала выберите файл с таблицей'); return; }
  if(mode === 'send' && !confirm('Письма будут отправлены реальным получателям. Продолжить?')) return;
  var body = creds();
  body.mode = mode;
  var r = await fetch('/api/start', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  var s = await r.json();
  if(!s.ok){ alert(s.error); return; }
  document.getElementById('fill').style.width = '0';
  logShown = 0;
  document.getElementById('log').textContent = '';
  setButtons(true);
  polling = setInterval(refresh, 1000);
  refresh();
}

async function shutdown(){
  if(!confirm('Остановить сервер? Страница перестанет работать.')) return;
  try { await fetch('/api/shutdown', {method:'POST'}); } catch(e) {}
  document.body.innerHTML = '<p style="font-family:sans-serif;max-width:600px;margin:40px auto">Сервер остановлен — это окно можно закрыть.</p>';
}

refresh();
</script>
</body>
</html>
"""


def _shutdown_and_exit(server):
    time.sleep(0.3)
    try:
        server.shutdown()
    except Exception:
        pass
    os._exit(0)  # гарантированно завершаем процесс (иначе на Mac может зависнуть)


def _job(mode, login, password, sender_name, subject, link, signature, recipients):
    def log(msg):
        with LOCK:
            STATE["log"].append(str(msg))

    def progress(i):
        with LOCK:
            STATE["done"] = i

    title = "Создание черновиков" if mode == "drafts" else "Отправка писем"
    log(f"— {title}: {len(recipients)} шт., аккаунт {login} —")
    try:
        func = create_drafts if mode == "drafts" else send_letters
        ok = func(login, password, sender_name, recipients, subject, log, progress, link, signature)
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
    server_version = "YandexDraftsWeb/1.0"

    def log_message(self, *args):  # не засоряем консоль
        pass

    def _json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _html(self, text):
        data = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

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

    def do_GET(self):
        if not self._check_auth():
            return
        path = urlparse(self.path).path
        if path == "/":
            url = f"http://{LAN_IP}:{self.server.server_address[1]}"
            self._html(PAGE.replace("%%LAN_URL%%", url))
        elif path == "/api/status":
            with LOCK:
                snap = {
                    "running": STATE["running"],
                    "done": STATE["done"],
                    "total": STATE["total"],
                    "log": list(STATE["log"]),
                    "loaded": len(STATE["recipients"]),
                    "filename": STATE["filename"],
                    "finished": STATE["finished"],
                    "error": STATE["error"],
                }
            self._json(snap)
        else:
            self.send_error(404)

    def do_POST(self):
        if not self._check_auth():
            return
        path = urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 20 * 1024 * 1024:
            self._json({"ok": False, "error": "Файл слишком большой"}, 413)
            return
        body = self.rfile.read(length)
        if path == "/api/upload":
            self._upload(body)
        elif path == "/api/start":
            self._start(body)
        elif path == "/api/check":
            self._check(body)
        elif path == "/api/shutdown":
            self._json({"ok": True})
            threading.Thread(target=_shutdown_and_exit, args=(self.server,), daemon=True).start()
        else:
            self.send_error(404)

    def _upload(self, body):
        fname = unquote(self.headers.get("X-Filename", "table.csv"))
        ext = Path(fname).suffix.lower()
        if ext not in (".xlsx", ".xlsm", ".csv"):
            self._json({"ok": False, "error": "Поддерживаются файлы .xlsx и .csv"})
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
        self._json({"ok": True, "count": len(recipients), "skipped": skipped})

    def _start(self, body):
        try:
            params = json.loads(body.decode("utf-8"))
        except Exception:
            self._json({"ok": False, "error": "Некорректный запрос"})
            return
        login = (params.get("login") or "").strip()
        password = (params.get("password") or "").strip().replace(" ", "")
        mode = params.get("mode")
        if "@" not in login:
            self._json({"ok": False, "error": "Введите адрес почты (логин)"})
            return
        if not password:
            self._json({"ok": False, "error": "Введите пароль приложения"})
            return
        if mode not in ("drafts", "send"):
            self._json({"ok": False, "error": "Неизвестный режим"})
            return
        with LOCK:
            if STATE["running"]:
                self._json({"ok": False, "error": "Уже выполняется другая задача"})
                return
            recipients = list(STATE["recipients"])
            if not recipients:
                self._json({"ok": False, "error": "Сначала загрузите файл с таблицей"})
                return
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
                (params.get("link") or "").strip(),
                (params.get("signature") or "").strip(),
                recipients,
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
    global LAN_IP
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

    LAN_IP = lan_ip()
    port = server.server_address[1]
    print("=" * 60)
    print("Сервер запущен. НЕ закрывайте это окно, пока работаете.")
    print()
    print(f"  На этом компьютере:  http://127.0.0.1:{port}")
    print(f"  С iPad/телефона (та же Wi-Fi сеть):  http://{LAN_IP}:{port}")
    print()
    print("Остановка: кнопка «Выключить сервер» на странице,")
    print("Ctrl+C или просто закройте окно.")
    print("=" * 60)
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
