# -*- coding: utf-8 -*-
"""
Оконная версия (для Windows и Mac): черновики и отправка писем через
Яндекс Почту по таблице адресатов. Вся логика — в mail_core.py.

Для входа нужен ПАРОЛЬ ПРИЛОЖЕНИЯ Яндекса (не обычный пароль):
id.yandex.ru -> Безопасность -> Пароли приложений -> создать для "Почта".
"""

import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from mail_core import create_drafts, load_recipients, send_letters


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Яндекс Почта: черновики и отправка по таблице")
        self.geometry("700x780")
        self.minsize(640, 700)

        self.recipients = []
        self.file_path = tk.StringVar()
        self.login = tk.StringVar()
        self.password = tk.StringVar()
        self.sender_name = tk.StringVar()
        self.subject = tk.StringVar()
        self.link = tk.StringVar()

        pad = {"padx": 10, "pady": 4}
        frm = ttk.Frame(self)
        frm.pack(fill="x", **pad)
        frm.columnconfigure(1, weight=1)

        ttk.Label(frm, text="Почта (логин):").grid(row=0, column=0, sticky="w")
        ttk.Entry(frm, textvariable=self.login, width=40).grid(row=0, column=1, sticky="ew")

        ttk.Label(frm, text="Пароль приложения:").grid(row=1, column=0, sticky="w")
        ttk.Entry(frm, textvariable=self.password, show="*", width=40).grid(row=1, column=1, sticky="ew")
        ttk.Label(
            frm,
            text="Не обычный пароль! Создаётся тут: id.yandex.ru → Безопасность → Пароли приложений",
            foreground="#666",
        ).grid(row=2, column=0, columnspan=2, sticky="w")

        ttk.Label(frm, text="Ваше имя (необязательно):").grid(row=3, column=0, sticky="w")
        ttk.Entry(frm, textvariable=self.sender_name, width=40).grid(row=3, column=1, sticky="ew")

        ttk.Label(frm, text="Тема (если нет в файле):").grid(row=4, column=0, sticky="w")
        ttk.Entry(frm, textvariable=self.subject, width=40).grid(row=4, column=1, sticky="ew")

        ttk.Label(frm, text="Ссылка на файл с Диска\n(необязательно):").grid(row=5, column=0, sticky="w")
        ttk.Entry(frm, textvariable=self.link, width=40).grid(row=5, column=1, sticky="ew")
        ttk.Label(
            frm,
            text="Файл прикрепится к каждому письму (до 15 МБ; больший — добавится ссылкой).\nНужен доступ по ссылке на Диске.",
            foreground="#666",
        ).grid(row=6, column=0, columnspan=2, sticky="w")

        ttk.Label(frm, text="Подпись (в конец\nкаждого письма):").grid(row=7, column=0, sticky="nw")
        self.signature_text = tk.Text(frm, height=4, width=40, font="TkDefaultFont", wrap="word")
        self.signature_text.grid(row=7, column=1, sticky="ew")

        ttk.Label(frm, text="Файл с таблицей:").grid(row=8, column=0, sticky="w")
        file_row = ttk.Frame(frm)
        file_row.grid(row=8, column=1, sticky="ew")
        file_row.columnconfigure(0, weight=1)
        ttk.Entry(file_row, textvariable=self.file_path, state="readonly").grid(
            row=0, column=0, sticky="ew"
        )
        ttk.Button(file_row, text="Выбрать…", command=self.choose_file).grid(row=0, column=1, padx=(6, 0))

        btns = ttk.Frame(self)
        btns.pack(fill="x", **pad)
        self.btn_drafts = ttk.Button(btns, text="Создать черновики", command=self.on_create_drafts)
        self.btn_drafts.pack(side="left", expand=True, fill="x", padx=(0, 4))
        self.btn_send = ttk.Button(btns, text="Отправить письма", command=self.on_send)
        self.btn_send.pack(side="left", expand=True, fill="x", padx=(4, 0))

        self.progress = ttk.Progressbar(self, mode="determinate")
        self.progress.pack(fill="x", **pad)

        self.log_box = scrolledtext.ScrolledText(self, height=12, state="disabled", wrap="word")
        self.log_box.pack(fill="both", expand=True, **pad)

        self.log("Выберите файл (.xlsx или .csv): колонка с адресом и колонка с текстом письма. "
                 "Тема, имя, ссылка и подпись — необязательны.")

    # ----- helpers -----
    def log(self, msg):
        def _append():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", msg + "\n")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        self.after(0, _append)

    def set_progress(self, value, maximum=None):
        def _set():
            if maximum is not None:
                self.progress.configure(maximum=maximum)
            self.progress.configure(value=value)

        self.after(0, _set)

    def set_busy(self, busy):
        state = "disabled" if busy else "normal"
        self.btn_drafts.configure(state=state)
        self.btn_send.configure(state=state)

    def choose_file(self):
        path = filedialog.askopenfilename(
            title="Выберите таблицу",
            filetypes=[("Таблицы", "*.xlsx *.csv"), ("Все файлы", "*.*")],
        )
        if not path:
            return
        try:
            self.recipients, skipped = load_recipients(path)
        except Exception as e:
            messagebox.showerror("Ошибка чтения файла", str(e))
            return
        self.file_path.set(path)
        self.set_progress(0)
        self.log(f"Файл загружен: найдено адресов — {len(self.recipients)}"
                 + (f", пропущено строк без корректного адреса — {skipped}" if skipped else ""))

    def validate(self):
        login = self.login.get().strip()
        password = self.password.get().strip().replace(" ", "")
        if not login or "@" not in login:
            messagebox.showwarning("Нет данных", "Введите адрес почты (логин).")
            return None
        if not password:
            messagebox.showwarning("Нет данных", "Введите пароль приложения.")
            return None
        if not self.recipients:
            messagebox.showwarning("Нет данных", "Сначала выберите файл с таблицей.")
            return None
        signature = self.signature_text.get("1.0", "end-1c").strip()
        return (login, password, self.sender_name.get().strip(),
                self.subject.get().strip(), self.link.get().strip(), signature)

    def run_job(self, job, title):
        data = self.validate()
        if not data:
            return
        login, password, sender_name, subject, link, signature = data
        total = len(self.recipients)
        self.set_busy(True)
        self.set_progress(0, total)
        self.log(f"— {title}: {total} шт., аккаунт {login} —")

        def worker():
            try:
                ok = job(
                    login, password, sender_name, self.recipients, subject,
                    self.log, lambda i: self.set_progress(i), link, signature,
                )
                self.log(f"Готово: успешно {ok} из {total}.")
                self.after(0, lambda: messagebox.showinfo(title, f"Готово: успешно {ok} из {total}."))
            except Exception as e:
                self.log(f"ОШИБКА: {e}")
                self.after(0, lambda: messagebox.showerror(title, str(e)))
            finally:
                self.after(0, lambda: self.set_busy(False))

        threading.Thread(target=worker, daemon=True).start()

    def on_create_drafts(self):
        self.run_job(create_drafts, "Создание черновиков")

    def on_send(self):
        if not self.recipients:
            self.validate()
            return
        if not messagebox.askyesno(
            "Отправка писем",
            f"Будет отправлено {len(self.recipients)} писем реальным получателям. Продолжить?",
        ):
            return
        self.run_job(send_letters, "Отправка писем")


if __name__ == "__main__":
    App().mainloop()
