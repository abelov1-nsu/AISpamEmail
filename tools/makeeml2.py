"""
EML Dataset Workbench
Локальная мастерская для создания .eml-писем и датасетов
с посегментной разметкой текста, созданного ИИ.

Требования:
    Python 3.9+
    pip install requests

Приложение создаёт файлы локально и никогда не отправляет письма.
"""

import json
import mimetypes
import os
import re
import stat
import threading
import uuid
import webbrowser
from datetime import datetime, timezone
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate, getaddresses, make_msgid
from html.parser import HTMLParser
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import requests


APP_NAME = "EML Dataset Workbench"
AI_OPEN = "<AI>"
AI_CLOSE = "</AI>"
IMAGE_RE = re.compile(r"\[\[IMAGE:(.+?)\]\]", re.IGNORECASE)
AI_TAG_RE = re.compile(r"</?AI>", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Всплывающие подсказки
# ---------------------------------------------------------------------------

class ToolTip:
    """Небольшая всплывающая подсказка для виджетов Tkinter."""

    def __init__(self, widget, text, delay=550):
        self.widget = widget
        self.text = text
        self.delay = delay
        self.window = None
        self.after_id = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        if self.text:
            self.after_id = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self.after_id is not None:
            try:
                self.widget.after_cancel(self.after_id)
            except tk.TclError:
                pass
            self.after_id = None

    def _show(self):
        self.after_id = None
        if self.window is not None or not self.text:
            return
        try:
            x = self.widget.winfo_rootx() + 12
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 5
            self.window = tk.Toplevel(self.widget)
            self.window.wm_overrideredirect(True)
            self.window.wm_geometry(f"+{x}+{y}")
            label = ttk.Label(
                self.window, text=self.text, justify="left",
                wraplength=420, padding=8, relief="solid", borderwidth=1
            )
            label.pack()
        except tk.TclError:
            self.window = None

    def _hide(self, _event=None):
        self._cancel()
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None


# ---------------------------------------------------------------------------
# Работа с разметкой и текстом
# ---------------------------------------------------------------------------

def split_ai_segments(value):
    """
    Возвращает список сегментов вида {"text": ..., "ai": bool}.
    Некорректная последовательность тегов считается ошибкой валидации,
    но текст при этом всё равно можно разобрать для предварительного просмотра.
    """
    value = value or ""
    segments = []
    cursor = 0
    ai_state = False

    for match in AI_TAG_RE.finditer(value):
        fragment = value[cursor:match.start()]
        if fragment:
            if segments and segments[-1]["ai"] == ai_state:
                segments[-1]["text"] += fragment
            else:
                segments.append({"text": fragment, "ai": ai_state})

        ai_state = match.group(0).upper() == AI_OPEN
        cursor = match.end()

    remainder = value[cursor:]
    if remainder:
        if segments and segments[-1]["ai"] == ai_state:
            segments[-1]["text"] += remainder
        else:
            segments.append({"text": remainder, "ai": ai_state})

    return segments or [{"text": "", "ai": False}]


def segments_to_text(segments):
    return "".join(part["text"] for part in segments)


def strip_ai_tags(value):
    return segments_to_text(split_ai_segments(value))


def ai_tag_errors(value):
    """Проверяет баланс и вложенность AI-тегов."""
    depth = 0
    errors = []
    for match in AI_TAG_RE.finditer(value or ""):
        if match.group(0).upper() == AI_OPEN:
            if depth:
                errors.append("Обнаружен вложенный тег <AI>.")
            depth += 1
        else:
            if depth == 0:
                errors.append("Обнаружен закрывающий </AI> без открывающего <AI>.")
            else:
                depth -= 1
    if depth:
        errors.append("Не закрыт тег <AI>.")
    return errors


def safe_filename(value, fallback="email"):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (value or "").strip())
    value = re.sub(r"\s+", "_", value)
    value = value.strip(" ._")
    return (value[:100] or fallback)


def html_from_annotated_text(value):
    """Преобразует текст с AI-тегами в безопасный HTML."""
    output = []
    cursor = 0
    ai_state = False
    for match in AI_TAG_RE.finditer(value or ""):
        fragment = value[cursor:match.start()]
        escaped = html_escape(fragment)
        output.append(escaped.replace("\n", "<br>\n"))
        if match.group(0).upper() == AI_OPEN:
            output.append('<span data-ai="true">')
            ai_state = True
        else:
            output.append("</span>")
            ai_state = False
        cursor = match.end()
    tail = html_escape((value or "")[cursor:])
    output.append(tail.replace("\n", "<br>\n"))
    if ai_state:
        output.append("</span>")
    return (
        '<!doctype html><html><head><meta charset="utf-8"></head>'
        '<body style="font-family: sans-serif; white-space: normal;">'
        + "".join(output) + "</body></html>"
    )


def html_escape(value):
    import html
    return html.escape(value, quote=True)


class PlainTextFromHTML(HTMLParser):
    """Извлекает текст из HTML, сохраняя пометки AI и встроенные изображения."""

    BLOCKS = {
        "address", "article", "blockquote", "div", "footer",
        "h1", "h2", "h3", "h4", "header", "li", "ol",
        "p", "section", "table", "tr", "ul"
    }

    def __init__(self, image_cid_map=None):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.image_cid_map = image_cid_map or {}

    def _append(self, value):
        if value:
            self.parts.append(value)

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attrs = dict(attrs)

        if tag == "ai":
            self._append("<AI>")
            return

        if tag in self.BLOCKS:
            self._append("\n")
        if tag == "br":
            self._append("\n")
        elif tag == "img":
            src = attrs.get("src", "")
            alt = (attrs.get("alt") or "").strip()
            if src.lower().startswith("cid:"):
                cid = src[4:].strip("<>")
                marker = self.image_cid_map.get(cid)
                if marker:
                    self._append(f"[[IMAGE:{marker}]]")
                else:
                    self._append(f"[Изображение: {alt}]" if alt else "[Изображение]")
            else:
                self._append(f"[Изображение: {alt}]" if alt else "[Изображение]")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "ai":
            self._append("</AI>")
        elif tag in self.BLOCKS:
            self._append("\n")

    def handle_data(self, data):
        self._append(data)

    def result(self):
        text = "".join(self.parts)
        text = re.sub(r"[ \t]+\n", "\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


def validate_addresses(value, field_name):
    addresses = [addr for _, addr in getaddresses([value or ""]) if addr]
    invalid = [addr for addr in addresses if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", addr)]
    if invalid:
        raise ValueError(f"Некорректный адрес в поле «{field_name}»: {', '.join(invalid)}")
    return addresses


def parse_json_response(text):
    """Извлекает JSON даже если модель обернула его в Markdown-блок."""
    cleaned = (text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            return json.loads(cleaned[start:end + 1])
        raise


# ---------------------------------------------------------------------------
# Клиент Open WebUI
# ---------------------------------------------------------------------------

class OpenWebUIClient:
    """Минимальный клиент Open WebUI с OpenAI-совместимым chat endpoint."""

    def __init__(self, base_url, api_key="", model="", timeout=120):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        self.model = (model or "").strip()
        self.timeout = float(timeout)

    def _headers(self):
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def list_models(self):
        if not self.base_url:
            raise ValueError("Укажите адрес сервера Open WebUI.")
        url = f"{self.base_url}/api/models"
        response = requests.get(url, headers=self._headers(), timeout=self.timeout)
        if not response.ok:
            raise RuntimeError(
                f"Не удалось получить модели: HTTP {response.status_code}\n"
                f"{url}\n{response.text[:2500]}"
            )
        data = response.json()
        entries = data.get("data", data.get("models", [])) if isinstance(data, dict) else data
        models = []
        for item in entries or []:
            if isinstance(item, str):
                model_id = item
            elif isinstance(item, dict):
                model_id = item.get("id") or item.get("model") or item.get("name")
            else:
                model_id = None
            if isinstance(model_id, str) and model_id.strip():
                models.append(model_id.strip())
        return sorted(set(models), key=str.casefold)

    def chat(self, messages, temperature=0.2, max_tokens=2048, response_format_json=False):
        if not self.base_url:
            raise ValueError("Укажите адрес сервера Open WebUI.")
        if not self.model:
            raise ValueError("Выберите модель из списка или введите её точный ID.")

        url = f"{self.base_url}/api/chat/completions"
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": float(temperature),
            "max_tokens": int(max_tokens),
            "stream": False,
        }
        if response_format_json:
            payload["response_format"] = {"type": "json_object"}

        response = requests.post(
            url, headers=self._headers(), json=payload, timeout=self.timeout
        )

        # Некоторые совместимые серверы не поддерживают response_format.
        if response.status_code == 400 and response_format_json:
            payload.pop("response_format", None)
            response = requests.post(
                url, headers=self._headers(), json=payload, timeout=self.timeout
            )

        if not response.ok:
            raise RuntimeError(
                f"Ошибка генерации: HTTP {response.status_code}\n"
                f"URL: {url}\nМодель: {self.model}\n"
                f"Ответ сервера:\n{response.text[:4000]}"
            )

        data = response.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"Неожиданный ответ API:\n{response.text[:3000]}") from exc

        if isinstance(content, list):
            content = "\n".join(
                str(part.get("text", "")) for part in content if isinstance(part, dict)
            )
        if not isinstance(content, str):
            raise RuntimeError("Модель вернула содержимое неизвестного формата.")
        return content


# ---------------------------------------------------------------------------
# Основное приложение
# ---------------------------------------------------------------------------

class EMLWorkbench:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_NAME)
        self.root.geometry("1120x820")
        self.root.minsize(900, 650)

        self.config_dir = Path.home() / ".eml_dataset_workbench"
        self.config_file = self.config_dir / "settings.json"
        self.settings = self._load_settings()

        self.attachments = []
        self.inline_images = []
        self.busy = False
        self.last_output_dir = str(Path.home() / "EML_Dataset")

        self._build_ui()
        self._apply_settings()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ----- settings -----

    def _load_settings(self):
        try:
            if self.config_file.exists():
                with self.config_file.open("r", encoding="utf-8") as file:
                    data = json.load(file)
                    return data if isinstance(data, dict) else {}
        except Exception:
            pass
        return {}

    def save_settings(self):
        self.config_dir.mkdir(parents=True, exist_ok=True)
        data = {
            "base_url": self.base_url_var.get().strip(),
            "api_key": self.api_key_var.get(),
            "model": self.model_var.get().strip(),
            "timeout": self.timeout_var.get().strip(),
            "output_dir": self.output_dir_var.get().strip(),
        }
        with self.config_file.open("w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
        try:
            os.chmod(self.config_file, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass

    def _apply_settings(self):
        self.base_url_var.set(self.settings.get("base_url", "http://localhost:3000"))
        self.api_key_var.set(self.settings.get("api_key", ""))
        self.model_var.set(self.settings.get("model", ""))
        self.timeout_var.set(str(self.settings.get("timeout", "120")))
        self.output_dir_var.set(self.settings.get("output_dir", self.last_output_dir))

    def _on_close(self):
        try:
            self.save_settings()
        except Exception:
            pass
        self.root.destroy()

    # ----- UI helpers -----

    def _tip(self, widget, text):
        ToolTip(widget, text)

    def _entry(self, parent, label, variable, tip=None, show=None, width=48):
        frame = ttk.Frame(parent)
        frame.pack(fill="x", padx=8, pady=4)
        ttk.Label(frame, text=label, width=19).pack(side="left")
        entry = ttk.Entry(frame, textvariable=variable, show=show, width=width)
        entry.pack(side="left", fill="x", expand=True)
        if tip:
            self._tip(entry, tip)
        return entry

    def _build_ui(self):
        self.base_url_var = tk.StringVar()
        self.api_key_var = tk.StringVar()
        self.model_var = tk.StringVar()
        self.timeout_var = tk.StringVar(value="120")
        self.output_dir_var = tk.StringVar()

        self.from_var = tk.StringVar(value="sender@example.com")
        self.to_var = tk.StringVar(value="recipient@example.com")
        self.cc_var = tk.StringVar()
        self.bcc_var = tk.StringVar()
        self.reply_to_var = tk.StringVar()
        self.subject_var = tk.StringVar(value="Пример письма")
        self.date_var = tk.StringVar()
        self.message_id_var = tk.StringVar()

        self.snippet_type_var = tk.StringVar(value="Абзац письма")
        self.snippet_style_var = tk.StringVar(value="Нейтральный деловой")
        self.snippet_tokens_var = tk.StringVar(value="300")
        self.batch_count_var = tk.StringVar(value="5")
        self.batch_topic_var = tk.StringVar(value="Рабочая переписка")
        self.batch_mix_var = tk.StringVar(value="mixed")

        notebook = ttk.Notebook(self.root)
        notebook.pack(fill="both", expand=True, padx=8, pady=8)

        self.email_tab = ttk.Frame(notebook)
        self.dataset_tab = ttk.Frame(notebook)
        self.settings_tab = ttk.Frame(notebook)
        notebook.add(self.email_tab, text="Письмо")
        notebook.add(self.dataset_tab, text="Датасет")
        notebook.add(self.settings_tab, text="Open WebUI и настройки")

        self._build_email_tab()
        self._build_dataset_tab()
        self._build_settings_tab()

        self.status_var = tk.StringVar(value="Готово.")
        ttk.Label(self.root, textvariable=self.status_var, anchor="w").pack(
            fill="x", padx=10, pady=(0, 6)
        )

    def _build_email_tab(self):
        top = ttk.LabelFrame(self.email_tab, text="Заголовки письма")
        top.pack(fill="x", padx=8, pady=6)

        fields = [
            ("От", self.from_var), ("Кому", self.to_var),
            ("Копия", self.cc_var), ("Скрытая копия", self.bcc_var),
            ("Ответить", self.reply_to_var), ("Тема", self.subject_var),
        ]
        for label, variable in fields:
            self._entry(top, label, variable, "Можно указать один или несколько адресов через запятую.")

        body_frame = ttk.LabelFrame(self.email_tab, text="Текст письма")
        body_frame.pack(fill="both", expand=True, padx=8, pady=6)

        toolbar = ttk.Frame(body_frame)
        toolbar.pack(fill="x", padx=6, pady=5)
        ttk.Button(toolbar, text="Вставить AI-тег", command=self.insert_ai_tags).pack(side="left", padx=3)
        ttk.Button(toolbar, text="Добавить встроенное изображение", command=self.add_inline_image).pack(side="left", padx=3)
        ttk.Button(toolbar, text="Добавить вложение", command=self.add_attachment).pack(side="left", padx=3)
        ttk.Button(toolbar, text="HTML-редактор", command=self.open_html_editor).pack(side="left", padx=3)
        ttk.Button(toolbar, text="Очистить", command=self.clear_body).pack(side="left", padx=3)

        editor_wrap = ttk.Frame(body_frame)
        editor_wrap.pack(fill="both", expand=True, padx=6, pady=6)
        self.body_text = tk.Text(editor_wrap, wrap="word", undo=True, height=16)
        yscroll = ttk.Scrollbar(editor_wrap, orient="vertical", command=self.body_text.yview)
        self.body_text.configure(yscrollcommand=yscroll.set)
        self.body_text.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        self.body_text.insert("1.0", "Здравствуйте!\n\nЭто пример письма. Фрагмент, созданный ИИ:\n<AI>Спасибо за ваше обращение. Мы рассмотрим его в ближайшее время.</AI>\n\nС уважением.")
        self._tip(self.body_text, "Текст письма. Обрамите фрагмент тегами <AI> и </AI>, чтобы отметить его как созданный моделью.")

        files_frame = ttk.LabelFrame(self.email_tab, text="Файлы")
        files_frame.pack(fill="x", padx=8, pady=5)
        self.files_list = tk.Listbox(files_frame, height=4)
        self.files_list.pack(fill="x", padx=6, pady=4)
        actions = ttk.Frame(files_frame)
        actions.pack(fill="x", padx=6, pady=3)
        ttk.Button(actions, text="Удалить выбранный файл", command=self.remove_file).pack(side="left", padx=3)
        ttk.Button(actions, text="Сохранить .eml и JSON", command=self.save_email).pack(side="right", padx=3)

        gen = ttk.LabelFrame(self.email_tab, text="Генерация фрагмента")
        gen.pack(fill="x", padx=8, pady=6)
        row = ttk.Frame(gen)
        row.pack(fill="x", padx=6, pady=5)
        ttk.Label(row, text="Тип").pack(side="left")
        ttk.Combobox(
            row, textvariable=self.snippet_type_var, state="readonly",
            values=["Абзац письма", "Ответ на запрос", "Уведомление", "Деловое предложение", "Подпись"]
        ).pack(side="left", padx=4)
        ttk.Label(row, text="Стиль").pack(side="left", padx=(12, 0))
        ttk.Combobox(
            row, textvariable=self.snippet_style_var, state="readonly",
            values=["Нейтральный деловой", "Дружелюбный", "Формальный", "Краткий", "Технический"]
        ).pack(side="left", padx=4)
        ttk.Label(row, text="Токены").pack(side="left", padx=(12, 0))
        ttk.Entry(row, textvariable=self.snippet_tokens_var, width=7).pack(side="left", padx=4)
        ttk.Button(row, text="Сгенерировать и вставить", command=self.generate_snippet).pack(side="right", padx=4)
        ttk.Button(row, text="Переписать всё письмо", command=self.rewrite_body).pack(side="right", padx=4)

    def _build_dataset_tab(self):
        controls = ttk.LabelFrame(self.dataset_tab, text="Генерация синтетических писем")
        controls.pack(fill="x", padx=8, pady=8)

        row = ttk.Frame(controls)
        row.pack(fill="x", padx=8, pady=6)
        ttk.Label(row, text="Количество").pack(side="left")
        ttk.Entry(row, textvariable=self.batch_count_var, width=7).pack(side="left", padx=5)
        ttk.Label(row, text="Тема / предметная область").pack(side="left", padx=(12, 0))
        ttk.Entry(row, textvariable=self.batch_topic_var).pack(side="left", fill="x", expand=True, padx=5)

        row2 = ttk.Frame(controls)
        row2.pack(fill="x", padx=8, pady=5)
        ttk.Label(row2, text="Состав текста").pack(side="left")
        ttk.Radiobutton(row2, text="Смешанный (человек + ИИ)", variable=self.batch_mix_var, value="mixed").pack(side="left", padx=5)
        ttk.Radiobutton(row2, text="Только ИИ", variable=self.batch_mix_var, value="ai").pack(side="left", padx=5)
        ttk.Radiobutton(row2, text="Только человек (шаблон)", variable=self.batch_mix_var, value="human").pack(side="left", padx=5)
        ttk.Button(row2, text="Создать датасет", command=self.generate_batch).pack(side="right", padx=4)

        output = ttk.LabelFrame(self.dataset_tab, text="Папка вывода")
        output.pack(fill="x", padx=8, pady=5)
        row3 = ttk.Frame(output)
        row3.pack(fill="x", padx=6, pady=5)
        ttk.Entry(row3, textvariable=self.output_dir_var).pack(side="left", fill="x", expand=True)
        ttk.Button(row3, text="Выбрать…", command=self.choose_output_dir).pack(side="left", padx=5)
        ttk.Button(row3, text="Открыть папку", command=self.open_output_dir).pack(side="left")

        stats = ttk.LabelFrame(self.dataset_tab, text="Статистика и проверка")
        stats.pack(fill="both", expand=True, padx=8, pady=8)
        row4 = ttk.Frame(stats)
        row4.pack(fill="x", padx=6, pady=5)
        ttk.Button(row4, text="Посчитать статистику", command=self.show_stats).pack(side="left", padx=3)
        ttk.Button(row4, text="Проверить текущий текст", command=self.validate_current).pack(side="left", padx=3)
        ttk.Button(row4, text="Экспортировать manifest.jsonl", command=self.export_manifest).pack(side="left", padx=3)
        self.dataset_log = tk.Text(stats, height=18, wrap="word", state="disabled")
        self.dataset_log.pack(fill="both", expand=True, padx=6, pady=6)

    def _build_settings_tab(self):
        frame = ttk.LabelFrame(self.settings_tab, text="Подключение к Open WebUI")
        frame.pack(fill="x", padx=10, pady=10)

        self._entry(frame, "Адрес сервера", self.base_url_var,
                    "Корневой адрес сервера, например http://localhost:3000. Не добавляйте /api.")
        self._entry(frame, "API-ключ", self.api_key_var,
                    "Необязательный Bearer-токен. Сохраняется локально в файле настроек; файл не является защищённым хранилищем.",
                    show="*")
        model_row = ttk.Frame(frame)
        model_row.pack(fill="x", padx=8, pady=4)
        ttk.Label(model_row, text="Модель", width=19).pack(side="left")
        self.model_combo = ttk.Combobox(model_row, textvariable=self.model_var, width=48)
        self.model_combo.pack(side="left", fill="x", expand=True)
        self._tip(self.model_combo, "Выбирайте точный ID модели из /api/models. Регистр букв может иметь значение.")
        ttk.Button(model_row, text="Загрузить модели", command=self.refresh_models).pack(side="left", padx=5)
        self._entry(frame, "Тайм-аут, сек.", self.timeout_var,
                    "Максимальное время ожидания ответа модели.")
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", padx=8, pady=8)
        ttk.Button(buttons, text="Проверить подключение", command=self.test_connection).pack(side="left", padx=3)
        ttk.Button(buttons, text="Сохранить настройки", command=self.save_settings).pack(side="left", padx=3)
        ttk.Label(
            frame,
            text="API: GET /api/models и POST /api/chat/completions. "
                 "Используйте точный идентификатор модели, возвращённый сервером.",
            wraplength=850
        ).pack(anchor="w", padx=10, pady=8)

    # ----- common helpers -----

    def _client(self):
        try:
            timeout = float(self.timeout_var.get().strip() or "120")
        except ValueError:
            raise ValueError("Тайм-аут должен быть числом.")
        return OpenWebUIClient(
            self.base_url_var.get(), self.api_key_var.get(),
            self.model_var.get(), timeout
        )

    def _set_busy(self, busy, message=None):
        self.busy = busy
        if message:
            self.status_var.set(message)

    def _run_async(self, work, on_success, on_error=None, status="Выполняется запрос…"):
        if self.busy:
            messagebox.showinfo("Подождите", "Предыдущая операция ещё выполняется.")
            return
        self._set_busy(True, status)

        def runner():
            try:
                result = work()
                self.root.after(0, lambda: finish_success(result))
            except Exception as exc:
                self.root.after(0, lambda error=str(exc): finish_error(error))

        def finish_success(result):
            self._set_busy(False, "Готово.")
            on_success(result)

        def finish_error(error):
            self._set_busy(False, "Ошибка.")
            if on_error:
                on_error(error)
            else:
                messagebox.showerror("Ошибка", error)

        threading.Thread(target=runner, daemon=True).start()

    def _log(self, text):
        self.dataset_log.configure(state="normal")
        self.dataset_log.insert("end", text.rstrip() + "\n")
        self.dataset_log.see("end")
        self.dataset_log.configure(state="disabled")

    def _body(self):
        return self.body_text.get("1.0", "end-1c")

    # ----- editor functions -----

    def insert_ai_tags(self):
        try:
            start = self.body_text.index("sel.first")
            end = self.body_text.index("sel.last")
            selected = self.body_text.get(start, end)
            self.body_text.delete(start, end)
            self.body_text.insert(start, f"<AI>{selected}</AI>")
        except tk.TclError:
            self.body_text.insert("insert", "<AI></AI>")
            self.body_text.mark_set("insert", "insert-5c")

    def clear_body(self):
        if messagebox.askyesno("Очистить", "Удалить весь текст письма?"):
            self.body_text.delete("1.0", "end")

    def add_attachment(self):
        paths = filedialog.askopenfilenames(title="Выберите вложения")
        for path in paths:
            if path not in self.attachments:
                self.attachments.append(path)
        self._refresh_files_list()

    def add_inline_image(self):
        paths = filedialog.askopenfilenames(
            title="Выберите изображения",
            filetypes=[("Изображения", "*.png *.jpg *.jpeg *.gif *.bmp *.webp"), ("Все файлы", "*.*")]
        )
        for path in paths:
            if path not in [item["path"] for item in self.inline_images]:
                marker = Path(path).name
                self.inline_images.append({"path": path, "marker": marker})
                self.body_text.insert("insert", f"[[IMAGE:{marker}]]")
        self._refresh_files_list()

    def _refresh_files_list(self):
        self.files_list.delete(0, "end")
        for path in self.attachments:
            self.files_list.insert("end", f"Вложение: {Path(path).name}")
        for item in self.inline_images:
            self.files_list.insert("end", f"Изображение: {Path(item['path']).name}")

    def remove_file(self):
        selection = self.files_list.curselection()
        if not selection:
            return
        index = selection[0]
        if index < len(self.attachments):
            self.attachments.pop(index)
        else:
            self.inline_images.pop(index - len(self.attachments))
        self._refresh_files_list()

    def open_html_editor(self):
        window = tk.Toplevel(self.root)
        window.title("HTML-редактор")
        window.geometry("850x650")
        ttk.Label(
            window,
            text="Введите HTML. Теги <AI> и </AI> можно использовать для разметки AI-фрагментов."
        ).pack(anchor="w", padx=8, pady=6)
        editor = tk.Text(window, wrap="none", undo=True)
        editor.pack(fill="both", expand=True, padx=8, pady=5)
        editor.insert("1.0", html_from_annotated_text(self._body()))
        buttons = ttk.Frame(window)
        buttons.pack(fill="x", padx=8, pady=6)

        def apply_html():
            parser = PlainTextFromHTML()
            try:
                parser.feed(editor.get("1.0", "end-1c"))
                converted = parser.result()
                self.body_text.delete("1.0", "end")
                self.body_text.insert("1.0", converted)
                window.destroy()
            except Exception as exc:
                messagebox.showerror("Ошибка HTML", str(exc), parent=window)

        ttk.Button(buttons, text="Применить HTML", command=apply_html).pack(side="right")
        ttk.Button(buttons, text="Закрыть", command=window.destroy).pack(side="right", padx=5)

    # ----- model functions -----

    def refresh_models(self):
        def work():
            return self._client().list_models()

        def success(models):
            self.model_combo["values"] = models
            if self.model_var.get() not in models and models:
                self.model_var.set(models[0])
            self.save_settings()
            messagebox.showinfo("Модели", f"Получено моделей: {len(models)}")

        self._run_async(work, success, status="Загрузка списка моделей…")

    def test_connection(self):
        def work():
            models = self._client().list_models()
            return models

        def success(models):
            self.model_combo["values"] = models
            messagebox.showinfo("Подключение", f"Соединение успешно. Доступно моделей: {len(models)}")

        self._run_async(work, success, status="Проверка подключения…")

    # ----- AI generation -----

    def generate_snippet(self):
        try:
            max_tokens = int(self.snippet_tokens_var.get())
            if max_tokens < 32 or max_tokens > 8192:
                raise ValueError
        except ValueError:
            messagebox.showerror("Параметр", "Количество токенов должно быть от 32 до 8192.")
            return

        kind = self.snippet_type_var.get()
        style = self.snippet_style_var.get()
        subject = self.subject_var.get()
        prompt = (
            "Напиши один фрагмент электронного письма на русском языке. "
            "Верни только текст фрагмента, без пояснений и без Markdown.\n"
            f"Тип: {kind}\nСтиль: {style}\nТема письма: {subject}\n"
            "Не добавляй теги <AI>."
        )
        messages = [
            {"role": "system", "content": "Ты помощник для создания реалистичных синтетических email-данных."},
            {"role": "user", "content": prompt},
        ]
        self._run_async(
            lambda: self._client().chat(messages, max_tokens=max_tokens),
            lambda result: self.body_text.insert("insert", f"<AI>{result.strip()}</AI>"),
            status="Генерация фрагмента…"
        )

    def rewrite_body(self):
        original = self._body().strip()
        if not original:
            messagebox.showwarning("Нет текста", "Сначала введите текст письма.")
            return
        prompt = (
            "Перепиши письмо на русском языке, сохранив смысл, тему и структуру. "
            "Верни только текст письма. Не добавляй Markdown.\n\n"
            f"Исходное письмо:\n{strip_ai_tags(original)}"
        )
        messages = [
            {"role": "system", "content": "Ты редактор деловой электронной переписки."},
            {"role": "user", "content": prompt},
        ]

        def success(result):
            self.body_text.delete("1.0", "end")
            self.body_text.insert("1.0", f"<AI>{result.strip()}</AI>")

        self._run_async(
            lambda: self._client().chat(messages, max_tokens=2500),
            success, status="Переписывание письма…"
        )

    # ----- EML and JSON output -----

    def _build_email(self, body, subject=None, sender=None, recipient=None,
                     attachments=None, inline_images=None, metadata=None):
        sender = sender or self.from_var.get().strip()
        recipient = recipient or self.to_var.get().strip()
        subject = subject if subject is not None else self.subject_var.get().strip()

        validate_addresses(sender, "От")
        validate_addresses(recipient, "Кому")
        validate_addresses(self.cc_var.get(), "Копия")
        validate_addresses(self.reply_to_var.get(), "Ответить")

        msg = EmailMessage(policy=SMTP)
        msg["From"] = sender
        msg["To"] = recipient
        if self.cc_var.get().strip():
            msg["Cc"] = self.cc_var.get().strip()
        if self.reply_to_var.get().strip():
            msg["Reply-To"] = self.reply_to_var.get().strip()
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid()

        text_body = body or ""
        image_map = {}
        html_body = html_from_annotated_text(text_body)

        # Заменяем маркеры встроенных изображений на CID-ссылки.
        for item in (inline_images if inline_images is not None else self.inline_images):
            path = item["path"]
            marker = item["marker"]
            if not os.path.isfile(path):
                continue
            cid = make_msgid(domain="local.eml.workbench")[1:-1]
            image_map[marker.casefold()] = cid
            html_body = re.sub(
                re.escape(f"[[IMAGE:{marker}]]"),
                f'<img src="cid:{cid}" alt="{html_escape(marker)}">',
                html_body,
                flags=re.IGNORECASE
            )

        msg.set_content(strip_ai_tags(text_body))
        msg.add_alternative(html_body, subtype="html")

        html_part = msg.get_payload()[-1]
        for item in (inline_images if inline_images is not None else self.inline_images):
            path = item["path"]
            marker = item["marker"]
            cid = image_map.get(marker.casefold())
            if not cid or not os.path.isfile(path):
                continue
            mime, _ = mimetypes.guess_type(path)
            if not mime or not mime.startswith("image/"):
                mime = "application/octet-stream"
            maintype, subtype = mime.split("/", 1)
            with open(path, "rb") as file:
                html_part.add_related(
                    file.read(), maintype=maintype, subtype=subtype,
                    cid=f"<{cid}>", filename=Path(path).name
                )

        for path in (attachments if attachments is not None else self.attachments):
            if not os.path.isfile(path):
                continue
            mime, _ = mimetypes.guess_type(path)
            if not mime:
                mime = "application/octet-stream"
            maintype, subtype = mime.split("/", 1)
            with open(path, "rb") as file:
                msg.add_attachment(
                    file.read(), maintype=maintype, subtype=subtype,
                    filename=Path(path).name
                )

        segments = split_ai_segments(text_body)
        label = {
            "schema_version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "subject": subject,
            "from": sender,
            "to": recipient,
            "has_bcc": bool(self.bcc_var.get().strip()),
            "segments": segments,
            "text": strip_ai_tags(text_body),
            "ai_character_count": sum(len(s["text"]) for s in segments if s["ai"]),
            "human_character_count": sum(len(s["text"]) for s in segments if not s["ai"]),
            "metadata": metadata or {},
        }
        return msg, label

    def save_email(self):
        body = self._body()
        errors = ai_tag_errors(body)
        if errors:
            messagebox.showerror("Разметка AI", "\n".join(errors))
            return
        default_name = safe_filename(self.subject_var.get(), "email")
        path = filedialog.asksaveasfilename(
            title="Сохранить письмо",
            initialfile=f"{default_name}.eml",
            defaultextension=".eml",
            filetypes=[("Email", "*.eml")]
        )
        if not path:
            return
        try:
            msg, label = self._build_email(body)
            with open(path, "wb") as file:
                file.write(msg.as_bytes(policy=SMTP))
            json_path = os.path.splitext(path)[0] + ".json"
            with open(json_path, "w", encoding="utf-8") as file:
                json.dump(label, file, ensure_ascii=False, indent=2)
            self.status_var.set(f"Сохранено: {path}")
            messagebox.showinfo("Сохранено", f"Письмо:\n{path}\n\nРазметка:\n{json_path}")
        except Exception as exc:
            messagebox.showerror("Ошибка сохранения", str(exc))

    # ----- batch dataset -----

    def choose_output_dir(self):
        path = filedialog.askdirectory(title="Папка для датасета")
        if path:
            self.output_dir_var.set(path)

    def open_output_dir(self):
        path = self.output_dir_var.get().strip()
        if not path:
            return
        Path(path).mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(path)
            elif sys_platform() == "darwin":
                import subprocess
                subprocess.Popen(["open", path])
            else:
                import subprocess
                subprocess.Popen(["xdg-open", path])
        except Exception as exc:
            messagebox.showerror("Ошибка", str(exc))

    def generate_batch(self):
        try:
            count = int(self.batch_count_var.get())
            if count < 1 or count > 200:
                raise ValueError
        except ValueError:
            messagebox.showerror("Количество", "Укажите число от 1 до 200.")
            return

        topic = self.batch_topic_var.get().strip() or "Рабочая переписка"
        mode = self.batch_mix_var.get()
        output_dir = Path(self.output_dir_var.get().strip() or str(Path.home() / "EML_Dataset"))

        def work():
            output_dir.mkdir(parents=True, exist_ok=True)
            client = self._client() if mode != "human" else None
            created = []
            for index in range(count):
                if mode == "human":
                    body = (
                        f"Здравствуйте!\n\n"
                        f"Пишу вам по вопросу: {topic}. "
                        f"Пожалуйста, сообщите, когда будет удобно обсудить детали.\n\n"
                        f"С уважением,\nИван"
                    )
                    sender = f"sender{index + 1}@example.com"
                    recipient = f"recipient{index + 1}@example.com"
                    subject = f"{topic}: письмо {index + 1}"
                else:
                    prompt = (
                        "Создай реалистичное синтетическое электронное письмо на русском языке. "
                        "Верни строго JSON-объект с полями subject, body, sender, recipient. "
                        "Не используй реальные персональные данные. Адреса используй example.com. "
                        "В поле body помечай текст, который должен считаться созданным ИИ, "
                        "тегами <AI> и </AI>. "
                    )
                    if mode == "ai":
                        prompt += "Всё содержимое body должно быть внутри одного AI-фрагмента."
                    else:
                        prompt += "Сделай часть письма человеческим текстом, а часть AI-фрагментом."
                    prompt += f"\nПредметная область: {topic}\nНомер варианта: {index + 1}"
                    response = client.chat(
                        [
                            {"role": "system", "content": "Ты генератор синтетических email-данных. Отвечай валидным JSON."},
                            {"role": "user", "content": prompt},
                        ],
                        max_tokens=1800,
                        response_format_json=True
                    )
                    obj = parse_json_response(response)
                    subject = str(obj.get("subject", f"{topic} {index + 1}"))
                    body = str(obj.get("body", ""))
                    sender = str(obj.get("sender", f"sender{index + 1}@example.com"))
                    recipient = str(obj.get("recipient", f"recipient{index + 1}@example.com"))
                    if not body.strip():
                        raise ValueError(f"Модель вернула пустое письмо №{index + 1}.")
                    if mode == "ai" and not any(s["ai"] for s in split_ai_segments(body)):
                        body = f"<AI>{body}</AI>"
                tag_errors = ai_tag_errors(body)
                if tag_errors:
                    raise ValueError(f"Ошибка AI-разметки в письме №{index + 1}: {' '.join(tag_errors)}")

                # Для пакетной генерации заголовки каждого письма независимы от формы.
                msg, label = self._build_email(
                    body, subject=subject, sender=sender, recipient=recipient,
                    attachments=[], inline_images=[],
                    metadata={"batch_topic": topic, "batch_index": index + 1}
                )
                stem = f"{index + 1:04d}_{safe_filename(subject, 'email')}"
                eml_path = output_dir / f"{stem}.eml"
                json_path = output_dir / f"{stem}.json"
                eml_path.write_bytes(msg.as_bytes(policy=SMTP))
                json_path.write_text(json.dumps(label, ensure_ascii=False, indent=2), encoding="utf-8")
                created.append({"eml": str(eml_path), "json": str(json_path), "subject": subject})
            manifest_path = output_dir / "manifest.jsonl"
            with manifest_path.open("w", encoding="utf-8") as file:
                for item in created:
                    file.write(json.dumps(item, ensure_ascii=False) + "\n")
            return created

        def success(created):
            self._log(f"Создано писем: {len(created)}")
            self._log(f"Папка: {self.output_dir_var.get()}")
            self._log("Manifest: manifest.jsonl")
            messagebox.showinfo("Датасет готов", f"Создано писем: {len(created)}")

        self._run_async(work, success, status="Создание датасета…")

    # ----- statistics and validation -----

    def validate_current(self):
        body = self._body()
        errors = ai_tag_errors(body)
        segments = split_ai_segments(body)
        if errors:
            self._log("ОШИБКИ РАЗМЕТКИ: " + " ".join(errors))
        else:
            self._log("Текущая разметка AI корректна.")
        self._log(f"Сегментов: {len(segments)}")
        self._log(f"Символов всего: {len(strip_ai_tags(body))}")
        self._log(f"Символов AI: {sum(len(s['text']) for s in segments if s['ai'])}")
        self._log(f"Символов человека: {sum(len(s['text']) for s in segments if not s['ai'])}")

    def show_stats(self):
        directory = Path(self.output_dir_var.get().strip())
        if not directory.is_dir():
            messagebox.showwarning("Папка не найдена", "Выберите существующую папку датасета.")
            return
        files = list(directory.glob("*.json"))
        total = ai_chars = human_chars = ai_segments = 0
        problems = []
        for path in files:
            if path.name == "manifest.json":
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                total += 1
                ai_chars += int(data.get("ai_character_count", 0))
                human_chars += int(data.get("human_character_count", 0))
                ai_segments += sum(1 for s in data.get("segments", []) if s.get("ai"))
            except Exception as exc:
                problems.append(f"{path.name}: {exc}")
        self._log(f"JSON-файлов обработано: {total}")
        self._log(f"AI-символов: {ai_chars}")
        self._log(f"Человеческих символов: {human_chars}")
        self._log(f"AI-сегментов: {ai_segments}")
        if problems:
            self._log("Ошибки чтения:")
            for problem in problems:
                self._log("  " + problem)

    def export_manifest(self):
        directory = Path(self.output_dir_var.get().strip())
        if not directory.is_dir():
            messagebox.showwarning("Папка не найдена", "Выберите существующую папку датасета.")
            return
        target = directory / "manifest.jsonl"
        count = 0
        with target.open("w", encoding="utf-8") as output:
            for path in sorted(directory.glob("*.eml")):
                record = {
                    "eml": path.name,
                    "label": path.with_suffix(".json").name,
                    "bytes": path.stat().st_size,
                }
                output.write(json.dumps(record, ensure_ascii=False) + "\n")
                count += 1
        self._log(f"Manifest сохранён: {target} (записей: {count})")
        messagebox.showinfo("Manifest", f"Записей: {count}\n{target}")


def sys_platform():
    import sys
    return sys.platform


def main():
    root = tk.Tk()
    EMLWorkbench(root)
    root.mainloop()


if __name__ == "__main__":
    main()