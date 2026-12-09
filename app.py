"""Standalone scheduled delivery scheduler, Telegram bot, and Google Sheets app."""
from __future__ import annotations

import atexit
import base64
import hashlib
import json
import html
import calendar
import os
import random
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import uuid
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import security_vault

ROOT = Path(__file__).resolve().parent
APP_VERSION = ((ROOT / "VERSION").read_text(encoding="utf-8").strip() if (ROOT / "VERSION").exists() else "1.0.3") or "1.0.3"

class _SingleInstanceHTTPServer(ThreadingHTTPServer):
    """Windows allows two sockets to bind the same port when SO_REUSEADDR is set,
    which lets a duplicate instance run and race on the shared files. Keep reuse
    disabled so the second instance's bind fails and main() exits early.
    """

    allow_reuse_address = 0


if os.environ.get("SCHEDULE_DESK_DATA_DIR"):
    DATA_DIR = Path(os.environ["SCHEDULE_DESK_DATA_DIR"])
elif os.environ.get("LOCALAPPDATA"):
    DATA_DIR = Path(os.environ["LOCALAPPDATA"]) / "ScheduleDesk"
else:
    DATA_DIR = Path.home() / ".local" / "share" / "ScheduleDesk"
RUNTIME_DIR = DATA_DIR / "runtime"
CONFIG_PATH = DATA_DIR / "config.json"
TERMINOLOGY_PATH = DATA_DIR / "terminology.json"
TERMINOLOGY_DEFAULTS = json.loads((ROOT / "terminology.example.json").read_text(encoding="utf-8"))
CREDENTIALS_PATH = DATA_DIR / "credentials.json"
BUNDLED_CREDENTIALS_PATH = ROOT / "bundled_google_oauth.json"
TOKEN_PATH = DATA_DIR / "token.json"
WHATSAPP_AUTH_DIR = DATA_DIR / "whatsapp-auth"
WHATSAPP_BRIDGE_PORT = 3900
WHATSAPP_BRIDGE_URL = f"http://127.0.0.1:{WHATSAPP_BRIDGE_PORT}"
WHATSAPP_BRIDGE_SECRET = secrets.token_urlsafe(32)
API_AUTH_SECRET = os.environ.get("SCHEDULE_DESK_API_SECRET", "").strip()
WHATSAPP_BRIDGE_PROCESS: subprocess.Popen | None = None
WHATSAPP_BRIDGE_LOCK = threading.RLock()
WHATSAPP_BRIDGE_STOP = threading.Event()
WHATSAPP_CHANNEL = threading.local()
WHATSAPP_BUTTONS_LOCK = threading.RLock()
WHATSAPP_EVENT_LOCK = threading.Lock()
WHATSAPP_INFLIGHT: set[tuple[str, str]] = set()
WHATSAPP_PROCESSED: dict[tuple[str, str], None] = {}
WHATSAPP_BUTTONS: dict[tuple[str, int], list[dict]] = {}
WHATSAPP_POLLS_KEY = "whatsapp:followup-polls"
TELEGRAM_FOLLOWUPS_KEY = "telegram:followup-prompts"
WHATSAPP_POLL_TTL = 12 * 3600
DEFAULT_CALL_LINK_COUNT = 3
WHATSAPP_POLL_INFLIGHT: set[tuple[str, str]] = set()
WHATSAPP_MESSAGE_ID_LOCK = threading.Lock()
WHATSAPP_MESSAGE_ID = int(time.time() * 1000)
LOG_PATH = RUNTIME_DIR / "app.log"
SEND_HISTORY_PATH = RUNTIME_DIR / "whatsapp_send_history.json"
DELIVERY_CHANNEL_NAMES = {"whatsapp": "WhatsApp", "telegram": "Telegram"}
SHARED_SHEET_SLOTS = ("13h", "18h")
SLOT_SEND_CHANNELS = {
    "whatsapp": ("whatsapp",),
    "telegram": ("telegram",),
    "both": ("whatsapp", "telegram"),
}
SUBMISSIONS_PATH = RUNTIME_DIR / "telegram_submissions.json"
TELEGRAM_OFFSET_PATH = RUNTIME_DIR / "telegram_offset.json"
TASK_RUNS_PATH = RUNTIME_DIR / "task_runs.json"
USER_LANGUAGES_PATH = RUNTIME_DIR / "telegram_user_languages.json"
USER_LANGUAGES_LOCK = threading.RLock()
USER_NAMES_PATH = RUNTIME_DIR / "telegram_user_names.json"
FORM_PROGRESS_PATH = RUNTIME_DIR / "form_progress.json"
USER_NAMES_LOCK = threading.RLock()
BACKUP_KEEP_DAYS = 30
BACKUP_LOCK = threading.Lock()
SCOPE = "https://www.googleapis.com/auth/spreadsheets"
OAUTH_STATE = ""
OAUTH_CODE_VERIFIER = ""
OAUTH_STATE_EXPIRES_AT = 0.0
OAUTH_STATE_TTL_SECONDS = 600
OAUTH_LOCK = threading.Lock()
STATE_LOCK = threading.Lock()
CONFIG_LOCK = threading.RLock()
TOKEN_LOCK = threading.RLock()
SUBMISSIONS_LOCK = threading.RLock()
SEND_HISTORY_LOCK = threading.Lock()
SLOT_DELIVERY_LOCK = threading.Lock()
TASK_RUNS_LOCK = threading.RLock()
REPORT_LOCK = threading.Lock()
STOP_EVENT = threading.Event()
TELEGRAM_STOP_EVENT = threading.Event()
WORKER: threading.Thread | None = None
FORM_LOCK = threading.Lock()
# ponytail: serialize sheet reads and identity edits; use per-sheet locks if batches grow.
BACKFILL_LOCK = threading.RLock()
FORM_STATES: dict[tuple[str, str], dict] = {}
FORM_EVENT_LOCKS = tuple(threading.RLock() for _ in range(32))
FORM_PROGRESS_TTL = 24 * 3600
AI_CHAT_HISTORY: dict[tuple[str, str, str, str], list[dict]] = {}
AI_CHAT_LOCK = threading.Lock()
AI_CHAT_RATE_HISTORY: dict[str, list[float]] = {}
AI_CHAT_MAX_PER_MINUTE = 5
AI_CHAT_MAX_PER_DAY = 60
TELEGRAM_LISTENER: threading.Thread | None = None


def _validate_terminology_value(section: str, key: str, value: object, default: object) -> object:
    """Validate and normalize a single terminology entry against its default schema."""
    if isinstance(default, bool):
        if type(value) is not bool:
            raise ValueError(f"{section}.{key} 必须是 true 或 false。")
        return value
    if isinstance(default, int):
        if type(value) is not int or not 1 <= value <= 600:
            raise ValueError(f"{section}.{key} 必须是 1–600 之间的整数。")
        return value
    if isinstance(default, list):
        if not isinstance(value, list) or len(value) > 50:
            raise ValueError(f"{section}.{key} 必须是最多 50 项的文字列表。")
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in value:
            if not isinstance(item, str) or not 1 <= len(item.strip()) <= 40 or not item.isprintable():
                raise ValueError(f"{section}.{key} 中的每项必须是 1–40 个字符的单行文字。")
            trimmed = item.strip()
            folded = trimmed.casefold()
            if folded not in seen:
                seen.add(folded)
                cleaned.append(trimmed)
        return cleaned
    limit = 120 if key in {"group_question", "group_entry", "ask_registration", "ask_session", "ask_another",
                           "form_saved", "sheet_saved", "sheet_failed", "morning_greeting",
                           "form_instruction", "poll_instruction", "session_input_hint"} else 40
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or not value.isprintable():
        raise ValueError(f"{section}.{key} 需要 1–{limit} 个字符的单行文字。")
    return value.strip()


def validate_terminology(data: object) -> dict:
    if not isinstance(data, dict):
        raise ValueError("词汇表必须是 JSON 对象。")
    result = {}
    for section, labels in data.items():
        if section not in TERMINOLOGY_DEFAULTS or not isinstance(labels, dict):
            raise ValueError("词汇表只支持 zh、fr、group_aliases、presentation 和 attendance_rules。")
        result[section] = {}
        for key, value in labels.items():
            default = TERMINOLOGY_DEFAULTS[section].get(key)
            if default is None:
                raise ValueError(f"词汇表有无法识别的字段 {section}.{key}。")
            result[section][key] = _validate_terminology_value(section, key, value, default)
    aliases = {**TERMINOLOGY_DEFAULTS["group_aliases"], **result.get("group_aliases", {})}
    normalized_aliases = {re.sub(r"[^\w]+", "", alias.casefold()) for alias in aliases.values()}
    if "" in normalized_aliases or len(normalized_aliases) != len(aliases):
        raise ValueError("分组代号必须互不相同。")
    french = {**TERMINOLOGY_DEFAULTS["fr"], **result.get("fr", {})}
    if french["poll_yes"].casefold() == french["poll_no"].casefold():
        raise ValueError("WhatsApp 投票的两个选项必须不同。")
    return result


def load_terminology() -> dict:
    try:
        with CONFIG_LOCK:
            custom = validate_terminology(json.loads(TERMINOLOGY_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        custom = {}
    return {section: {**defaults, **custom.get(section, {})} for section, defaults in TERMINOLOGY_DEFAULTS.items()}


def attendance_rules(profile: dict | None = None) -> dict:
    """Return merged attendance classification rules from terminology profile."""
    return (profile or load_terminology())["attendance_rules"]


def terms_for(config: dict | None, profile: dict | None = None) -> dict[str, str]:
    terms = (profile or load_terminology())[bot_language(config)]
    return {key: value.replace("{participant}", terms["participant"]) for key, value in terms.items()}


def group_label(team: object, config: dict | None, profile: dict) -> str:
    alias = profile["group_aliases"].get(str(team or "").strip())
    return f"{terms_for(config, profile)['group']} {alias}" if alias else ""


def parse_group_code(text: str) -> str | None:
    aliases = load_terminology()["group_aliases"]
    code = text.strip().casefold()
    return next((team for team, alias in aliases.items() if alias.casefold() == code),
                code if code in aliases else None)


def report_destination(chat: str, options: dict) -> str:
    if not is_group_chat(chat) or options["show_original_group_names"]:
        return chat
    return "群组 #" + hashlib.sha256(chat.encode("utf-8")).hexdigest()[:8].upper()


def label_fingerprint(text: str) -> str:
    return hashlib.blake2s(text.casefold().encode("utf-8"), digest_size=8).hexdigest()


# Exact historical labels only. Keep the original text in the user's data and private profile.
_PRIVATE_LABELS = {
    "5be60dc50562b04b", "d203cfae36a930d9", "56c86c90203501d5", "790ddfa2f67a28f0",
    "e12b32dc3671e5ec", "a4470f44e1d3b165", "eccfa6f44978245e", "2783371d83843bb5",
    "d7f1ea8f9d68edd8", "48720791ce269f44", "60fa2974f934e2a8", "5448b694c253d192",
    "a2e3b59e3b07d32c", "08403d064c9c9a88", "2cfd97a4a086e760", "10651d5d47bf31c0",
    "0286dd3786fea6bb", "692224dd046fc343", "f9564377013821af", "dbb0fcfc38521e02",
    "d9f60dc01ccafaf5", "e8a8335e8e8a6170", "99e075abb074fe8d", "59068e4d286379ac",
}


def display_text(text: str, options: dict) -> str:
    if options["show_original_text"]:
        return text

    def replace_match(match: re.Match) -> str:
        word = match[0]
        if match.lastgroup == "url":
            return word
        if match.lastgroup == "latin":
            return "[…]" if label_fingerprint(word) in _PRIVATE_LABELS else word
        visible = []
        index = 0
        while index < len(word):
            for size in (4, 3, 2):
                if index + size <= len(word) and label_fingerprint(word[index:index + size]) in _PRIVATE_LABELS:
                    visible.append("[…]")
                    index += size
                    break
            else:
                visible.append(word[index])
                index += 1
        return "".join(visible)

    return re.sub(r"(?P<url>https?://[^\s<>]+)|(?P<latin>[A-Za-zÀ-ÖØ-öø-ÿŒœ]+)|(?P<han>[\u3400-\u9fff]+)",
                  replace_match, text)


def bot_language(config: dict | None) -> str:
    return "zh" if (config or {}).get("bot_language") == "zh" else "fr"


def bot_text(config: dict | None, french: str, chinese: str) -> str:
    """Translate message templates only; user data and sheet values stay intact."""
    return chinese if bot_language(config) == "zh" else french


def form_template(config: dict) -> str:
    labels = terms_for(config)
    instruction, name, phone = (html.escape(labels[key], quote=False)
                                for key in ("form_instruction", "name_label", "phone_label"))
    colon = bot_text(config, " :", "：")
    return f"{instruction}{colon}\n\n{name}{colon}\n{phone}{colon}"


def load_user_languages() -> dict:
    with USER_LANGUAGES_LOCK:
        if not USER_LANGUAGES_PATH.exists():
            return {}
        data = json.loads(USER_LANGUAGES_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("用户语言设置文件格式错误")
        return data


def user_language_key(config: dict, user_id: object) -> str:
    if config.get("_channel") == "whatsapp":
        owner = str(config.get("_whatsapp_account") or "")
        return f"whatsapp:{owner}:{user_id}"
    bot_id = str(config.get("telegram_bot_token") or "").partition(":")[0]
    return f"telegram:{bot_id}:{user_id}"


def saved_user_language(config: dict, user_id: object) -> str | None:
    if config.get("_channel") == "whatsapp":
        return "fr"
    value = load_user_languages().get(user_language_key(config, user_id))
    return value if value in ("zh", "fr") else None


def save_user_language(config: dict, user_id: object, language: str) -> None:
    if language not in {"zh", "fr"} or not str(user_id or "").isdigit():
        raise ValueError("用户或语言无效")
    with USER_LANGUAGES_LOCK:
        languages = load_user_languages()
        languages[user_language_key(config, user_id)] = language
        USER_LANGUAGES_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary = USER_LANGUAGES_PATH.with_suffix(".tmp")
        temporary.write_text(json.dumps(languages, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(USER_LANGUAGES_PATH)


def config_for_user(config: dict, user: dict, language_hint: str | None = None) -> dict:
    language = saved_user_language(config, user.get("id"))
    if not language:
        client_language = str(user.get("language_code") or "").lower().split("-", 1)[0]
        language = client_language if client_language in {"zh", "fr"} else language_hint
    return {
        **config,
        "_group_language": config.get("_group_language", bot_language(config)),
        "bot_language": language if language in {"zh", "fr"} else bot_language(config),
    }


def saved_filler_name(config: dict, user_id: object) -> str:
    with USER_NAMES_LOCK:
        if not USER_NAMES_PATH.exists():
            return ""
        names = json.loads(USER_NAMES_PATH.read_text(encoding="utf-8"))
        if not isinstance(names, dict):
            raise ValueError("用户姓名设置文件格式错误")
        name = names.get(user_language_key(config, user_id))
        return name if isinstance(name, str) else ""


def save_filler_name(config: dict, user_id: object, name: str) -> str:
    name = name.strip()
    if (not str(user_id or "").isdigit() or not 1 <= len(name) <= 100
            or name.startswith("/") or any(ord(char) < 32 for char in name)):
        raise ValueError("请用一行输入你自己的姓名，长度为 1～100 个字符。")
    with USER_NAMES_LOCK:
        names = json.loads(USER_NAMES_PATH.read_text(encoding="utf-8")) if USER_NAMES_PATH.exists() else {}
        if not isinstance(names, dict):
            raise ValueError("用户姓名设置文件格式错误")
        names[user_language_key(config, user_id)] = name
        atomic_write_json(USER_NAMES_PATH, names)
    return name


def send_filler_name_question(
    config: dict, chat_id: str, user: dict, name_only: bool | None = None,
) -> None:
    with FORM_LOCK:
        state = FORM_STATES.setdefault((str(chat_id), str(user["id"])), {"user": user, "chat_title": ""})
        state.setdefault("_name_resume_step", state.get("_step", ""))
        state.setdefault("_name_only", False)
        if name_only is not None:
            state["_name_only"] = name_only
    current = saved_filler_name(config, user["id"])
    send_form_question(config, chat_id, user,
        (f"当前填表姓名：{html.escape(current)}\n\n" if current else "")
        + "请单独回复你自己的填表姓名。\n"
          "保存后，以后填表会自动使用这个姓名，无需重复输入。发送 /name 可以修改。",
        step="filler_name")


def finish_filler_name_setting(config: dict, chat_id: str, user: dict) -> None:
    key = (str(chat_id), str(user["id"]))
    with FORM_LOCK:
        state = FORM_STATES.get(key) or {}
        name_only = state.pop("_name_only", False) or str(chat_id) not in telegram_allowed_chat_ids(config)
        state["_step"] = state.pop("_name_resume_step", "")
        if name_only:
            FORM_STATES.pop(key, None)
        state = dict(state)
    name = saved_filler_name(config, user["id"]) if bot_language(config) == "zh" else telegram_user_name(user)
    send_form_question(config, chat_id, user,
        bot_text(config, f"Le nom Telegram sera utilisé : {html.escape(name)}.",
                 f"已保存填表姓名：{html.escape(name)}。以后自动使用，发送 /name 可修改。")
        + (bot_text(config, "\nUtilisez /start dans votre groupe pour remplir le formulaire.",
                    "\n在群组发送 /start 开始填表。") if name_only else ""),
        force_reply=False)
    if not name_only:
        continue_form(config, chat_id, user, state)


def send_language_question(config: dict, chat_id: str, user: dict) -> None:
    config = config_for_user(config, user)
    name = html.escape(telegram_user_name(user))
    telegram_api(config, "sendMessage", {
        "chat_id": chat_id,
        "text": f'<a href="tg://user?id={user["id"]}">{name}</a>\n'
                + bot_text(config,
                    "Choisissez votre langue :\nCe choix concerne uniquement vos réponses.",
                    "请选择你的语言：\n只影响你自己的回复。"),
        "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": [[
            {"text": "中文", "callback_data": f'user_lang_zh_{user["id"]}'},
            {"text": "Français", "callback_data": f'user_lang_fr_{user["id"]}'},
        ]]},
    })


def continue_form(config: dict, chat_id: str, user: dict, state: dict) -> None:
    if state.get("_step") == "filler_name":
        if bot_language(config) == "zh":
            send_filler_name_question(config, chat_id, user)
        else:
            finish_filler_name_setting(config, chat_id, user)
        return
    if state.get("_followup_slot") and state["_followup_slot"] not in chat_slots(config, chat_id):
        send_form_question(config, chat_id, user, bot_text(
            config, "Le créneau d’origine n’est plus disponible.", "原时段已停用。"), force_reply=False)
        return
    if bot_language(config) == "zh" and not saved_filler_name(config, user["id"]):
        send_filler_name_question(config, chat_id, user)
        return
    if str(chat_id) not in telegram_allowed_chat_ids(config):
        with FORM_LOCK:
            FORM_STATES.pop((str(chat_id), str(user["id"])), None)
        send_form_question(config, chat_id, user,
            bot_text(config, "Utilisez /start dans votre groupe pour remplir le formulaire.",
                     "请在已配置的群组发送 /start 开始填表。"), force_reply=False)
        return
    if state.get("_step") == "more":
        send_more_question(config, chat_id, user, **state.get("_more", {}))
        return
    if state.get("duplicate_of") and not state.get("editing_submission_id"):
        record = next((item for item in load_submissions() if str(item.get("id")) == str(state["duplicate_of"])), None)
        if record:
            send_duplicate_question(config, chat_id, user, record)
            return
    if not state.get("equipe"):
        send_equipe_question(config, chat_id, user)
    elif not state.get("slot"):
        send_slot_question(config, chat_id, user)
    elif not state.get("seance"):
        send_seance_question(config, chat_id, user)
    elif not state.get("wave_date"):
        send_wave_date_question(config, chat_id, user)
    else:
        prompt = form_template(config)
        if state.get("editing_submission_id"):
            prompt = bot_text(config, "Renvoyez les informations à modifier :\n\n", "请重新发送要修改的信息：\n\n") + prompt
        send_form_question(config, chat_id, user, prompt)


STATE = {
    "running": False, "last_run_at": None, "last_ok": None,
    "last_error": None, "last_preview": "", "last_previews": {}, "next_run_at": None,
    "last_messages": {}, "last_results": [], "last_counts": {}, "preferred_slot": "13h", "last_send_at": None,
    "last_send_slot": None,
}


MAX_LOG_BYTES = 2 * 1024 * 1024
MAX_REQUEST_BODY_BYTES = 2 * 1024 * 1024
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_GOOGLE_AUTH_HOSTS = frozenset({"accounts.google.com"})
_GOOGLE_TOKEN_HOSTS = frozenset({"oauth2.googleapis.com", "www.googleapis.com"})


def _redact_secrets(text: object) -> str:
    """Scrub Telegram bot tokens, API keys, OAuth tokens, and Bearer credentials before logging or returning errors."""
    value = str(text or "")
    value = re.sub(r"bot\d{5,15}:[A-Za-z0-9_-]{10,}", "bot<redacted>", value)
    value = re.sub(r"([?&]key=)[^&\s\"'<>]+", r"\1<redacted>", value)
    value = re.sub(r"\bAIza[0-9A-Za-z_-]{16,}", "AIza<redacted>", value)
    value = re.sub(r"\bya29\.[0-9A-Za-z._-]{10,}", "ya29.<redacted>", value)
    value = re.sub(r"\b1//[0-9A-Za-z_-]{10,}", "1//<redacted>", value)
    value = re.sub(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", r"\1<redacted>", value)
    return value


def log(message: str) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        # 防止 app.log 无限膨胀：超过 2MB 归档为 .old 后重新记录
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > MAX_LOG_BYTES:
            LOG_PATH.replace(LOG_PATH.with_suffix(".log.old"))
    except OSError:
        pass
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {_redact_secrets(message)}"
    with LOG_PATH.open("a", encoding="utf-8") as file:
        file.write(line + "\n")
    print(line, flush=True)


def atomic_write_json(path: Path, data: object) -> None:
    """Publish one complete JSON file; readers never see a partially saved file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=path.name + ".", suffix=".tmp", delete=False,
        ) as file:
            temporary = Path(file.name)
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _whatsapp_bridge_request(method: str, path: str, payload: dict | None = None, timeout: int = 20) -> dict:
    body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        WHATSAPP_BRIDGE_URL + path,
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {WHATSAPP_BRIDGE_SECRET}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(detail).get("error") or detail
        except json.JSONDecodeError:
            pass
        raise RuntimeError(str(detail)[:400]) from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise RuntimeError("Baileys 服务尚未连接，请检查 WhatsApp 连接状态") from error
    if not isinstance(result, dict) or result.get("ok") is False:
        raise RuntimeError(str((result or {}).get("error") or "Baileys 请求失败")[:400])
    return result


def load_send_history() -> list[dict]:
    try:
        data = json.loads(SEND_HISTORY_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def record_send(
    channel: str, jid: str, text: str, slot: str, status: str,
    message_id: str = "", error: str = "",
) -> None:
    is_group = jid.startswith("-") if channel == "telegram" else jid.endswith("@g.us")
    record = {
        "id": uuid.uuid4().hex,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "slot": str(slot or DELIVERY_CHANNEL_NAMES[channel]).strip(),
        "channel": channel,
        "jid": jid,
        "type": "group" if is_group else "contact",
        "status": status,
        "message_id": str(message_id or ""),
        "text": str(text or "")[:600],
        "error": _redact_secrets(error)[:240],
    }
    try:
        with SEND_HISTORY_LOCK:
            history = load_send_history()
            history.insert(0, record)
            atomic_write_json(SEND_HISTORY_PATH, history[:500])
    except OSError as write_error:
        # Logging must never turn a successful send into a retry that duplicates it.
        log(f"{channel} send history write failed: {write_error}")


def whatsapp_send_text(jid: str, text: str, slot: str = "", *, account: str = "", message_id: str = "") -> dict:
    jid = str(jid or "").strip()
    if not jid.endswith(("@g.us", "@s.whatsapp.net")):
        raise ValueError("请选择有效的 WhatsApp 群组或联系人")
    message = str(text or "")
    try:
        payload = {"jid": jid, "text": message}
        if account:
            payload.update(account=account, message_id=message_id)
        result = _whatsapp_bridge_request("POST", "/send", payload)
    except Exception as error:
        record_send("whatsapp", jid, message, slot, "failed", error=str(error))
        raise
    record_send("whatsapp", jid, message, slot, "sent", str(result.get("message_id") or ""))
    return result


def whatsapp_bridge_status() -> dict:
    try:
        return _whatsapp_bridge_request("GET", "/status", timeout=4)
    except Exception as error:
        return {"ok": True, "connected": False, "state": "unavailable", "error": str(error)}


def _find_free_local_port(preferred: int) -> int:
    """Return preferred loopback port if free, otherwise pick an ephemeral free port."""
    for candidate in (preferred, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1", candidate))
                return int(probe.getsockname()[1])
        except OSError:
            continue
    return preferred


def _stop_stale_whatsapp_bridge() -> None:
    """Ensure any previous bridge holding whatsapp-auth exits before starting a new one."""
    pid_file = RUNTIME_DIR / "whatsapp_bridge_pid.json"
    if not pid_file.exists():
        return
    try:
        info = json.loads(pid_file.read_text(encoding="utf-8"))
        old_pid = int((info or {}).get("pid") or 0)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pid_file.unlink(missing_ok=True)
        return
    if old_pid > 0 and old_pid != os.getpid():
        try:
            if os.name == "nt":
                # Verify the recycled PID belongs to node.exe before terminating it.
                probe = subprocess.run(
                    ["tasklist", "/FI", f"PID eq {old_pid}", "/FO", "CSV", "/NH"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if "node.exe" in (probe.stdout or "").lower():
                    subprocess.run(
                        ["taskkill", "/PID", str(old_pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=4,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
            else:
                os.kill(old_pid, 15)
        except Exception:
            pass
    pid_file.unlink(missing_ok=True)


def start_whatsapp_bridge() -> None:
    global WHATSAPP_BRIDGE_PROCESS, WHATSAPP_BRIDGE_PORT, WHATSAPP_BRIDGE_URL
    with WHATSAPP_BRIDGE_LOCK:
        if WHATSAPP_BRIDGE_STOP.is_set():
            return
        if WHATSAPP_BRIDGE_PROCESS:
            if WHATSAPP_BRIDGE_PROCESS.poll() is None:
                return
            (RUNTIME_DIR / "whatsapp_bridge_pid.json").unlink(missing_ok=True)
        else:
            _stop_stale_whatsapp_bridge()
        bundle_root = Path(getattr(sys, "_MEIPASS", ROOT))
        script_path = bundle_root / "whatsapp-bridge" / "server.mjs"
        bundled_node = bundle_root / "node.exe"
        node_path = str(bundled_node) if bundled_node.is_file() else shutil.which("node.exe") or shutil.which("node")
        if not script_path.is_file() or not node_path:
            log("Baileys bridge unavailable: bundled server or Node.js runtime is missing")
            return
        WHATSAPP_BRIDGE_PORT = _find_free_local_port(WHATSAPP_BRIDGE_PORT)
        WHATSAPP_BRIDGE_URL = f"http://127.0.0.1:{WHATSAPP_BRIDGE_PORT}"
        env = os.environ.copy()
        # Prevent the WhatsApp bridge from inheriting the desktop API auth token.
        env.pop("SCHEDULE_DESK_API_SECRET", None)
        env.update({
            "SCHEDULE_DESK_DATA_DIR": str(DATA_DIR),
            "SCHEDULE_DESK_HTTP_PORT": str(load_config()["port"]),
            "SCHEDULE_DESK_WA_PORT": str(WHATSAPP_BRIDGE_PORT),
            "SCHEDULE_DESK_BRIDGE_SECRET": WHATSAPP_BRIDGE_SECRET,
        })
        bridge_log_path = RUNTIME_DIR / "whatsapp_bridge.log"
        try:
            if bridge_log_path.exists() and bridge_log_path.stat().st_size > MAX_LOG_BYTES:
                bridge_log_path.replace(bridge_log_path.with_suffix(".log.old"))
        except OSError:
            pass
        bridge_log = bridge_log_path.open("a", encoding="utf-8")
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            WHATSAPP_BRIDGE_PROCESS = subprocess.Popen(
                [node_path, str(script_path)],
                cwd=str(script_path.parent),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=bridge_log,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
        finally:
            bridge_log.close()
        try:
            atomic_write_json(RUNTIME_DIR / "whatsapp_bridge_pid.json", {
                "pid": WHATSAPP_BRIDGE_PROCESS.pid,
                "port": WHATSAPP_BRIDGE_PORT,
            })
        except OSError:
            pass
        log(f"Baileys bridge started pid={WHATSAPP_BRIDGE_PROCESS.pid}")


def watch_whatsapp_bridge() -> None:
    while not WHATSAPP_BRIDGE_STOP.is_set():
        try:
            start_whatsapp_bridge()
        except OSError as error:
            log(f"Baileys bridge restart failed: {error}")
        WHATSAPP_BRIDGE_STOP.wait(10)


def reconnect_whatsapp_bridge(action: str) -> dict:
    start_whatsapp_bridge()
    for attempt in range(12):
        try:
            _whatsapp_bridge_request("GET", "/status", timeout=1)
            break
        except (RuntimeError, OSError):
            if attempt == 11:
                raise
            time.sleep(0.25)
    return _whatsapp_bridge_request("POST", f"/{action}", {}, timeout=20)


def stop_whatsapp_bridge() -> None:
    global WHATSAPP_BRIDGE_PROCESS
    with WHATSAPP_BRIDGE_LOCK:
        process = WHATSAPP_BRIDGE_PROCESS
        if not process or process.poll() is not None:
            (RUNTIME_DIR / "whatsapp_bridge_pid.json").unlink(missing_ok=True)
            return
        try:
            _whatsapp_bridge_request("POST", "/shutdown", {}, timeout=2)
        except Exception:
            pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
        (RUNTIME_DIR / "whatsapp_bridge_pid.json").unlink(missing_ok=True)


def _next_whatsapp_message_id() -> int:
    global WHATSAPP_MESSAGE_ID
    with WHATSAPP_MESSAGE_ID_LOCK:
        WHATSAPP_MESSAGE_ID += 1
        return WHATSAPP_MESSAGE_ID


def _whatsapp_plain_text(value: object) -> str:
    text = str(value or "")
    text = re.sub(r"(?is)<a\b[^>]*>(.*?)</a>", r"\1", text)
    text = re.sub(r"(?i)<br\s*/?>|</(?:p|div|li)>\s*", "\n", text)
    text = re.sub(r"(?s)<[^>]+>", "", text)
    return html.unescape(text).strip()


def _send_whatsapp_telegram_payload(method: str, payload: dict) -> dict:
    chat_id = str(payload.get("chat_id") or getattr(WHATSAPP_CHANNEL, "chat_id", ""))
    text = _whatsapp_plain_text(payload.get("text"))
    buttons = []
    markup = payload.get("reply_markup") or {}
    for row in markup.get("inline_keyboard") or []:
        for button in row:
            if button.get("text") and button.get("callback_data"):
                buttons.append({"text": str(button["text"]), "data": str(button["callback_data"])})
    if buttons and all(button["data"].startswith("more_") for button in buttons):
        text += "\n" + "\n".join(f"{index}) {button['text']}" for index, button in enumerate(buttons, 1))
    elif buttons and not all(button["data"].startswith(("form_seance_", "form_equipe_")) for button in buttons):
        text += "\n\n" + "\n".join(f"{index}. {button['text']}" for index, button in enumerate(buttons, 1))
    sent = whatsapp_send_text(chat_id, text)
    message_id = _next_whatsapp_message_id()
    if buttons:
        with WHATSAPP_BUTTONS_LOCK:
            WHATSAPP_BUTTONS[(chat_id, message_id)] = buttons
            while len(WHATSAPP_BUTTONS) > 1000:
                WHATSAPP_BUTTONS.pop(next(iter(WHATSAPP_BUTTONS)))
    return {"message_id": message_id, "whatsapp_message_id": sent.get("message_id"), "method": method}


def empty_21h30_equipes() -> dict:
    return {str(number): {"chat_id": "", "whatsapp_group_jid": ""} for number in range(1, 11)}


def legacy_21h30_urls(value: object) -> list[str]:
    """Read links saved in the older per-team configuration."""
    raw = value if isinstance(value, dict) else {}
    links = []
    for number in range(1, 11):
        item = raw.get(str(number)) or raw.get(number) or {}
        if isinstance(item, dict):
            values = item.get("urls_new") or item.get("urls") or []
        elif isinstance(item, list):
            values = item
        else:
            values = []
        if isinstance(values, str):
            values = re.split(r"[\r\n]+", values)
        links.extend(str(url).strip() for url in values if str(url).strip())
    return list(dict.fromkeys(links))


def normalize_21h30_equipes(
    value: object,
    legacy_chat_ids: list[str] | None = None,
) -> dict:
    raw = value if isinstance(value, dict) else {}
    equipes = empty_21h30_equipes()
    for number in range(1, 11):
        key = str(number)
        item = raw.get(key) or raw.get(number) or {}
        chat_id = ""
        whatsapp_group_jid = ""
        if isinstance(item, dict):
            chat_id = str(item.get("chat_id") or "").strip()
            whatsapp_group_jid = str(item.get("whatsapp_group_jid") or "").strip()
        equipes[key] = {
            "chat_id": chat_id, "whatsapp_group_jid": whatsapp_group_jid,
        }
    # Migrate old global chat list into teams 1..N when no team chat is set.
    legacy_chats = [str(item).strip() for item in (legacy_chat_ids or []) if str(item).strip()]
    if legacy_chats and not any(team["chat_id"] for team in equipes.values()):
        for index, chat_id in enumerate(legacy_chats[:10], start=1):
            equipes[str(index)]["chat_id"] = chat_id
    return equipes


def parse_chat_id_list(value: object) -> list[str]:
    if isinstance(value, list):
        value = "\n".join(map(str, value))
    return list(dict.fromkeys(
        part for part in re.split(r"[\s,，;；]+", str(value or "").strip()) if part
    ))


def equipe_chat_map(config: dict) -> dict[str, str]:
    """Map equipe number -> Telegram chat_id for configured teams."""
    slot = ((config.get("slots") or {}).get("21h30") or {})
    equipes = normalize_21h30_equipes(
        slot.get("equipes"),
        legacy_chat_ids=parse_chat_id_list(config.get("telegram_chat_id")),
    )
    return {
        key: team["chat_id"]
        for key, team in equipes.items()
        if team.get("chat_id")
    }


def equipe_whatsapp_group_map(config: dict) -> dict[str, str]:
    slot = ((config.get("slots") or {}).get("21h30") or {})
    equipes = normalize_21h30_equipes(slot.get("equipes"))
    return {
        key: team["whatsapp_group_jid"]
        for key, team in equipes.items()
        if str(team.get("whatsapp_group_jid") or "").endswith("@g.us")
    }


def normalize_whatsapp_recipients(value: object) -> list[str]:
    if isinstance(value, str):
        values = re.split(r"[\s,，;；]+", value.strip())
    elif isinstance(value, list):
        values = value
    else:
        values = []
    return list(dict.fromkeys(
        jid for item in values
        if (jid := str(item or "").strip()).endswith(("@g.us", "@s.whatsapp.net"))
    ))


def parse_telegram_recipients(value: object) -> list[str]:
    chat_ids = parse_chat_id_list(value)
    if any(not re.fullmatch(r"-?[1-9][0-9]{0,15}", chat_id) for chat_id in chat_ids):
        raise ValueError("Telegram 收件人请填写数字 Chat ID，群组 ID 请保留负号")
    return chat_ids


def slot_whatsapp_recipients(config: dict, slot: str) -> list[str]:
    if isinstance(config.get("whatsapp_recipients"), list):
        return normalize_whatsapp_recipients(config["whatsapp_recipients"])
    item = ((config.get("slots") or {}).get(slot) or {})
    selected = normalize_whatsapp_recipients(item.get("recipients"))
    if slot == "21h30":
        groups = list(equipe_whatsapp_group_map(config).values())
        contacts = [jid for jid in selected if jid.endswith("@s.whatsapp.net")]
        return list(dict.fromkeys([*groups, *contacts]))
    if "recipients" not in item:
        return list(dict.fromkeys(equipe_whatsapp_group_map(config).values()))
    return selected


def slot_delivery_targets(config: dict, slot: str, *, whatsapp_only: bool = False) -> dict[str, list[str]]:
    item = config["slots"][slot]
    mode = "whatsapp" if whatsapp_only else item.get("send_channel", "whatsapp")
    return {
        channel: (
            slot_whatsapp_recipients(config, slot) if channel == "whatsapp"
            else parse_telegram_recipients(item.get("telegram_recipients"))
        )
        for channel in SLOT_SEND_CHANNELS[mode]
    }


def equipe_for_chat_id(config: dict, chat_id: object, slot: str | None = None) -> str | None:
    target = str(chat_id or "").strip()
    if not target:
        return None
    if target.endswith("@g.us") and slot != "21h30":
        team = config.get("whatsapp_group_teams", {}).get(target)
        if slot in SHARED_SHEET_SLOTS:
            return team if team in EQUIPE_OPTIONS[:10] else None
        if team:
            return team if isinstance(team, str) else None
    teams = teams_for_chat(config, target)
    return teams[0] if len(teams) == 1 else None


def teams_for_chat(config: dict, chat_id: str) -> list[str]:
    mapping = equipe_whatsapp_group_map(config) if chat_id.endswith("@g.us") else equipe_chat_map(config)
    teams = [team for team, destination in mapping.items() if destination == chat_id]
    if teams or not isinstance(config.get("whatsapp_recipients"), list):
        return teams
    assignments = config.get("whatsapp_group_teams", {}) if chat_id.endswith("@g.us") else config.get("whatsapp_contact_teams", {})
    team = assignments.get(chat_id)
    return [team] if team in EQUIPE_OPTIONS[:10] else []


def configured_sheet_links(urls: object) -> list[str]:
    if isinstance(urls, str):
        urls = urls.splitlines()
    if not isinstance(urls, list):
        return []
    return list(dict.fromkeys(str(url).strip() for url in urls if str(url).strip()))


def slot_has_urls(label: str, slot: dict) -> bool:
    if label in SHARED_SHEET_SLOTS:
        return bool(slot.get("urls_new") or slot.get("urls"))
    return bool(slot.get("group_sheets") or slot.get("team_sheets") or slot.get("team_previous_sheets"))


def slot_sheet_urls(
    config: dict, slot: str, equipe: object = None, *, chat_id: str = "",
) -> list[str]:
    item = config.get("slots", {}).get(slot) or {}
    if slot in SHARED_SHEET_SLOTS:
        return configured_sheet_links(item.get("urls_new") or item.get("urls") or [])
    if slot == "21h30":
        teams = teams_for_chat(config, chat_id) if chat_id else []
        if teams:
            keys = [str(equipe)] if equipe and str(equipe) in teams else ([] if equipe else teams)
            return list(dict.fromkeys(url for key in keys for url in team_sheet_urls(item, key)))
        if not chat_id and equipe:
            return team_sheet_urls(item, str(equipe))
    if override := (item.get("group_sheets") or {}).get(chat_id):
        return [override]
    return []


def team_sheet_urls(slot: dict, team: str) -> list[str]:
    return list(dict.fromkeys(
        url
        for field in ("team_sheets", "team_previous_sheets")
        for url in configured_sheet_links((slot.get(field) or {}).get(team))
    ))


def slot_uses_group_sheets(slot: str) -> bool:
    return slot == "21h30"


def split_delivery_teams(config: dict, slot: str, chat_id: str) -> list[str]:
    teams = teams_for_chat(config, chat_id) if slot == "21h30" else []
    return teams if len(teams) > 1 else []


def slot_delivery_scopes(config: dict, slot: str, targets: dict[str, list[str]]) -> dict[str, tuple[str, str]]:
    return {
        f"{chat}|{team}" if team else chat: (chat, team)
        for chats in targets.values() for chat in chats
        for team in split_delivery_teams(config, slot, chat) or [""]
    }


def single_form_workbook(config: dict, slot: str, chat_id: str) -> str:
    workbooks = form_workbooks(config, slot, chat_id)
    return workbooks[0] if len(workbooks) == 1 else ""


def form_workbooks(config: dict, slot: str, chat_id: str, equipe: object = None) -> list[str]:
    try:
        return workbook_ids(slot_sheet_urls(config, slot, equipe, chat_id=chat_id))
    except ValueError:
        return []


def workbook_ids(urls: list[str]) -> list[str]:
    try:
        return list(dict.fromkeys(map(spreadsheet_id, urls)))
    except ValueError:
        return []


def form_origin_fields(slot: str, workbooks: list[str]) -> dict:
    return {
        "_source_slot": slot, "source_workbook_ids": workbooks,
        "source_workbook_id": workbooks[0] if len(workbooks) == 1 else "",
    }


def followup_scope(config: dict, slot: str, chat_id: str, equipe: str = "", *, invitation_date: str = "") -> dict:
    return {"slot": slot, "workbooks": form_workbooks(config, slot, chat_id, equipe),
            "equipe": equipe or equipe_for_chat_id(config, chat_id, slot),
            "invitation_date": invitation_date or date.today().isoformat()}


def original_invitation_date(scope: dict) -> str:
    if scope.get("slot") != "21h30":
        return ""
    if scope.get("invitation_date"):
        return date.fromisoformat(scope["invitation_date"]).isoformat()
    if scope.get("created"):
        return datetime.fromtimestamp(scope["created"]).date().isoformat()
    return ""


def is_group_chat(chat_id: str) -> bool:
    return chat_id.endswith("@g.us") or chat_id.startswith("-")


def chat_slots(config: dict, chat_id: str) -> list[str]:
    slots = {slot for slot in config["slots"] if any(
        chat_id in ids for ids in slot_delivery_targets(config, slot).values()
    )}
    if is_group_chat(chat_id) and (slots or teams_for_chat(config, chat_id) or chat_id in config.get("whatsapp_group_teams", {})):
        slots.update(slot for slot in SHARED_SHEET_SLOTS if slot_sheet_urls(config, slot))
    return [slot for slot in config["slots"] if slot in slots]


def normalize_group_sheets(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(chat): url.strip() for chat, url in value.items()
            if (normalize_whatsapp_recipients([chat]) or re.fullmatch(r"-?[1-9][0-9]{0,15}", str(chat)))
            and isinstance(url, str) and url.strip()}


def normalize_team_sheets(value: object) -> dict[str, str | list[str]]:
    if not isinstance(value, dict):
        return {}
    return {str(team): links[0] if len(links) == 1 else links for team, entry in value.items()
            if str(team) in EQUIPE_OPTIONS[:10] and (links := configured_sheet_links(entry))}


def migrate_21h30_team_sheets(slot: dict, old_equipes: object) -> None:
    teams = slot["equipes"]
    group_sheets = slot["group_sheets"]
    team_sheets = slot["team_sheets"]
    for team, bindings in teams.items():
        legacy = old_equipes.get(team) if isinstance(old_equipes, dict) else None
        legacy_links = legacy_21h30_urls({"1": legacy})
        chats = [chat for chat in dict.fromkeys(bindings.values()) if chat in group_sheets
                 and sum(chat in destinations.values() for destinations in teams.values()) == 1]
        links = list(dict.fromkeys([*legacy_links, *(group_sheets[chat] for chat in chats)]))
        if team not in team_sheets and (len(links) == 1 or len(legacy_links) > 1):
            team_sheets[team] = links[0] if len(links) == 1 else legacy_links
            for chat in chats:
                if group_sheets[chat] in configured_sheet_links(team_sheets[team]):
                    del group_sheets[chat]


def normalize_whatsapp_group_teams(bindings: object) -> dict[str, str | list[str]]:
    if not isinstance(bindings, dict):
        return {}
    result = {}
    for jid, value in bindings.items():
        if not jid.endswith("@g.us"):
            continue
        values = value if isinstance(value, list) else [value]
        teams = list(dict.fromkeys(team for item in values if (team := str(item).strip()) in EQUIPE_OPTIONS))
        if teams:
            result[jid] = teams[0] if len(teams) == 1 else teams
    return result


def normalize_whatsapp_contact_teams(bindings: object) -> dict[str, str]:
    if not isinstance(bindings, dict):
        return {}
    return {jid: team for jid, team in bindings.items()
            if jid.endswith("@s.whatsapp.net") and team in EQUIPE_OPTIONS[:10]}


def load_whatsapp_group_teams(raw: dict, slots: dict) -> dict[str, str | list[str]]:
    if "whatsapp_group_teams" in raw:
        return normalize_whatsapp_group_teams(raw["whatsapp_group_teams"])
    previous_slots = raw.get("slots") or {}
    legacy = {}
    for label in ("13h", "18h"):
        previous = (previous_slots.get(label) or {}).get("group_teams")
        if isinstance(previous, dict):
            for jid, team in previous.items():
                if jid in slots[label]["recipients"]:
                    legacy.setdefault(jid, []).append(team)
    return normalize_whatsapp_group_teams(legacy)


def windows_startup_enabled() -> bool:
    if os.name != "nt":
        return False
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_QUERY_VALUE,
        ) as key:
            value, _kind = winreg.QueryValueEx(key, "ScheduleDesk")
        return bool(value)
    except OSError:
        return False


def load_config() -> dict:
    with CONFIG_LOCK:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
    if not isinstance(raw, dict):
        raise ValueError("配置文件格式错误，请恢复配置备份")
    defaults = {
        "13h": {"urls": [], "recipients": [], "send_time": "09:00", "enabled": False},
        "18h": {"urls": [], "recipients": [], "send_time": "14:00", "enabled": False},
        "21h30": {
            "urls": [],
            "recipients": [],
            "equipes": empty_21h30_equipes(),
            "send_time": "18:00",
            "enabled": False,
        },
    }
    slots = raw.get("slots") or {}
    legacy_teams = ((slots.get("21h30") or {}).get("equipes") or {})
    legacy_group_recipients = normalize_whatsapp_recipients([
        (legacy_teams.get(str(number)) or {}).get("whatsapp_group_jid", "")
        for number in range(1, 11)
    ])
    if raw.get("sheet_url") and not slots:
        defaults["13h"].update(
            urls=[str(raw["sheet_url"]).strip()],
            send_time=str(raw.get("daily_time") or "09:00"),
            enabled=bool(raw.get("enabled")),
        )
    for label, default in defaults.items():
        value = slots.get(label) or {}
        urls = configured_sheet_links(value.get("urls_new") or value.get("urls") or default["urls"])
        previous_urls = value.get("legacy_sheet_urls") or []
        shared = configured_sheet_links([*urls, *previous_urls]) if label in SHARED_SHEET_SLOTS else []
        legacy_urls = [] if label in SHARED_SHEET_SLOTS else configured_sheet_links([*previous_urls, *urls])
        default.update(
            urls=shared,
            urls_new=shared,
            legacy_sheet_urls=legacy_urls,
            send_channel=value.get("send_channel", "whatsapp"),
            telegram_recipients=parse_chat_id_list(value.get("telegram_recipients")),
            recipients=(
                normalize_whatsapp_recipients(value.get("recipients"))
                if "recipients" in value
                else (legacy_group_recipients if label in {"13h", "18h"} else [])
            ),
            send_time=str(value.get("send_time") or default["send_time"]),
            enabled=bool(value.get("enabled", default["enabled"])),
        )
        default["group_sheets"] = normalize_group_sheets(value.get("group_sheets"))
        if label == "13h":
            default["group_sheets"] = {}
        if label == "21h30":
            default["team_sheets"] = normalize_team_sheets(value.get("team_sheets"))
            default["team_previous_sheets"] = normalize_team_sheets(value.get("team_previous_sheets"))
            default["equipes"] = normalize_21h30_equipes(
                value.get("equipes"),
                legacy_chat_ids=parse_chat_id_list(raw.get("telegram_chat_id")),
            )
            if "legacy_sheet_urls" not in value:
                migrate_21h30_team_sheets(default, value.get("equipes"))
                bound_chats = {chat for bindings in default["equipes"].values() for chat in bindings.values() if chat}
                historical = [default["group_sheets"].pop(chat) for chat in bound_chats if chat in default["group_sheets"]]
                default["legacy_sheet_urls"] = configured_sheet_links([
                    *legacy_urls, *legacy_21h30_urls(value.get("equipes")), *historical,
                ])
    loaded = {
        "slots": defaults,
        "whatsapp_group_teams": load_whatsapp_group_teams(raw, defaults),
        "whatsapp_recipients": (normalize_whatsapp_recipients(raw["whatsapp_recipients"])
                                if isinstance(raw.get("whatsapp_recipients"), list) else None),
        "whatsapp_contact_teams": normalize_whatsapp_contact_teams(raw.get("whatsapp_contact_teams")),
        "marker": str(raw.get("marker") or "WSP1").strip(),
        "days": max(1, min(8, int(raw.get("days") or 8))),
        "call_link_count": call_link_count(raw),
        "automatic_reports_enabled": bool(raw.get(
            "automatic_reports_enabled", any(
                slot["enabled"] and (slot_has_urls(label, slot) or slot.get("group_sheets"))
                for label, slot in defaults.items()
            ),
        )),
        "daily_report_time": str(raw.get("daily_report_time") or "00:00"),
        "weekly_report_time": str(raw.get("weekly_report_time") or "00:40"),
        # Session reports used to be hard-coded as slot start + 3h.
        "session_report_time_13h": str(raw.get("session_report_time_13h") or "16:00"),
        "session_report_time_18h": str(raw.get("session_report_time_18h") or "21:00"),
        "session_report_time_21h30": str(raw.get("session_report_time_21h30") or "00:30"),
        "telegram_bot_token": _unprotect_config_secret(raw.get("telegram_bot_token"), "telegram_bot_token"),
        "telegram_chat_id": str(raw.get("telegram_chat_id") or "").strip(),
        "telegram_alert_chat_id": str(raw.get("telegram_alert_chat_id") or "").strip(),
        "start_with_windows": (
            bool(raw.get("start_with_windows"))
            if "start_with_windows" in raw
            else windows_startup_enabled()
        ),
        "bot_language": bot_language(raw),
        "host": _normalize_loopback_host(raw.get("host")),
        "port": _normalize_local_port(raw.get("port")),
        "gemini": _load_gemini_defaults(raw.get("gemini") or {}),
    }
    # Keep top-level telegram_chat_id as a flattened cache of team chats.
    team_chats = [
        defaults["21h30"]["equipes"][str(number)]["chat_id"]
        for number in range(1, 11)
        if defaults["21h30"]["equipes"][str(number)].get("chat_id")
    ]
    if team_chats:
        loaded["telegram_chat_id"] = "\n".join(team_chats)
    return loaded


def _normalize_loopback_host(raw_host: object) -> str:
    host = str(raw_host or "127.0.0.1").strip().lower()
    return host if host in _LOOPBACK_HOSTS else "127.0.0.1"


def _normalize_local_port(raw_port: object) -> int:
    try:
        port = int(raw_port or 3898)
    except (TypeError, ValueError):
        return 3898
    return port if 1024 <= port <= 65535 else 3898


def _unprotect_config_secret(raw_value: object, field_name: str) -> str:
    try:
        return security_vault.unprotect_secret(str(raw_value or "").strip())
    except RuntimeError:
        log(f"config secret could not be decrypted ({field_name}); clearing field")
        return ""


def _load_gemini_defaults(raw: object) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    model = str(raw.get("model") or "").strip() or "gemini-3.5-flash-lite"
    return {
        "api_key": _unprotect_config_secret(raw.get("api_key"), "gemini.api_key"),
        "model": model,
    }


# 前端下拉的推荐值(可自定义填写任意模型名,不再强制白名单校验)。
GEMINI_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.5-live-translate",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.0-flash",
)


def _sanitize_config_for_client(config: dict) -> dict:
    """Return a copy of config for UI/API responses without exposing saved plaintext secrets."""
    sanitized = dict(config)
    has_bot_token = bool(str(sanitized.get("telegram_bot_token") or "").strip())
    sanitized["telegram_bot_token"] = ""
    sanitized["has_telegram_bot_token"] = has_bot_token
    gemini_cfg = dict(sanitized.get("gemini") or {})
    has_gemini_key = bool(str(gemini_cfg.get("api_key") or "").strip())
    gemini_cfg["api_key"] = ""
    sanitized["gemini"] = gemini_cfg
    sanitized["has_gemini_api_key"] = has_gemini_key
    return sanitized


def save_config(data: dict) -> dict:
    if not isinstance(data, dict):
        raise ValueError("配置必须是 JSON 对象")
    with CONFIG_LOCK:
        return _save_config_locked(data)


def _save_config_locked(data: dict, *, persist: bool = True) -> dict:
    config = load_config()
    existing_bot_token = str(config.get("telegram_bot_token") or "").strip()
    existing_gemini_key = str((config.get("gemini") or {}).get("api_key") or "").strip()
    for key in config:
        if key not in {"slots", "whatsapp_group_teams", "host"} and key in data:
            config[key] = data[key]
    if data.get("clear_telegram_bot_token") is True:
        config["telegram_bot_token"] = ""
    elif "telegram_bot_token" in data:
        submitted_bot_token = str(data.get("telegram_bot_token") or "").strip()
        config["telegram_bot_token"] = submitted_bot_token or existing_bot_token
    if "whatsapp_recipients" in data:
        if not isinstance(data["whatsapp_recipients"], list):
            raise ValueError("统一 WhatsApp 收件人名单格式错误")
        config["whatsapp_recipients"] = normalize_whatsapp_recipients(data["whatsapp_recipients"])
    if "whatsapp_contact_teams" in data:
        config["whatsapp_contact_teams"] = normalize_whatsapp_contact_teams(data["whatsapp_contact_teams"])
    if "whatsapp_group_teams" in data:
        updates = data["whatsapp_group_teams"]
        if not isinstance(updates, dict) or any(
            not jid.endswith("@g.us") or (team != "" and team not in EQUIPE_OPTIONS)
            for jid, team in updates.items()
        ):
            raise ValueError("WhatsApp 群组绑定格式错误")
        config["whatsapp_group_teams"] = normalize_whatsapp_group_teams({
            **config["whatsapp_group_teams"], **updates,
        })
    if "slots" in data:
        if not isinstance(data["slots"], dict):
            raise ValueError("时段配置格式错误")
        for label, slot in data["slots"].items():
            if label not in config["slots"] or not isinstance(slot, dict):
                raise ValueError("时段配置格式错误")
            previous = config["slots"][label]
            config["slots"][label] = {
                "send_channel": previous["send_channel"],
                "recipients": previous["recipients"],
                "telegram_recipients": previous["telegram_recipients"],
                "group_sheets": previous.get("group_sheets", {}),
                "team_sheets": previous.get("team_sheets", {}),
                "team_previous_sheets": previous.get("team_previous_sheets", {}),
                **slot,
                "legacy_sheet_urls": previous["legacy_sheet_urls"],
            }
            if label in SHARED_SHEET_SLOTS and "urls_new" not in slot and "urls" not in slot:
                config["slots"][label]["urls"] = previous["urls"]
    if config.get("bot_language") not in {"fr", "zh"}:
        raise ValueError("机器人语言请选择中文或法语")
    if not isinstance(config["automatic_reports_enabled"], bool):
        raise ValueError("自动报告开关必须是布尔值")
    if "gemini" in data or data.get("clear_gemini_api_key") is True:
        raw_gemini = data.get("gemini")
        updated_gemini = _load_gemini_defaults(raw_gemini if isinstance(raw_gemini, dict) else config.get("gemini") or {})
        if data.get("clear_gemini_api_key") is True or (isinstance(raw_gemini, dict) and raw_gemini.get("clear_api_key") is True):
            updated_gemini["api_key"] = ""
        elif not str(updated_gemini.get("api_key") or "").strip():
            updated_gemini["api_key"] = existing_gemini_key
        config["gemini"] = updated_gemini
    for transient_key in ("clear_telegram_bot_token", "clear_gemini_api_key", "has_telegram_bot_token", "has_gemini_api_key"):
        config.pop(transient_key, None)
    config["days"] = max(1, min(8, int(config["days"] or 8)))
    count = config["call_link_count"]
    if type(count) is not int or count < 1:
        raise ValueError("WhatsApp 通话链接数量请输入大于 0 的整数")
    for key, label in (
        ("daily_report_time", "日报发送时间"),
        ("weekly_report_time", "周报发送时间"),
        ("session_report_time_13h", "13h 场次报告时间"),
        ("session_report_time_18h", "18h 场次报告时间"),
        ("session_report_time_21h30", "21h30 场次报告时间"),
    ):
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(config.get(key) or "")):
            raise ValueError(f"{label}格式必须是 HH:MM")
    for label in ("13h", "18h", "21h30"):
        slot = (config.get("slots") or {}).get(label) or {}
        send_time = str(slot.get("send_time") or "")
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", send_time):
            raise ValueError(f"{label} 的发送时间格式必须是 HH:MM")
        new_urls = configured_sheet_links(slot.get("urls_new") or slot.get("urls") or [])
        mode = slot.get("send_channel", "whatsapp")
        if not isinstance(mode, str) or mode not in SLOT_SEND_CHANNELS:
            raise ValueError(f"{label} 的发送渠道请选择 WhatsApp、Telegram 或两个都发")
        shared = new_urls if label in SHARED_SHEET_SLOTS else []
        for url in shared:
            if any(char.isspace() for char in url):
                raise ValueError(f"{label} Google 表格链接请每行填写一个")
            spreadsheet_id(url)
        saved = {
            "urls": shared,
            "urls_new": shared,
            "legacy_sheet_urls": configured_sheet_links([
                *slot["legacy_sheet_urls"], *(new_urls if label not in SHARED_SHEET_SLOTS else []),
            ]),
            "recipients": normalize_whatsapp_recipients(slot.get("recipients")),
            "send_channel": mode,
            "telegram_recipients": parse_telegram_recipients(slot.get("telegram_recipients")),
            "send_time": send_time,
            "enabled": bool(slot.get("enabled")),
        }
        saved["group_sheets"] = normalize_group_sheets(slot.get("group_sheets"))
        if label == "13h":
            saved["group_sheets"] = {}
        if label == "21h30":
            for url in saved["group_sheets"].values():
                if any(char.isspace() for char in url):
                    raise ValueError(f"{label} 每个收件人的专用表只能填一个链接")
                spreadsheet_id(url)
            for field in ("team_sheets", "team_previous_sheets"):
                saved[field] = normalize_team_sheets(slot.get(field))
                for entry in saved[field].values():
                    for url in configured_sheet_links(entry):
                        if any(char.isspace() for char in url):
                            raise ValueError(f"{label} 的分组表格请每行填写一个链接")
                        spreadsheet_id(url)
            saved["equipes"] = normalize_21h30_equipes(
                slot.get("equipes"),
                legacy_chat_ids=parse_chat_id_list(config.get("telegram_chat_id")),
            )
        config["slots"][label] = saved
    for label in data.get("slots", {}):
        if persist and config["slots"][label]["enabled"]:
            validate_slot_routes(config, label, slot_delivery_targets(config, label))
    team_chats = [
        config["slots"]["21h30"]["equipes"][str(number)]["chat_id"]
        for number in range(1, 11)
        if config["slots"]["21h30"]["equipes"][str(number)].get("chat_id")
    ]
    if team_chats:
        config["telegram_chat_id"] = "\n".join(team_chats)
    config["host"] = _normalize_loopback_host(config.get("host"))
    config["port"] = _normalize_local_port(config.get("port"))
    if persist:
        atomic_write_json(CONFIG_PATH, security_vault.protect_config_for_disk(config))
        try:
            os.chmod(CONFIG_PATH, 0o600)
        except OSError:
            pass
        set_windows_startup(config["start_with_windows"])
    return config


def set_windows_startup(enabled: bool) -> None:
    if os.name != "nt":
        return
    import winreg

    run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                desktop_path = os.environ.get("SCHEDULE_DESK_DESKTOP_PATH", "").strip()
                if desktop_path:
                    # Reject UNC paths, env expansions, non-exe targets, and control characters.
                    if (
                        desktop_path.startswith("\\\\")
                        or any(ch in desktop_path for ch in ('"', "%", "\r", "\n", "\0"))
                        or not re.match(r"^[A-Za-z]:\\", desktop_path)
                        or not desktop_path.lower().endswith(".exe")
                        or not Path(desktop_path).is_file()
                    ):
                        raise ValueError("Invalid SCHEDULE_DESK_DESKTOP_PATH for startup registration")
                    command = [desktop_path]
                else:
                    command = [sys.executable]
                    if not getattr(sys, "frozen", False):
                        command.append(str(ROOT / "app.py"))
                winreg.SetValueEx(key, "ScheduleDesk", 0, winreg.REG_SZ, subprocess.list2cmdline(command))
            else:
                try:
                    winreg.DeleteValue(key, "ScheduleDesk")
                except FileNotFoundError:
                    pass
    except OSError as error:
        log(f"windows startup registry update skipped: {error}")


def telegram_chat_ids(config: dict) -> list[str]:
    """All destination group chats: team chats first, else legacy global list."""
    team_chats = list(dict.fromkeys(equipe_chat_map(config).values()))
    if team_chats:
        return team_chats
    return parse_chat_id_list(config.get("telegram_chat_id"))


def telegram_allowed_chat_ids(config: dict) -> set[str]:
    slot_wa_groups = {
        jid
        for slot_name in ("13h", "18h", "21h30")
        for jid in slot_whatsapp_recipients(config, slot_name)
        if jid.endswith("@g.us")
    }
    slot_telegram_chats = {
        chat_id
        for slot in (config.get("slots") or {}).values()
        if slot.get("send_channel") in ("telegram", "both")
        for chat_id in parse_chat_id_list(slot.get("telegram_recipients"))
    }
    return (
        set(telegram_chat_ids(config))
        | {str(config.get("telegram_alert_chat_id") or "").strip()}
        | set(equipe_whatsapp_group_map(config).values())
        | (set(config.get("whatsapp_group_teams", {})) if any(slot_sheet_urls(config, slot) for slot in SHARED_SHEET_SLOTS) else set())
        | slot_wa_groups
        | slot_telegram_chats
    ) - {""}


class TelegramRejected(RuntimeError):
    """Telegram confirmed that this request did not create a message."""


def telegram_api(config: dict, method: str, payload: dict, timeout: int = 30):
    if getattr(WHATSAPP_CHANNEL, "active", False):
        if method in {"sendMessage", "editMessageText"}:
            return _send_whatsapp_telegram_payload(method, payload)
        if method in {"answerCallbackQuery", "editMessageReplyMarkup", "deleteMessage"}:
            return {}
    token = str(config.get("telegram_bot_token") or "").strip()
    if not token:
        raise TelegramRejected("请先在全局设置填写 Telegram Bot Token")
    if not re.fullmatch(r"\d{1,15}:[A-Za-z0-9_-]{4,128}", token):
        raise TelegramRejected("Telegram Bot Token 格式无效")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{1,64}", str(method or "")):
        raise ValueError("Invalid Telegram API method")
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        try:
            result = json.loads(error.read().decode())
        except (OSError, ValueError) as response_error:
            raise RuntimeError(f"Telegram HTTP {error.code}") from response_error
    except urllib.error.URLError as error:
        if isinstance(error.reason, (ConnectionRefusedError, socket.gaierror)):
            raise TelegramRejected("无法连接 Telegram，稍后可重试") from error
        raise RuntimeError(_redact_secrets(error)) from error
    if not result.get("ok"):
        code = result.get("error_code")
        rejected = result.get("ok") is False and code in {400, 401, 403, 404, 409, 413, 429}
        error_type = TelegramRejected if rejected else RuntimeError
        raise error_type(result.get("description") or "Telegram 发送失败")
    return result.get("result")


def send_telegram(config: dict, text: str, chat_id: str | None = None) -> int:
    chat_id = chat_id or next(iter(telegram_chat_ids(config)), "")
    if not chat_id:
        raise ValueError("请先在 21h30 的群组配置中填写 Chat ID")
    if len(text) > 4096:
        raise ValueError("Telegram 单条消息超过 4096 字符，请减少读取日期数量")
    result = telegram_api(config, "sendMessage", {
        "chat_id": chat_id,
        "text": text,
        "link_preview_options": {"is_disabled": True},
    })
    return int((result or {}).get("message_id") or 0)






def telegram_followup_text(config: dict, slot: str, equipe: str, labels: dict) -> str:
    prompt = labels["ask_registration"] + bot_text(
        config, "\n/language — Choisir ma langue", "\n/language — 选择我的语言")
    return f"{invitation_title(config, slot, equipe)} · {prompt}" if equipe else prompt


def send_telegram_slot_message(
    config: dict, slot: str, chat_id: str, message: str | None, *, equipe: str = "", invitation_date: str = "",
) -> int:
    text = message
    if text is None:
        config = {**config, "bot_language": config.get("_group_language", bot_language(config))}
        labels = terms_for(config)
        text = telegram_followup_text(config, slot, equipe, labels)
    try:
        if message is None:
            prompt_id = secrets.token_urlsafe(12)
            with TASK_RUNS_LOCK:
                entries = load_followups(TELEGRAM_FOLLOWUPS_KEY)
                entries[prompt_id] = {
                    **followup_scope(config, slot, chat_id, equipe, invitation_date=invitation_date),
                    "chat_id": chat_id, "created": time.time(),
                    "account": str(config.get("telegram_bot_token") or "").partition(":")[0],
                }
                save_task_runs({TELEGRAM_FOLLOWUPS_KEY: entries})
            result = telegram_api(config, "sendMessage", {
                "chat_id": chat_id,
                "text": text,
                "reply_markup": {"inline_keyboard": [[
                    {"text": labels["choice_yes"], "callback_data": f"follow_yes:{prompt_id}"},
                    {"text": labels["choice_no"], "callback_data": f"follow_no:{prompt_id}"},
                ]]},
            })
            message_id = int((result or {}).get("message_id") or 0)
        else:
            message_id = send_telegram(config, text, chat_id)
    except Exception as error:
        record_send("telegram", chat_id, text, slot, "failed", error=str(error))
        raise
    record_send("telegram", chat_id, text, slot, "sent", str(message_id))
    return message_id


def invitation_title(config: dict, slot: str, equipe: str, profile: dict | None = None) -> str:
    if not equipe:
        return slot
    profile = profile or load_terminology()
    label = (group_label(equipe, config, profile) if profile["presentation"]["show_group_labels"]
             else TERMINOLOGY_DEFAULTS["group_aliases"].get(equipe, ""))
    return f"{slot} · {label}" if label else slot


def whatsapp_followup_prompt(slot: str, equipe: str = "", profile: dict | None = None) -> str:
    config = {"bot_language": "fr"}
    profile = profile or load_terminology()
    labels = terms_for(config, profile)
    return (
        f"{invitation_title(config, slot, equipe, profile)} · {labels['ask_registration']}\n"
        + labels["poll_instruction"]
    )


def validate_slot_routes(config: dict, slot: str, targets: dict[str, list[str]]) -> None:
    for channel, chats in targets.items():
        if not chats:
            if channel == "whatsapp":
                raise ValueError("请先在「统一收件人」中勾选并保存 WhatsApp 群组或联系人")
            raise ValueError(f"请先为 {slot} 配置 Telegram 收件人")
    if slot in SHARED_SHEET_SLOTS:
        if not slot_sheet_urls(config, slot):
            raise ValueError(f"请先填写 {slot} 的共享 Google 表格链接")
        return
    for chat, team in slot_delivery_scopes(config, slot, targets).values():
        if not slot_sheet_urls(config, slot, team, chat_id=chat):
            profile = load_terminology()
            destination = report_destination(chat, profile["presentation"])
            if chat.endswith(("@g.us", "@s.whatsapp.net")) and isinstance(config.get("whatsapp_recipients"), list) and not teams_for_chat(config, chat):
                group_name = terms_for({"bot_language": "zh"}, profile)["group"]
                raise ValueError(f"21h30 的 {destination} 缺少{group_name}归属，请设置该群或联系人的{group_name}")
            hint = group_label(team or equipe_for_chat_id(config, chat, slot), {"bot_language": "zh"}, profile)
            raise ValueError(f"{slot} {destination} {hint} 缺少专用表格链接")


def build_slot_delivery_queue(
    slot: str, targets: dict[str, list[str]], messages: list[str] | dict[str, list[str]],
) -> list[dict]:
    queue = []
    for channel, chat_ids in targets.items():
        if not chat_ids:
            raise ValueError(f"请先为 {slot} 配置 {DELIVERY_CHANNEL_NAMES[channel]} 收件人")
        for chat_id in chat_ids:
            scopes = [(key.partition("|")[2], content) for key, content in messages.items()
                      if key == chat_id or key.startswith(chat_id + "|")] if isinstance(messages, dict) else [("", messages)]
            for team, content in scopes:
                if not content:
                    continue
                for message in ([*content, None] if is_group_chat(chat_id) else content):
                    item = {"channel": channel, "chat_id": chat_id, "text": message, "sent": False}
                    if team:
                        item["equipe"] = team
                    queue.append(item)
    return queue


def load_followups(key: str) -> dict:
    entries = load_task_runs().get(key) or {}
    cutoff = time.time() - WHATSAPP_POLL_TTL
    return {key: entry for key, entry in entries.items() if entry["created"] > cutoff}


def load_whatsapp_followups() -> dict:
    return load_followups(WHATSAPP_POLLS_KEY)


def _send_whatsapp_followup_prompt(
    config: dict, group_jid: str, slot: str, poll_id: str, *, equipe: str = "", invitation_date: str = "",
) -> str:
    profile = load_terminology()
    text = whatsapp_followup_prompt(slot, equipe, profile)
    labels = terms_for({"bot_language": "fr"}, profile)
    options = [labels["poll_yes"], labels["poll_no"]]
    account = str(whatsapp_bridge_status().get("account_jid") or "")
    if not account:
        raise ValueError("请先连接 WhatsApp 账号")
    with TASK_RUNS_LOCK:
        entries = load_whatsapp_followups()
        identity = {"chat_id": group_jid, "slot": slot, "account": account,
                    "sheets": slot_sheet_urls(config, slot, equipe, chat_id=group_jid)}
        if equipe:
            identity["equipe"] = equipe
        previous = entries.get(poll_id)
        if previous and any(previous.get(key) != value for key, value in identity.items()):
            raise ValueError("投票的群组、时段、账号或表格已变更")
        if not previous:
            entries[poll_id] = {**identity, **followup_scope(config, slot, group_jid, equipe, invitation_date=invitation_date),
                                "created": time.time(), "published": False, "started": []}
            save_task_runs({WHATSAPP_POLLS_KEY: entries})
    try:
        sent = _whatsapp_bridge_request("POST", "/poll", {
            "jid": group_jid, "text": text, "options": options, "message_id": poll_id, "account": account,
        })
        if sent.get("message_id") != poll_id:
            raise RuntimeError("WhatsApp 返回的投票编号不正确")
    except Exception as error:
        record_send("whatsapp", group_jid, text, slot, "failed", error=str(error))
        raise
    with TASK_RUNS_LOCK:
        entries = load_whatsapp_followups()
        if poll_id in entries:
            entries[poll_id]["published"] = True
            save_task_runs({WHATSAPP_POLLS_KEY: entries})
    record_send("whatsapp", group_jid, text, slot, "sent", poll_id)
    return poll_id


WHATSAPP_SEND_DELAY_MIN_SEC = 3.0
WHATSAPP_SEND_DELAY_MAX_SEC = 4.5


def _whatsapp_send_delay() -> float:
    """Randomize delay between WhatsApp messages to reduce burst rate-limit risk."""
    return random.uniform(WHATSAPP_SEND_DELAY_MIN_SEC, WHATSAPP_SEND_DELAY_MAX_SEC)


def delivery_receipt_key(config: dict, day: str, slot: str, channel: str, account: str, item: dict) -> str:
    team = item.get("equipe") or ""
    urls = slot_sheet_urls(config, slot, team, chat_id=item["chat_id"])
    owner = account.split("@", 1)[0].split(":", 1)[0] if channel == "whatsapp" else account
    identity = [day, slot, channel, owner, item["chat_id"], workbook_ids(urls) or urls, item["text"]]
    if team:
        identity.append(team)
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


def send_slot_delivery(config, slot, channel, item, checkpoint, account, receipt_key, delivery_day):
    chat_id, message = item["chat_id"], item["text"]
    team = item.get("equipe") or ""
    if channel == "telegram":
        return send_telegram_slot_message(config, slot, chat_id, message, equipe=team, invitation_date=delivery_day)
    outbound_id = "3EB0" + receipt_key[:18].upper() if receipt_key else ""
    if message is not None:
        return whatsapp_send_text(chat_id, message, slot=slot, account=account, message_id=outbound_id).get("message_id")
    if not item.get("poll_id"):
        item["poll_id"] = outbound_id or ("3EB0" + secrets.token_hex(9).upper())
        if checkpoint is not None:
            checkpoint()
    return _send_whatsapp_followup_prompt(
        config, chat_id, slot, item["poll_id"], equipe=team, invitation_date=delivery_day,
    )


def prior_delivery_receipt(config: dict, runs: dict, day: str, slot: str, channel: str,
                           account: str, item: dict) -> str | None:
    # Upgrades may have an in-flight batch written before shared receipts existed.
    routes = slot_route_signature(config, slot, slot_delivery_targets(config, slot))
    owner_key = "account_jid" if channel == "whatsapp" else "telegram_bot_id"
    for kind, day_key in (("manual", "date"), ("send", "target")):
        batch = runs.get(f"delivery:{kind}:{slot}") or {}
        if batch.get(day_key) != day or batch.get("routes") != routes or batch.get(owner_key) != account:
            continue
        for delivered in batch.get("queue", []):
            if (delivered.get("sent") and delivered.get("channel", "whatsapp") == channel
                    and delivered.get("chat_id") == item["chat_id"] and delivered.get("text") == item["text"]
                    and delivered.get("equipe") == item.get("equipe")):
                return str(delivered.get("message_id") or "")
    return None


def deliver_slot_queue(config: dict, slot: str, channel: str, queue: list[dict], checkpoint=None, stop=None,
                       *, account: str = "", delivery_day: str = "") -> list[str]:
    failures = []
    blocked_destinations = set()
    for index, item in enumerate(queue):
        if stop is not None and stop.is_set():
            break
        chat_id = item["chat_id"]
        destination = (chat_id, item.get("equipe"))
        if destination in blocked_destinations:
            continue
        try:
            with SLOT_DELIVERY_LOCK:
                delivery_day = delivery_day or date.today().isoformat()
                receipt_key = delivery_receipt_key(config, delivery_day, slot, channel, account, item) if account else ""
                runs = load_task_runs() if receipt_key else {}
                all_receipts = runs.get("delivery:receipts") or {}
                receipts = all_receipts.get(delivery_day, {})
                previous = receipts.get(receipt_key)
                if receipt_key and previous is None:
                    previous = prior_delivery_receipt(config, runs, delivery_day, slot, channel, account, item)
                if previous is not None:
                    item.update(sent=True, message_id=previous, already_sent=True)
                else:
                    message_id = send_slot_delivery(config, slot, channel, item, checkpoint, account, receipt_key, delivery_day)
                    item.update(sent=True, message_id=str(message_id or ""))
                if receipt_key and receipt_key not in receipts:
                    receipts[receipt_key] = item["message_id"]
                    cutoff = (date.today() - timedelta(days=1)).isoformat()
                    saved = {day: receipts_for_day for day, receipts_for_day in all_receipts.items() if day >= cutoff}
                    saved[delivery_day] = receipts
                    save_task_runs({"delivery:receipts": saved})
        except Exception as error:
            blocked_destinations.add(destination)
            failures.append(f"{chat_id}: {error}")
        else:
            if checkpoint is not None:
                checkpoint()
        if index + 1 < len(queue) and not item.get("already_sent"):
            delay = _whatsapp_send_delay() if channel == "whatsapp" else 1
            if stop is None:
                time.sleep(delay)
            else:
                stop.wait(delay)
    return failures


def _delivery_retry_later(pending: dict) -> None:
    attempts = int(pending.get("attempts") or 0) + 1
    pending.update(attempts=attempts, next_retry_at=time.time() + min(3600, 60 * 2 ** min(attempts - 1, 6)))


def slot_route_signature(config: dict, slot: str, targets: dict[str, list[str]]) -> str:
    routes = [(channel, chat, slot_sheet_urls(config, slot, chat_id=chat))
              for channel, ids in targets.items() for chat in sorted(ids)]
    profile = load_terminology()
    labels = terms_for(config, profile)
    options = profile["presentation"]
    vocabulary = [labels[key] for key in ("activity", "session", "group_link", "call_link", "ask_registration")]
    vocabulary.append(terms_for({"bot_language": "fr"}, profile)["ask_registration"])
    if options["show_group_labels"]:
        vocabulary.extend([labels["group"], profile["group_aliases"]])
    signature = [routes, config.get("marker"), config.get("days"), bot_language(config), options["show_source_details"], vocabulary]
    choice_keys = {"choice_yes", "choice_no", "poll_yes", "poll_no", "poll_instruction"}
    custom_choices = {
        language: {key: profile[language][key] for key in sorted(choice_keys)
                   if profile[language][key] != TERMINOLOGY_DEFAULTS[language][key]}
        for language in ("zh", "fr")
    }
    if any(custom_choices.values()):
        signature.append(custom_choices)
    count = call_link_count(config)
    if count != DEFAULT_CALL_LINK_COUNT:
        signature.append(count)
    if slot == "21h30" and (config["slots"][slot].get("team_sheets") or config["slots"][slot].get("team_previous_sheets")):
        scoped_routes = [
            (chat, team or equipe_for_chat_id(config, chat, slot), slot_sheet_urls(config, slot, team, chat_id=chat))
            for chat, team in sorted(slot_delivery_scopes(config, slot, targets).values())
        ]
        signature.extend([scoped_routes, options["show_group_labels"], profile["group_aliases"],
                          profile["fr"]["group"], labels["group"]])
    return hashlib.sha256(json.dumps(
        signature,
        ensure_ascii=False, sort_keys=True,
    ).encode()).hexdigest()


def check_delivery_account(config: dict, channel: str, pending: dict, checkpoint) -> str:
    if channel == "whatsapp":
        status = _whatsapp_bridge_request("GET", "/status", timeout=4)
        key, account = "account_jid", str(status.get("account_jid") or "")
        if not status.get("connected") or not account:
            raise ValueError("请在 WhatsApp 页面连接账号")
    else:
        key, account = "telegram_bot_id", str(config.get("telegram_bot_token") or "").partition(":")[0].strip()
        if not account:
            raise ValueError("请在设置与备份填写 Telegram Bot Token")
    if key not in pending:
        pending[key] = account
        checkpoint()
    elif pending[key] != account:
        raise ValueError("发送账号已变更，已暂停该批消息")
    return account


def _send_scheduled_messages(config: dict, label: str, target: str, pending: dict) -> bool:
    """Keep each successful message when another destination needs a retry."""
    key = f"delivery:send:{label}"
    if target != date.today().isoformat():
        log(f"{label} skipped expired link delivery: {target}")
        save_task_runs({f"send:{label}": target, key: None})
        return True
    targets = slot_delivery_targets(config, label)
    validate_slot_routes(config, label, targets)
    routes = slot_route_signature(config, label, targets)
    if "queue" in pending and pending.get("routes") != routes:
        raise ValueError(f"{label} 收件人、表格或词汇已变更，旧消息暂停补发，请重新预览发送")

    def checkpoint():
        save_task_runs({key: pending})

    if "queue" not in pending or pending.get("waiting"):
        scanned = run_scan(config, {label}, save_preview=False)
        messages = slot_scan_messages(config, label, scanned["results"], targets, scanned.get("sheet_errors")) if "results" in scanned else {
            chat: scanned["messages"].get(label, []) for ids in targets.values() for chat in ids
        }
        waiting = set(pending.get("waiting", messages))
        additions = build_slot_delivery_queue(label, targets, {chat: content for chat, content in messages.items() if chat in waiting})
        pending.update(target=target, routes=routes, queue=[*pending.get("queue", []), *additions],
                       waiting=sorted(chat for chat in waiting if not messages.get(chat)))
        checkpoint()

    # Pending queues from earlier releases contain WhatsApp items without a channel.
    queue = [
        item for item in pending["queue"]
        if item.get("sent") or item["chat_id"] in targets.get(item.get("channel", "whatsapp"), [])
    ]
    if len(queue) != len(pending["queue"]):
        log(f"{label} cancelled {len(pending['queue']) - len(queue)} queued messages for removed destinations")
        pending["queue"] = queue
        checkpoint()

    failures = []
    for channel in targets:
        if STOP_EVENT.is_set():
            break
        outstanding = [
            item for item in queue
            if not item.get("sent") and item.get("channel", "whatsapp") == channel
        ]
        if not outstanding:
            continue
        name = DELIVERY_CHANNEL_NAMES[channel]
        try:
            account = check_delivery_account(config, channel, pending, checkpoint)
            errors = deliver_slot_queue(config, label, channel, outstanding, checkpoint, STOP_EVENT,
                                        account=account, delivery_day=target)
            failures.extend(f"{name} {error}" for error in errors)
        except Exception as error:
            failures.append(f"{name} {error}")
    if pending.get("waiting"):
        failures.append(f"{label} 有 {len(pending['waiting'])} 个收件对象的表格暂无内容，稍后重试")
    if failures:
        raise RuntimeError("；".join(failures))
    if any(not item.get("sent") for item in queue):
        return False

    save_task_runs({f"send:{label}": target, key: None})
    with STATE_LOCK:
        STATE.update(last_send_at=time.strftime("%Y-%m-%d %H:%M:%S"), last_send_slot=label)
    log(f"{label} scheduled delivery complete: {len(queue)} messages")
    return True


def normalize_submission_fields(record: dict) -> dict:
    # Read older records and backups without carrying the previous field name into the release.
    for key in list(record):
        if label_fingerprint(key) == "c3792d9b3285564b":
            record.setdefault("participant_name", record.pop(key))
            break
    return record


def load_submissions() -> list[dict]:
    with SUBMISSIONS_LOCK:
        if not SUBMISSIONS_PATH.exists():
            return []
        try:
            data = json.loads(SUBMISSIONS_PATH.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                return []
            return [normalize_submission_fields(record) for record in data if isinstance(record, dict)]
        except json.JSONDecodeError:
            # Quarantine the corrupt file instead of silently dropping it:
            # callers treat [] as "no data" and the next save would otherwise
            # permanently overwrite the only (damaged) copy on disk.
            stamp = time.strftime("%Y%m%d-%H%M")
            quarantine = SUBMISSIONS_PATH.with_name(f"telegram_submissions.corrupt-{stamp}.json")
            try:
                SUBMISSIONS_PATH.replace(quarantine)
                log(f"submissions corrupt, quarantined to {quarantine.name}")
            except OSError as error:
                log(f"submissions corrupt, quarantine failed: {error}")
            return []
        except OSError:
            return []


def write_submissions(records: list[dict]) -> None:
    with SUBMISSIONS_LOCK:
        atomic_write_json(SUBMISSIONS_PATH, [normalize_submission_fields(dict(record)) for record in records])


def _backup_dir() -> Path:
    return RUNTIME_DIR / "backups"


def _backup_sources() -> dict[str, Path]:
    return {
        "telegram_submissions.json": SUBMISSIONS_PATH,
        "config.json": CONFIG_PATH,
        "task_runs.json": TASK_RUNS_PATH,
        "telegram_offset.json": TELEGRAM_OFFSET_PATH,
        "telegram_user_languages.json": USER_LANGUAGES_PATH,
        "telegram_user_names.json": USER_NAMES_PATH,
    }


def _prune_data_backups() -> int:
    root = _backup_dir()
    if not root.exists():
        return 0
    cutoff = date.today() - timedelta(days=BACKUP_KEEP_DAYS)
    removed = 0
    for child in root.iterdir():
        if not child.is_dir():
            continue
        try:
            if not backup_id_valid(child.name):
                continue
            day = date.fromisoformat(child.name[:10])
        except ValueError:
            continue
        if day < cutoff:
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
    if removed:
        log(f"backup: pruned {removed} snapshot(s) older than {BACKUP_KEEP_DAYS} days")
    return removed


def backup_id_valid(value: str) -> bool:
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:-\d{12})?", value))


def run_data_backup(reason: str = "daily") -> dict:
    """Snapshot core data files into runtime/backups/YYYYMMDD/ (keeps 30 days)."""
    with BACKUP_LOCK:
        day = date.today().isoformat()
        backup_id = day
        if reason != "daily" or (_backup_dir() / day / "manifest.json").exists():
            backup_id = datetime.now().strftime("%Y-%m-%d-%H%M%S%f")
        day_dir = _backup_dir() / backup_id
        day_dir.mkdir(parents=True, exist_ok=reason == "daily" and backup_id == day)
        files: dict[str, int] = {}
        for name, src in _backup_sources().items():
            try:
                if src.exists():
                    target_file = day_dir / name
                    if name == "config.json":
                        sanitized = security_vault.strip_secrets_from_config(load_config())
                        atomic_write_json(target_file, sanitized)
                        files[name] = target_file.stat().st_size
                    else:
                        shutil.copy2(src, target_file)
                        files[name] = src.stat().st_size
            except OSError as error:
                log(f"backup: skip {name}: {error}")
        submissions = 0
        snapshot = day_dir / "telegram_submissions.json"
        if snapshot.exists():
            try:
                data = json.loads(snapshot.read_text(encoding="utf-8"))
                submissions = len(data) if isinstance(data, list) else 0
            except (OSError, json.JSONDecodeError):
                pass
        manifest = {
            "id": backup_id,
            "date": day,
            "taken_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "reason": str(reason or "manual")[:20],
            "submissions": submissions,
            "files": files,
        }
        atomic_write_json(day_dir / "manifest.json", manifest)
        _prune_data_backups()
        log(f"backup: {manifest['reason']} -> {day} ({submissions} submissions, {len(files)} files)")
        return manifest


def ensure_daily_backup() -> dict | None:
    """Take today's snapshot if missing. Returns the manifest or None."""
    if (_backup_dir() / date.today().isoformat() / "manifest.json").exists():
        return None
    try:
        return run_data_backup("daily")
    except Exception as error:
        log(f"backup: daily failed: {error}")
        return None


def list_data_backups() -> list[dict]:
    root = _backup_dir()
    backups = []
    if not root.exists():
        return backups
    for child in sorted(root.iterdir(), reverse=True):
        if not child.is_dir() or not backup_id_valid(child.name):
            continue
        try:
            date.fromisoformat(child.name[:10])
        except ValueError:
            continue
        manifest: dict = {}
        try:
            raw = json.loads((child / "manifest.json").read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                manifest = raw
        except (OSError, json.JSONDecodeError):
            pass
        total = sum(p.stat().st_size for p in child.glob("*.json") if p.is_file())
        backups.append({
            "id": child.name,
            "date": child.name[:10],
            "taken_at": manifest.get("taken_at", ""),
            "reason": manifest.get("reason", ""),
            "submissions": manifest.get("submissions", 0),
            "files": manifest.get("files", {}),
            "total_bytes": total,
        })
    return backups


def restore_data_backup(day: str) -> dict:
    """Restore 填写结果 from a daily snapshot. Snapshots current data first."""
    if not backup_id_valid(str(day or "")):
        raise ValueError("备份日期无效")
    snapshot = _backup_dir() / day / "telegram_submissions.json"
    if not snapshot.exists():
        raise ValueError("该日期没有可用备份")
    try:
        records = json.loads(snapshot.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise ValueError("备份文件已损坏，无法恢复")
    if not isinstance(records, list):
        raise ValueError("备份文件已损坏，无法恢复")
    with BACKFILL_LOCK, FORM_LOCK:
        run_data_backup("pre-restore")
        write_submissions(records)
    log(f"backup: restored {len(records)} submissions from {day}")
    return {"restored": len(records), "date": day}


BACKUP_WORKER: threading.Thread | None = None
BACKUP_STOP = threading.Event()
BACKUP_THREAD_LOCK = threading.Lock()


def _backup_worker_loop() -> None:
    log("backup worker started (hourly daily-snapshot check)")
    while not BACKUP_STOP.wait(3600):
        try:
            ensure_daily_backup()
        except Exception as error:
            log(f"backup worker error: {error}")
    log("backup worker stopped")


def start_backup_worker() -> None:
    global BACKUP_WORKER
    with BACKUP_THREAD_LOCK:
        if BACKUP_WORKER and BACKUP_WORKER.is_alive():
            return
        BACKUP_STOP.clear()
        BACKUP_WORKER = threading.Thread(target=_backup_worker_loop, daemon=True)
        BACKUP_WORKER.start()


def backfill_missing_equipes(config: dict | None = None) -> dict:
    """Fill empty submission.equipe from chat_id -> team mapping. Does not overwrite existing values."""
    config = config or load_config()
    if not (config.get("whatsapp_group_teams") or equipe_chat_map(config) or equipe_whatsapp_group_map(config)):
        return {"updated": 0, "total": 0, "unmapped": 0}
    with FORM_LOCK:
        records = load_submissions()
        updated = 0
        unmapped = 0
        for record in records:
            if str(record.get("equipe") or "").strip():
                continue
            chat_id = str(record.get("chat_id") or "").strip()
            equipe = equipe_for_chat_id(config, chat_id, record.get("slot"))
            if equipe:
                record["equipe"] = equipe
                updated += 1
            else:
                unmapped += 1
        if updated:
            write_submissions(records)
            log(f"backfilled equipe on {updated} submissions; unmapped empty={unmapped}")
        return {"updated": updated, "total": len(records), "unmapped": unmapped}


def load_task_runs() -> dict[str, object]:
    with TASK_RUNS_LOCK:
        try:
            data = json.loads(TASK_RUNS_PATH.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("任务进度文件格式错误，请恢复备份")
            return data
        except FileNotFoundError:
            return {}
        except json.JSONDecodeError as error:
            raise ValueError("任务进度文件已损坏，已停止发送以避免重复，请恢复备份") from error


def save_task_runs(updates: dict[str, object]) -> None:
    """Merge only changed task keys while holding the file's shared lock."""
    with TASK_RUNS_LOCK:
        runs = load_task_runs()
        runs.update(updates)
        atomic_write_json(TASK_RUNS_PATH, runs)


def send_admin_alert(
    config: dict, title: str, error: object, key: str, now: datetime | None = None
) -> None:
    chat_id = str(config.get("telegram_alert_chat_id") or "").strip()
    if not chat_id or not config.get("telegram_bot_token"):
        return
    config = config_for_user({**config, "bot_language": config.get("_group_language", bot_language(config))}, {"id": chat_id})
    now = now or datetime.now()
    # 配额限流是全局性的：几十条记录撞的是同一面墙。
    # 冷却提示也只是同一个故障的后续，不应继续刷屏。
    error_text = str(error or "")
    if (
        "HTTP 429" in error_text
        or "RESOURCE_EXHAUSTED" in error_text
        or "配额冷却中" in error_text
    ):
        error = RuntimeError(
            "Google Sheets 读取配额超限（429）——已自动进入冷却窗口，任务会按计划自动重试"
        )
        key = "sheets-quota"
    # 记录 ID 只是上下文，不应成为去重键；否则批量失败会按记录逐条提醒。
    alert_group = key.split(":", 1)[0]
    alert_key = f"alert:{alert_group}"
    include_details = load_terminology()["presentation"]["show_source_details"]
    detail = _redact_secrets(error)[:800] if include_details else bot_text(
        config, "Consultez les journaux de l’application.", "请查看本机日志。")
    reference = key if include_details else alert_group
    with ADMIN_ALERT_LOCK:
        runs = load_task_runs()
        try:
            if now - datetime.strptime(runs.get(alert_key, ""), "%Y-%m-%d %H:%M:%S") < timedelta(hours=1):
                return
        except ValueError:
            pass
        try:
            send_telegram(
                config,
                bot_text(config,
                    f"⚠️ Alerte de service\n\nOpération : {title}\nErreur : {detail}\n"
                    f"Référence : {reference}\n\n{now:%Y-%m-%d %H:%M:%S}",
                    f"⚠️ 任务故障提醒\n\n任务：{title}\n原因：{detail}\n"
                    f"参考：{reference}\n\n{now:%Y-%m-%d %H:%M:%S}"),
                chat_id,
            )
        except Exception as alert_error:
            log(f"admin alert failed: {alert_error}")
            return
        runs[alert_key] = now.strftime("%Y-%m-%d %H:%M:%S")
        save_task_runs({alert_key: runs[alert_key]})


def submission_duplicate_key(record: dict) -> tuple[str, str, str, str, str] | None:
    phone = re.sub(r"\D", "", str(record.get("clean_phone") or record.get("phone") or ""))
    slot = str(record.get("slot") or "").strip()
    seance_match = re.search(r"\d+", str(record.get("seance") or ""))
    day = submission_day(record)
    if not phone or not slot or not seance_match or day is None:
        return None
    return phone, day.isoformat(), slot, str(int(seance_match.group())), str(record.get("chat_id") or "")


def find_duplicate_submission(
    record: dict, records: list[dict] | None = None, exclude_id: str = ""
) -> dict | None:
    key = submission_duplicate_key(record)
    if not key:
        return None
    for existing in reversed(records if records is not None else load_submissions()):
        if str(existing.get("id") or "") == exclude_id or existing.get("backfill_status") == "deleted":
            continue
        existing_key = submission_duplicate_key(existing)
        if existing_key and existing_key[1:] == key[1:] and _phones_match(existing_key[0], key[0]):
            current_books, existing_books = submission_workbooks(record), submission_workbooks(existing)
            if current_books and existing_books and set(current_books).isdisjoint(existing_books):
                continue
            return dict(existing)
    return None


def save_submission(record: dict) -> dict | None:
    with FORM_LOCK:
        records = load_submissions()
        duplicate = find_duplicate_submission(record, records)
        if duplicate:
            return duplicate
        records.append(record)
        write_submissions(records)
    return None


def delete_submission(submission_id: str) -> bool:
    with FORM_LOCK:
        records = load_submissions()
        kept = [record for record in records if record.get("id") != submission_id]
        if len(kept) == len(records):
            return False
        write_submissions(kept)
        return True


def update_submission(submission_id: str, **changes) -> dict | None:
    with FORM_LOCK:
        records = load_submissions()
        record = next((item for item in records if item.get("id") == submission_id), None)
        if not record:
            return None
        if any(
            key in changes and str(changes[key] or "").strip() != str(record.get(key) or "").strip()
            for key in ("attendance", "clean_phone")
        ):
            identity_changed = any(
                key in changes and str(changes[key] or "").strip() != str(record.get(key) or "").strip()
                for key in ("clean_phone", "participant_name")
            )
            previously_transferred = bool(record.get("attendance_transferred") or record.get("attendance_transferred_at"))
            changes.update(
                attendance_transferred=False,
                attendance_transfer_status="stale" if previously_transferred and not identity_changed else "",
                attendance_transfer_error="", attendance_transfer_skipped=False,
                attendance_transfer_skip_reason="", attendance_transfer_abandoned=False,
                attendance_transfer_attempts=0, attendance_transfer_attempted_at="",
            )
        record.update(changes)
        write_submissions(records)
        return dict(record)


def telegram_user_name(user: dict) -> str:
    return " ".join(filter(None, (
        str(user.get("first_name") or "").strip(),
        str(user.get("last_name") or "").strip(),
    ))) or str(user.get("username") or user.get("id") or "Telegram user")


def _submission_owned_by(record: dict | None, chat_id: object, user: dict) -> bool:
    return bool(record and user.get("id") and str(chat_id or "")
                and str(record.get("user_id") or "") == str(user["id"])
                and str(record.get("chat_id") or "") == str(chat_id))


def _send_personal_form_message(
    config: dict, chat_id: str, user: dict, payload: dict, step: str,
    message_id: int | None = None,
) -> None:
    """Bind this keyboard/reply to one user and the current rendered step."""
    key = (str(chat_id), str(user["id"]))
    token = secrets.token_hex(4)
    for row in (payload.get("reply_markup") or {}).get("inline_keyboard") or []:
        for button in row:
            button["callback_data"] += f'|{user["id"]}|{token}'
    with FORM_LOCK:
        state = FORM_STATES.setdefault(key, {"user": user, "chat_title": ""})
        state.update(_step=step, _button_token=token, _message_id=message_id)
    if message_id:
        payload["message_id"] = message_id
    result = telegram_api(config, "editMessageText" if message_id else "sendMessage", payload)
    with FORM_LOCK:
        if FORM_STATES.get(key) is state and state.get("_button_token") == token:
            state["_message_id"] = (result or {}).get("message_id") or message_id
            if config.get("_channel") == "whatsapp":
                state["_wa_message_id"] = str((result or {}).get("whatsapp_message_id") or "")
                state["_wa_buttons"] = [
                    {"text": button["text"], "data": button["callback_data"]}
                    for row in (payload.get("reply_markup") or {}).get("inline_keyboard") or []
                    for button in row
                ]


def _personal_form_callback(config: dict, callback: dict) -> str | None:
    message, user = callback.get("message") or {}, callback.get("from") or {}
    chat_id = str((message.get("chat") or {}).get("id") or "")
    parts = str(callback.get("data") or "").rsplit("|", 2)
    action = parts[0]
    step = (
        "equipe" if action.startswith("form_equipe_") else
        "slot" if action.startswith("form_slot_") else
        "seance" if action.startswith("form_seance_") else
        "wave" if action.startswith("form_wave_") else
        "duplicate" if action.startswith("duplicate_") else
        "more" if action.startswith("more_") else ""
    )
    with FORM_LOCK:
        state = FORM_STATES.get((chat_id, str(user.get("id") or ""))) or {}
        valid = (
            len(parts) == 3 and parts[1] == str(user.get("id") or "")
            and step and state.get("_step") == step
            and parts[2] == state.get("_button_token")
            and bool(message.get("message_id"))
            and message.get("message_id") == state.get("_message_id")
        )
    if not valid:
        telegram_api(config, "answerCallbackQuery", {
            "callback_query_id": callback.get("id"),
            "text": bot_text(config,
                "Ce bouton appartient à une autre personne ou a expiré. Utilisez /start.",
                "此按钮属于其他用户或已失效，请发送 /start 重新开始。"),
        })
        return None
    return action


def _reject_foreign_submission(config: dict, chat_id: str, user: dict) -> None:
    with FORM_LOCK:
        FORM_STATES.pop((str(chat_id), str(user["id"])), None)
    send_form_question(config, chat_id, user, bot_text(config,
        "Ce numéro est déjà enregistré par une autre personne ou dans un autre groupe. "
        "Seul l’auteur peut le modifier ou le renvoyer. Contactez l’administrateur.",
        "此号码已由其他用户或在其他群组登记，只有原提交人能修改或重新提交，请联系管理员。"),
        force_reply=False)


def send_form_question(
    config: dict, chat_id: str, user: dict, question: str, force_reply: bool = True,
    step: str = "form",
) -> None:
    name = html.escape(telegram_user_name(user))
    payload = {
        "chat_id": chat_id,
        "text": f'<a href="tg://user?id={user["id"]}">{name}</a>\n{question}',
        "parse_mode": "HTML",
    }
    if force_reply:
        payload["reply_markup"] = {"force_reply": True, "selective": True}
        _send_personal_form_message(config, chat_id, user, payload, step)
    else:
        telegram_api(config, "sendMessage", payload)


EQUIPE_OPTIONS = ("1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "13h", "18h")


def send_equipe_question(config: dict, chat_id: str, user: dict) -> None:
    """Ask team first, before time / séance / form questions."""
    name = html.escape(telegram_user_name(user))
    profile = load_terminology()
    aliases = profile["group_aliases"]
    options = form_team_options(config, chat_id, user["id"])
    buttons = [
        {"text": aliases[label], "callback_data": f"form_equipe_{label}"}
        for label in options
    ]
    labels = terms_for(config, profile)
    show_options = profile["presentation"]["show_group_labels"]
    whatsapp = config.get("_channel") == "whatsapp"
    question = html.escape(labels["group_question"], quote=False)
    hint = html.escape(labels["group_entry"], quote=False)
    if whatsapp:
        question = f"*{question}*\n{hint}"
        if show_options:
            question += "\n" + " · ".join(html.escape(aliases[label], quote=False) for label in options)
    elif not show_options:
        question += f"\n{hint}"
    payload = {
        "chat_id": chat_id,
        "text": (
            f'<a href="tg://user?id={user["id"]}">{name}</a>\n'
            + question
        ),
        "parse_mode": "HTML",
    }
    if whatsapp or show_options:
        payload["reply_markup"] = {"inline_keyboard": [buttons[index:index + 4] for index in range(0, len(buttons), 4)]}
    _send_personal_form_message(config, chat_id, user, payload, "equipe")


def send_slot_question(
    config: dict, chat_id: str, user: dict, message_id: int | None = None
) -> None:
    name = html.escape(telegram_user_name(user))
    slots = chat_slots(config, chat_id)
    if not slots:
        send_telegram(config, bot_text(config, "Aucun horaire n’est configuré pour ce groupe.", "这个群还没有配置时段。"), chat_id)
        return
    payload = {
        "chat_id": chat_id,
        "text": (
            f'<a href="tg://user?id={user["id"]}">{name}</a>\n'
            + bot_text(config, "Quel créneau souhaitez-vous choisir ?", "你想选择哪个时段？")
        ),
        "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": [[
            {"text": slot, "callback_data": f"form_slot_{slot}"} for slot in slots
        ]]},
    }
    _send_personal_form_message(config, chat_id, user, payload, "slot", message_id)


def send_seance_question(
    config: dict, chat_id: str, user: dict, message_id: int | None = None
) -> None:
    key = (str(chat_id), str(user["id"]))
    with FORM_LOCK:
        state = FORM_STATES.get(key)
        slot = (state or {}).get("slot")
        needs_snapshot = slot and state.get("_source_slot") != slot
    if needs_snapshot:
        workbooks = form_workbooks(config, slot, str(chat_id), state.get("equipe"))
        with FORM_LOCK:
            if FORM_STATES.get(key) is state and state.get("slot") == slot:
                state.update(form_origin_fields(slot, workbooks))
    name = html.escape(telegram_user_name(user))
    buttons = [
        {"text": str(number), "callback_data": f"form_seance_{number}"}
        for number in range(1, 9)
    ]
    labels = terms_for(config)
    question = html.escape(labels["ask_session"], quote=False)
    if config.get("_channel") == "whatsapp":
        question = f"📅 *{question}*\n" + html.escape(labels["session_input_hint"], quote=False)
    payload = {
        "chat_id": chat_id,
        "text": (
            f'<a href="tg://user?id={user["id"]}">{name}</a>\n'
            + question
        ),
        "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": [buttons[:4], buttons[4:]]},
    }
    _send_personal_form_message(config, chat_id, user, payload, "seance", message_id)


def send_wave_date_question(
    config: dict, chat_id: str, user: dict, month: date | None = None,
    message_id: int | None = None,
) -> None:
    today = date.today()
    date_label = html.escape(terms_for(config)["reference_date"], quote=False)
    if config.get("_channel") == "whatsapp":
        send_form_question(config, chat_id, user,
            f"🗓️ *{date_label}*\nRépondez au format *JJ/MM/AAAA*, par exemple *{today:%d/%m/%Y}*.",
            step="wave")
        return
    month = (month or today).replace(day=1)
    previous = (month - timedelta(days=1)).replace(day=1)
    following = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    keyboard = [[
        {"text": label, "callback_data": "form_wave_noop"}
        for label in (("周一", "周二", "周三", "周四", "周五", "周六", "周日")
                      if bot_language(config) == "zh" else ("Lu", "Ma", "Me", "Je", "Ve", "Sa", "Di"))
    ]]
    for week in calendar.monthcalendar(month.year, month.month):
        keyboard.append([
            {
                "text": str(day) if day else "·",
                "callback_data": (
                    f"form_wave_date_{month.year:04d}-{month.month:02d}-{day:02d}"
                    if day and date(month.year, month.month, day) <= today
                    else "form_wave_noop"
                ),
            }
            for day in week
        ])
    navigation = [{
        "text": bot_text(config, "‹ Mois précédent", '‹ 上个月'),
        "callback_data": f"form_wave_month_{previous:%Y-%m}",
    }]
    if following <= today.replace(day=1):
        navigation.append({
            "text": bot_text(config, "Mois suivant ›", '下个月 ›'),
            "callback_data": f"form_wave_month_{following:%Y-%m}",
        })
    keyboard.append(navigation)
    name = html.escape(telegram_user_name(user))
    payload = {
        "chat_id": chat_id,
        "text": (
            f'<a href="tg://user?id={user["id"]}">{name}</a>\n'
            + bot_text(config, f"{date_label} — sélectionnez une date.\n",
                       f"请选择{date_label}。\n")
            + f"<b>{month:%m/%Y}</b>"
        ),
        "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": keyboard},
    }
    _send_personal_form_message(config, chat_id, user, payload, "wave", message_id)


def clear_inline_buttons(config: dict, chat_id: str, message_id: int | None) -> None:
    if not message_id:
        return
    try:
        telegram_api(config, "editMessageReplyMarkup", {
            "chat_id": chat_id,
            "message_id": message_id,
            "reply_markup": {"inline_keyboard": []},
        })
    except Exception as error:
        log(f"Telegram button cleanup failed: {str(error)[:200]}")


def parse_form_response(text: str, config: dict | None = None) -> dict[str, str] | None:
    labels = terms_for(config)
    name_label = re.escape(labels["name_label"])
    phone_label = re.escape(labels["phone_label"])
    fields = (
        ("participant_name", re.compile(
            rf"^(?:{name_label}|Nom de la personne|参与者姓名|姓名|名字)"
            r"(?=\s|[:：-]|$)\s*[:：-]?\s*(.*)$", re.I)),
        ("phone", re.compile(
            rf"^(?:{phone_label}|(?:son\s+)?num[ée]ro|电话号码|手机号码|手机号|电话|号码)"
            r"(?=\s|[:：-]|$|\d)\s*[:：-]?\s*(.*)$", re.I)),
    )
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if len(lines) == 1:
        parts = [part.strip() for part in re.split(r"[|｜;；]", lines[0]) if part.strip()]
        if len(parts) == 2:
            lines = parts
    answers, plain, pending = {}, [], None
    for line in lines:
        legacy = re.match(r"^(nom\s+de\s+[^\s:：-]+|[\u3400-\u9fff]{2})(?=\s|[:：-]|$)\s*[:：-]?\s*(.*)$", line, re.I)
        if legacy and label_fingerprint(" ".join(legacy[1].split())) in {"1415e796a9aef0cc", "0286dd3786fea6bb"}:
            line = f"{labels['name_label']}: {legacy[2]}"
        matched = False
        for field, pattern in fields:
            match = pattern.match(line)
            if match:
                value = (match.group(1) or "").strip()
                pending = field if not value else None
                if value:
                    answers[field] = value
                matched = True
                break
        if matched:
            continue
        if pending:
            answers[pending], pending = line, None
        else:
            plain.append(line)
    for field, _pattern in fields:
        if field not in answers and plain:
            answers[field] = plain.pop(0)
    return {field: answers[field][:300] for field, _pattern in fields} if all(field in answers for field, _pattern in fields) else None


def send_more_question(
    config: dict, chat_id: str, user: dict, backfilled: bool,
    link_item: dict | None = None, notice: str = "", *, slot: str | None = None,
    workbooks: list[str] | None = None, equipe: str | None = None, followup_id: str | None = None,
    invitation_date: str = "",
) -> None:
    with FORM_LOCK:
        state = FORM_STATES.setdefault((str(chat_id), str(user["id"])), {"user": user, "chat_title": ""})
        state["_more"] = {"backfilled": backfilled, "link_item": link_item, "notice": notice, "slot": slot,
                          "workbooks": workbooks, "equipe": equipe, "followup_id": followup_id,
                          "invitation_date": invitation_date}
        if followup_id:
            state["_followup_id"] = followup_id
    name = html.escape(telegram_user_name(user))
    labels = terms_for(config)
    backfill_message = html.escape(labels["sheet_saved" if backfilled else "sheet_failed"], quote=False)
    links = []
    if link_item:
        heading = labels["confirmation_links"].replace("{number}", str(link_item.get("seance") or ""))
        heading = heading.replace("{slot}", str(link_item.get("slot") or ""))
        links = [html.escape(line, quote=False) for line in (heading, *activity_link_lines(link_item, labels, config))]
    _send_personal_form_message(config, chat_id, user, {
        "chat_id": chat_id,
        "text": f'<a href="tg://user?id={user["id"]}">{name}</a>\n'
                + html.escape(labels["form_saved"], quote=False) + "\n"
                + backfill_message
                + (f"\n{notice}" if notice else "")
                + (f"\n\n{chr(10).join(links)}" if links else "")
                + ("\n\n" if config.get("_channel") == "whatsapp" else "\n")
                + html.escape(labels["ask_another"], quote=False),
        "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": [[
            {"text": labels["choice_yes"], "callback_data": "more_yes"},
            {"text": labels["choice_no"], "callback_data": "more_no"},
        ]]},
    }, "more")


def submission_followup(record: dict, link_item: dict | None) -> dict:
    workbook = (link_item or {}).get("workbook")
    sources = record.get("source_workbook_ids")
    return {"slot": record.get("slot"), "equipe": record.get("equipe"), "followup_id": record.get("followup_id"),
            "workbooks": sources or ([workbook] if workbook else submission_workbooks(record)),
            "invitation_date": record.get("invitation_date") or ""}


def submission_workbooks(record: dict) -> list[str]:
    workbook = record.get("target_spreadsheet_id") or record.get("source_workbook_id")
    return [workbook] if workbook else (record.get("source_workbook_ids") or [])


def send_duplicate_question(
    config: dict, chat_id: str, user: dict, record: dict
) -> None:
    if not _submission_owned_by(record, chat_id, user):
        _reject_foreign_submission(config, chat_id, user)
        return
    name = html.escape(telegram_user_name(user))
    participant = html.escape(str(record.get("participant_name") or ""))
    phone = html.escape(str(record.get("phone") or ""))
    _send_personal_form_message(config, chat_id, user, {
        "chat_id": chat_id,
        "text": (
            f'<a href="tg://user?id={user["id"]}">{name}</a>\n' + bot_text(config,
            f"Ce numéro est déjà enregistré pour {participant} ({phone}).\n"
            "Voulez-vous le soumettre à nouveau ou modifier l'enregistrement existant ?",
            f"此号码已登记：{participant}（{phone}）。\n你想重新提交，还是修改已有记录？")
        ),
        "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": [[
            {"text": bot_text(config, "Soumettre à nouveau", '重新提交'), "callback_data": "duplicate_repeat"},
            {"text": bot_text(config, "Modifier", '修改'), "callback_data": "duplicate_edit"},
        ]]},
    }, "duplicate")


def call_link_count(config: dict | None) -> int:
    count = (config or {}).get("call_link_count")
    return count if type(count) is int and count > 0 else DEFAULT_CALL_LINK_COUNT


def seance_call_links(links: list[str], limit: int = DEFAULT_CALL_LINK_COUNT) -> list[tuple[int, str]]:
    valid = dict.fromkeys(
        str(link).strip() for link in links
        if re.fullmatch(r"https://call\.whatsapp\.com/[^\s<>\"']+", str(link).strip(), flags=re.I)
    )
    return list(enumerate(list(valid)[:limit], 1))


def activity_link_lines(item: dict, labels: dict[str, str], config: dict | None = None) -> list[str]:
    calls = seance_call_links(item.get("links") or [], call_link_count(config))
    return [
        *(f"{labels['group_link']} : {link}" for link in item.get("marker_links") or []),
        *(f"{labels['call_link']} {index} : {link}" for index, link in calls),
    ]


def published_sheet_suffix(item: dict, config: dict | None, profile: dict) -> str:
    options = profile["presentation"]
    group = group_label(item.get("equipe"), config, profile) if options["show_group_labels"] else ""
    source = str(item.get("marker") or "").strip() if options["show_source_details"] else ""
    return "".join(f" ｜ {value}" for value in (group, source) if value)


def parse_seance_link_request(text: str) -> int | None:
    """Detect séance link requests in French, English keywords or Chinese.

    Returns the séance number (1-8), 1 when no number is given, or None
    when the message is not a link request.
    """
    lowered = str(text or "").lower()
    if "链接" in lowered:
        chinese = re.search(r"第?\s*(\d+|[一二三四五六七八])\s*[场次课]|场次\s*(\d+|[一二三四五六七八])", lowered)
        if chinese:
            number = chinese.group(1) or chinese.group(2)
            number = int(number) if number.isdigit() else "一二三四五六七八".index(number) + 1
            return number if 1 <= number <= 8 else None
    if "lien" not in lowered and "link" not in lowered:
        return None
    if "seance" not in lowered and "séance" not in lowered:
        return None
    match = re.search(r"s[eé]ance\s*(\d{1,2})", lowered)
    if not match:
        match = re.search(r"(\d{1,2})\s*(?:e|è|eme|ème)?\s*s[eé]ance", lowered)
    if not match:
        return 1
    number = int(match.group(1))
    return number if 1 <= number <= 8 else None


def answer_seance_link(config: dict, chat_id: str, user: dict, seance_n: int) -> bool:
    """Reply with the séance N call links from a fresh sheet scan (no AI).

    Returns True when handled (including the 'not found yet' reply).
    """
    allowed = set(chat_slots(config, str(chat_id)))
    if not allowed:
        return False
    with FORM_LOCK:
        state = dict(FORM_STATES.get((chat_id, str(user["id"]))) or {})
    previous = state.get("_more") or {}
    team = str(state.get("equipe") or previous.get("equipe") or "") if (
        state.get("slot") or previous.get("slot")) == "21h30" else ""
    split_teams = split_delivery_teams(config, "21h30", chat_id) if "21h30" in allowed else []
    needs_team = bool(split_teams and team not in split_teams)
    if needs_team:
        allowed.remove("21h30")
    invitation_date = state.get("invitation_date") or previous.get("invitation_date")
    pinned_day = date.fromisoformat(invitation_date) if invitation_date and "21h30" in allowed else None
    target = ((pinned_day or date.today()) - timedelta(days=seance_n - 1)).isoformat()
    try:
        lookup_date = date.fromisoformat(target)
        if pinned_day or (split_teams and team in split_teams):
            pinned = state.get("source_workbook_ids") or previous.get("workbooks") or []
            if not pinned and state.get("source_workbook_id"):
                pinned = [state["source_workbook_id"]]
            fresh = scan_sheet(config, {"21h30"}, lookup_date, chat_id=chat_id, source_workbooks=pinned, equipe=team)
        else:
            configured = {slot for slot in allowed if slot_sheet_urls(config, slot, chat_id=chat_id)}
            fresh = scan_sheet(config, configured, lookup_date, chat_id=chat_id) if configured else []
    except Exception as error:
        log(f"seance link scan failed: {error}")
        send_telegram(
            config,
            bot_text(config, "Je n’ai pas pu vérifier les liens actuels du tableau. Réessaie un peu plus tard 🙂", '暂时无法读取表格中的最新链接，请稍后重试 🙂'),
            chat_id,
        )
        return True
    matches = [item for item in fresh if item.get("_date") == target and item.get("slot") in allowed]
    if sum(item["slot"] == "21h30" for item in matches) > 1:
        send_telegram(config, bot_text(config,
            "La même date figure dans plusieurs tableaux de 21h30. Vérifiez les tableaux.",
            "21h30 的同一日期出现在多张表里，请核对分表。"), chat_id)
        return True
    label = seance_label(seance_n, config)
    short_date = target[5:].replace("-", "/")
    if not matches:
        if needs_team:
            send_telegram(config, bot_text(config,
                "Pour 21h30, utilisez le message de votre groupe ou son vote.",
                "21h30 请使用自己分组对应的消息或投票。"), chat_id)
            return True
        send_telegram(
            config,
            bot_text(config,
                f"Je n'ai pas encore le lien de la {label} ({short_date}) 🙂\n"
                "Le tableau n'est peut-être pas à jour, réessaie un peu plus tard !",
                f"还没有找到{label}（{short_date}）的链接 🙂\n表格可能尚未更新，请稍后重试。"),
            chat_id,
        )
        return True
    lines = []
    profile = load_terminology()
    labels = terms_for(config, profile)
    for item in sorted(matches, key=lambda x: (str(x.get("slot") or ""), str(x.get("equipe") or ""))):
        header = f"{label} ({short_date})"
        slot = str(item.get("slot") or "").strip()
        if slot:
            header += f" ｜ {slot}"
        lines.append(header + published_sheet_suffix(item, config, profile))
        lines.extend(activity_link_lines(item, labels, config))
        lines.append("")
    send_telegram(config, "\n".join(lines).strip(), chat_id)
    log(f"seance link answered: seance={seance_n} items={len(matches)} chat={chat_id}")
    return True


def form_team_options(config: dict, chat_id: str, user_id: object) -> list[str] | tuple[str, ...]:
    with FORM_LOCK:
        slot = (FORM_STATES.get((chat_id, str(user_id))) or {}).get("slot")
    if slot == "21h30" or chat_slots(config, chat_id) == ["21h30"]:
        return teams_for_chat(config, chat_id) or EQUIPE_OPTIONS
    if slot in SHARED_SHEET_SLOTS:
        return EQUIPE_OPTIONS[:10]
    return EQUIPE_OPTIONS


def register_telegram_commands(config: dict) -> None:
    participant = terms_for(config)["participant"]
    commands = [
        {"command": "start", "description": bot_text(config, "Démarrer le formulaire", "开始填写")},
        {"command": "ajouter", "description": bot_text(config, f"Ajouter une {participant}", f"添加{participant}")},
        {"command": "language", "description": bot_text(config, "Choisir la langue", "选择个人语言")},
        {"command": "name", "description": bot_text(config, "Nom de saisie (utilisateurs chinois)", "设置我的填表姓名")},
        {"command": "chatid", "description": bot_text(config, "Afficher l’identifiant de ce chat", "查看当前会话的 Chat ID")},
    ]
    telegram_api(config, "setMyCommands", {"commands": commands})
    telegram_api(config, "setMyCommands", {
        "commands": commands,
        "scope": {"type": "all_group_chats"},
    })


def submission_link_item(config: dict, record: dict) -> dict | None:
    target = target_date_for_submission(record).isoformat()
    slot = str(record.get("slot") or "")
    if not slot:
        return None
    try:
        scan_config = config if isinstance(config, dict) and config.get("slots") else load_config()
        chat_id = str(record.get("chat_id") or "")
        if chat_id and slot not in chat_slots(scan_config, chat_id):
            return None
        workbook = str(record.get("target_spreadsheet_id") or record.get("source_workbook_id") or "")
        if not workbook and record.get("source_workbook_ids"):
            sheet = find_backfill_sheet(scan_config, slot, date.fromisoformat(target),
                                        source_workbooks=record["source_workbook_ids"])
            workbook = sheet["spreadsheet_id"]
        matches = [
            item for item in scan_sheet(
                scan_config, {slot}, target_date=date.fromisoformat(target), chat_id=chat_id,
                workbook=workbook, equipe=str(record.get("equipe") or ""),
            )
            if item.get("slot") == slot and item.get("_date") == target
        ]
        match = matches[0] if len(matches) == 1 else None
    except Exception as error:
        log(f"submission link scan failed slot={slot}: {error}")
        match = None
    return dict(match, seance=str(record.get("seance") or ""), slot=slot) if match else None


def finish_submission(
    config: dict, record: dict, user: dict | None = None
) -> tuple[bool, dict | None]:
    """Backfill one local record and return its status plus meeting links."""
    try:
        record.update(run_submission_backfill(record["id"], wait_for_lock=True))
        backfilled = bool(record.get("backfilled"))
    except Exception as error:
        update_submission(
            record["id"], backfilled=False, backfill_status="error",
            backfill_error=_friendly_sheet_error(error),
        )
        log(f"automatic backfill failed id={record['id']}: {error}")
        send_admin_alert(config, "自动回填失败", error, f"backfill:{record['id']}")
        if _is_sheet_locked(error):
            try:
                send_sheet_locked_notice(
                    config, str(record.get("chat_id") or ""),
                    user or {"id": record.get("user_id"), "username": record.get("name")},
                    record,
                )
            except Exception as notice_error:
                log(f"sheet-locked notice failed id={record['id']}: {notice_error}")
        backfilled = False
    try:
        link_item = submission_link_item(config, record)
    except Exception as error:
        log(f"submission links unavailable id={record['id']}: {error}")
        link_item = None
    return backfilled, link_item


def _whatsapp_user_numeric_id(sender_jid: str) -> int:
    local = str(sender_jid or "").split("@", 1)[0].split(":", 1)[0]
    if local.isdigit():
        return int(local)
    digest = hashlib.sha256(str(sender_jid).encode("utf-8")).hexdigest()[:15]
    return int(digest, 16)


def _whatsapp_button_action(chat_id: str, user_id: int, text: str) -> str | None:
    with FORM_LOCK:
        state = FORM_STATES.get((chat_id, str(user_id))) or {}
        message_id = state.get("_message_id")
        restored_buttons = state.get("_wa_buttons") or []
    if not message_id:
        return None
    with WHATSAPP_BUTTONS_LOCK:
        buttons = list(WHATSAPP_BUTTONS.get((chat_id, int(message_id))) or restored_buttons)
    if not buttons:
        return None
    normalized = re.sub(r"[^\w\u3400-\u9fff]+", "", str(text or "").casefold())
    for button in buttons:
        label = re.sub(r"[^\w\u3400-\u9fff]+", "", str(button.get("text") or "").casefold())
        if normalized and normalized == label:
            return str(button.get("data") or "")
    legacy_slot = str(text or "").strip().lower()
    if legacy_slot in {"13h", "18h"}:
        for button in buttons:
            data = str(button.get("data") or "")
            if data.split("|", 1)[0] == f"form_equipe_{legacy_slot}":
                return data
    number = re.fullmatch(r"\s*(\d{1,2})\s*[.)、]?(?:\s.*)?", str(text or ""))
    if number:
        index = int(number.group(1)) - 1
        if 0 <= index < len(buttons):
            return str(buttons[index].get("data") or "")
    return None


def answer_whatsapp_followup(config: dict, chat: dict, user: dict, event: dict, text: str,
                             sender_ids: set[str]) -> bool:
    poll_id = str(event.get("poll_id") or "")
    choice = str(event.get("poll_choice") or "") if poll_id else ""
    if not poll_id:
        normalized = text.casefold().strip(" !！?？。.")
        labels = terms_for({"bot_language": "fr"})
        if (normalized in {"是", "yes", "oui", "开始", "有", labels["choice_yes"].casefold(), labels["poll_yes"].casefold()}
                or label_fingerprint(normalized) == "60fa2974f934e2a8"):
            choice = "yes"
        elif normalized in {"否", "no", "non", "没有", "不用", "无", labels["choice_no"].casefold(), labels["poll_no"].casefold()}:
            choice = "no"
    if choice not in {"yes", "no"}:
        return bool(poll_id)

    chat_id = str(chat["id"])
    with TASK_RUNS_LOCK:
        entries = load_whatsapp_followups()
        groups = {
            key: entry for key, entry in entries.items()
            if entry["chat_id"] == chat_id and entry["account"] == config["_whatsapp_account"]
        }
        quoted = str(event.get("reply_to_message_id") or "")
        if not poll_id and not quoted:
            published = {key: entry for key, entry in groups.items() if entry["published"]}
            if len({(entry["slot"], entry.get("equipe")) for entry in published.values()}) != 1:
                return False
            poll_id = max(published, key=lambda key: published[key]["created"])
        target = poll_id or quoted
        entry = groups.get(target)
        if not entry:
            return bool(poll_id)
        slot = entry["slot"]
        if slot not in chat_slots(config, chat_id):
            return True
        if slot == "21h30" and entry.get("equipe") and entry["equipe"] not in teams_for_chat(config, chat_id):
            return True
        reservations = {(target, voter) for voter in sender_ids}
        if choice == "no" or reservations & WHATSAPP_POLL_INFLIGHT:
            return True
        already_started = bool(sender_ids.intersection(entry["started"]))
        with FORM_LOCK:
            active = FORM_STATES.get((chat_id, str(user["id"]))) or {}
        if already_started:
            if not active.get("_restored") or active.get("_followup_id") != target:
                return True
        WHATSAPP_POLL_INFLIGHT.update(reservations)
    try:
        if (active.get("_progress_owner") == form_progress_owner(config)
                and time.time() - active.get("_progress_at", 0) < FORM_PROGRESS_TTL
                and active.get("_step") != "more" and active.get("_followup_id") != target):
            whatsapp_send_text(chat_id, "Terminez le formulaire en cours ou envoyez /annuler avant de changer d’invitation.")
            return True
        if already_started:
            handle_telegram_update(config, {"message": {"chat": chat, "from": user, "text": "/start"}})
            return True
        handle_telegram_update(config, {"callback_query": {
            "id": f"wa-{event.get('message_id') or secrets.token_hex(4)}",
            "from": user,
            "data": "follow_yes",
            "_followup_scope": {**entry, "followup_id": target,
                                "workbooks": entry.get("workbooks") or workbook_ids(entry.get("sheets", []))},
            "message": {"chat": chat, "text": whatsapp_followup_prompt(slot, entry.get("equipe") or "")},
        }})
        with TASK_RUNS_LOCK:
            entries = load_whatsapp_followups()
            if target in entries:
                entries[target]["started"].extend(sorted(sender_ids))
                save_task_runs({WHATSAPP_POLLS_KEY: entries})
        return True
    finally:
        with TASK_RUNS_LOCK:
            WHATSAPP_POLL_INFLIGHT.difference_update(reservations)


def handle_whatsapp_event(event: dict) -> None:
    chat_id = str(event.get("chat_id") or "").strip()
    sender_jid = str(event.get("sender_jid") or "").strip()
    text = str(event.get("text") or "").strip()
    if not chat_id.endswith("@g.us") or not sender_jid or not (text or event.get("poll_id")):
        return
    user_id = _whatsapp_user_numeric_id(sender_jid)
    sender_ids = {str(user_id)}
    for alias in event.get("sender_aliases") or []:
        if isinstance(alias, str) and re.fullmatch(r"\d+(?::\d+)?@(?:s\.whatsapp\.net|lid)", alias):
            sender_ids.add(str(_whatsapp_user_numeric_id(alias)))
    with FORM_LOCK:
        if (chat_id, str(user_id)) not in FORM_STATES:
            active = [identity for identity in sender_ids if (chat_id, identity) in FORM_STATES]
            if len(active) == 1:
                user_id = int(active[0])
    user = {
        "id": user_id,
        "username": sender_jid.split("@", 1)[0],
        "first_name": str(event.get("sender_name") or sender_jid.split("@", 1)[0]),
        "language_code": "",
    }
    chat = {"id": chat_id, "type": "supergroup", "title": str(event.get("chat_title") or chat_id)}
    status = whatsapp_bridge_status()
    config = {
        **load_config(),
        "_channel": "whatsapp",
        "_whatsapp_account": str(status.get("account_jid") or ""),
        "bot_language": "fr",
    }
    key = (chat_id, str(user_id))
    with FORM_EVENT_LOCKS[hash(key) % len(FORM_EVENT_LOCKS)]:
        old_active = getattr(WHATSAPP_CHANNEL, "active", False)
        old_chat_id = getattr(WHATSAPP_CHANNEL, "chat_id", "")
        WHATSAPP_CHANNEL.active = True
        WHATSAPP_CHANNEL.chat_id = chat_id
        try:
            _handle_whatsapp_form_event(config, chat, user, event, text, sender_ids)
        finally:
            WHATSAPP_CHANNEL.active = old_active
            WHATSAPP_CHANNEL.chat_id = old_chat_id


def _handle_whatsapp_form_event(config: dict, chat: dict, user: dict, event: dict, text: str,
                                sender_ids: set[str]) -> None:
    chat_id, user_id = chat["id"], user["id"]
    key = (chat_id, str(user_id))
    quoted = str(event.get("reply_to_message_id") or "")
    explicit_followup = bool(event.get("poll_id") or quoted)
    with FORM_LOCK:
        state = FORM_STATES.get(key) or {}
    if not event.get("poll_id") and text.casefold() in {"/annuler", "/cancel"}:
        with FORM_LOCK:
            FORM_STATES.pop(key, None)
            save_form_progress()
        with TASK_RUNS_LOCK:
            polls = load_whatsapp_followups()
            entry = polls.get(state.get("_followup_id"))
            if entry and entry["account"] == config["_whatsapp_account"]:
                entry["started"] = [voter for voter in entry["started"] if voter not in sender_ids]
                save_task_runs({WHATSAPP_POLLS_KEY: polls})
        whatsapp_send_text(chat_id, "Formulaire annulé. Votez ou répondez Oui à l’invitation souhaitée.")
        return
    with FORM_LOCK:
        current_prompt = state.get("_wa_message_id")
    if explicit_followup and (event.get("poll_id") or quoted != current_prompt):
        if answer_whatsapp_followup(config, chat, user, event, text, sender_ids):
            return
        if state and quoted and not text.startswith("/"):
            whatsapp_send_text(chat_id, "Cette réponse ne correspond pas au formulaire en cours. Envoyez /start pour le retrouver.")
            return
    action = _whatsapp_button_action(chat_id, user_id, text)
    if action:
        handle_telegram_update(config, {"callback_query": {
            "id": f"wa-{event.get('message_id') or secrets.token_hex(4)}",
            "from": user,
            "data": action,
            "message": {"chat": chat, "message_id": int(state.get("_message_id") or 0), "text": ""},
        }})
        return
    if not explicit_followup and answer_whatsapp_followup(config, chat, user, event, text, sender_ids):
        return
    message_id = int(hashlib.sha256(str(event.get("message_id") or secrets.token_hex(8)).encode()).hexdigest()[:8], 16)
    handle_telegram_update(config, {"message": {
        "message_id": message_id,
        "date": int(event.get("timestamp") or time.time()),
        "chat": chat,
        "from": user,
        "text": text,
    }})


def form_progress_owner(config: dict) -> str:
    if config.get("_channel") == "whatsapp":
        account = str(config.get("_whatsapp_account") or "").split("@", 1)[0].split(":", 1)[0]
        return f"whatsapp:{account}" if account else ""
    account = str(config.get("telegram_bot_token") or "").partition(":")[0]
    return f"telegram:{account}" if account else ""


def save_form_progress() -> None:
    cutoff = time.time() - FORM_PROGRESS_TTL
    entries = [
        {"chat_id": chat, "user_id": user, "state": {key: value for key, value in state.items() if key != "_restored"}}
        for (chat, user), state in FORM_STATES.items()
        if state.get("_progress_owner") and state.get("_progress_at", 0) > cutoff
    ]
    atomic_write_json(FORM_PROGRESS_PATH, entries)


def restore_form_progress() -> None:
    try:
        entries = json.loads(FORM_PROGRESS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, ValueError) as error:
        log(f"form progress unavailable: {error}")
        return
    if not isinstance(entries, list):
        return
    cutoff = time.time() - FORM_PROGRESS_TTL
    with FORM_LOCK:
        for entry in entries:
            state = entry.get("state") if isinstance(entry, dict) else None
            if (isinstance(state, dict) and state.get("_progress_owner")
                    and isinstance(state.get("_progress_at"), (int, float)) and state["_progress_at"] > cutoff):
                FORM_STATES[(str(entry.get("chat_id") or ""), str(entry.get("user_id") or ""))] = {**state, "_restored": True}


def handle_telegram_update(config: dict, update: dict) -> None:
    callback = update.get("callback_query") or {}
    message = (callback.get("message") if callback else update.get("message")) or {}
    user = (callback or message).get("from") or {}
    chat_id = str((message.get("chat") or {}).get("id") or "")
    user_id = str(user.get("id") or "")
    if not chat_id or not user_id:
        return
    key = (chat_id, user_id)
    owner = form_progress_owner(config)
    with FORM_EVENT_LOCKS[hash(key) % len(FORM_EVENT_LOCKS)]:
        with FORM_LOCK:
            state = FORM_STATES.get(key) or {}
            if (state.get("_progress_owner") and (state["_progress_owner"] != owner
                    or time.time() - state.get("_progress_at", 0) >= FORM_PROGRESS_TTL)):
                FORM_STATES.pop(key, None)
            had_progress = bool(state.get("_progress_owner"))
        try:
            _handle_telegram_update(config, update)
        finally:
            with FORM_LOCK:
                state = FORM_STATES.get(key)
                if owner and state:
                    state.update(_progress_owner=owner, _progress_at=time.time())
                    state.pop("_restored", None)
                if had_progress or (owner and state):
                    save_form_progress()


def _handle_telegram_update(config: dict, update: dict) -> None:
    callback = update.get("callback_query") or {}
    source_message = (callback.get("message") if callback else update.get("message")) or {}
    source_chat = source_message.get("chat") or {}
    source_chat_id = str(source_chat.get("id") or "")
    source_user = (callback.get("from") if callback else source_message.get("from")) or {}
    if not source_chat_id or not source_user.get("id"):
        return
    source_text = str(source_message.get("text") or "").strip()
    source_command = source_text.split(maxsplit=1)[0].split("@", 1)[0].lower() if source_text else ""
    if not callback and source_command == "/chatid" and not getattr(WHATSAPP_CHANNEL, "active", False):
        send_telegram(config, f"Chat ID: {source_chat_id}", source_chat_id)
        return
    with FORM_LOCK:
        source_state = FORM_STATES.get((source_chat_id, str(source_user["id"]))) or {}
        pending_name = source_state.get("_step") == "filler_name"
    private_profile_setting = str(source_chat.get("type") or "") == "private" and (
        str(callback.get("data") or "").startswith("user_lang_")
        or (not callback and source_command in {"/language", "/lang", "/name"})
        or (not callback and pending_name and not source_text.startswith("/"))
    )
    if source_chat_id not in telegram_allowed_chat_ids(config) and not private_profile_setting:
        # Reject unconfigured groups and direct messages so external chats cannot invoke Gemini quota.
        return
    config = config_for_user(config, source_user)
    if callback:
        data = str(callback.get("data") or "").rsplit("|", 2)[0]
        message, user = callback.get("message") or {}, callback.get("from") or {}
        chat = message.get("chat") or {}
        chat_id = str(chat.get("id") or "")
        scope = callback.get("_followup_scope") if config.get("_channel") == "whatsapp" else None
        if match := re.fullmatch(r"(follow_yes|follow_no):([\w-]{16})", data):
            scope = load_followups(TELEGRAM_FOLLOWUPS_KEY).get(match[2]) or {}
            account = str(config.get("telegram_bot_token") or "").partition(":")[0]
            if (scope.get("chat_id") != chat_id or scope.get("account") != account
                    or scope.get("slot") not in chat_slots(config, chat_id)
                    or (scope.get("slot") == "21h30" and scope.get("equipe")
                        and scope["equipe"] not in teams_for_chat(config, chat_id))):
                telegram_api(config, "answerCallbackQuery", {
                    "callback_query_id": callback.get("id"),
                    "text": bot_text(config, "Cette invitation n’est plus disponible.", "这条邀请已失效。"),
                })
                return
            scope = {**scope, "followup_id": match[2]}
            data = match[1]
        choices = {
            "follow_yes", "follow_no", "more_yes", "more_no",
            "duplicate_repeat", "duplicate_edit",
        }
        if (
            data not in choices
            and not str(data or "").startswith("form_equipe_")
            and not str(data or "").startswith("form_slot_")
            and not str(data or "").startswith("form_seance_")
            and not str(data or "").startswith("form_wave_")
            and not str(data or "").startswith("user_lang_")
            and not str(data or "").startswith("lead_team_")
            and not str(data or "").startswith("lead_kind_")
            and not str(data or "").startswith("lead_slot_")
        ):
            return
        if not chat.get("id") or not user.get("id"):
            return
        key = (str(chat["id"]), str(user["id"]))
        if str(data).startswith("user_lang_"):
            if config.get("_channel") == "whatsapp":
                return
            choice = re.fullmatch(r"user_lang_(zh|fr)_(\d+)", str(data))
            if not choice:
                return
            language, owner_id = choice.groups()
            if owner_id != str(user["id"]):
                telegram_api(config, "answerCallbackQuery", {
                    "callback_query_id": callback.get("id"),
                    "text": bot_text(config, "Ce choix appartient à une autre personne. Utilisez /language.",
                                     "这是其他用户的语言选择，请发送 /language 设置自己的语言。"),
                })
                return
            save_user_language(config, user["id"], language)
            config = config_for_user(config, user)
            telegram_api(config, "answerCallbackQuery", {
                "callback_query_id": callback.get("id"),
                "text": bot_text(config, "Langue enregistrée : français.", "已保存你的语言：中文。"),
            })
            clear_inline_buttons(config, str(chat["id"]), message.get("message_id"))
            with FORM_LOCK:
                state = dict(FORM_STATES.get(key) or {})
            if state:
                continue_form(config, str(chat["id"]), user, state)
            elif bot_language(config) == "zh" and not saved_filler_name(config, user["id"]):
                send_filler_name_question(config, str(chat["id"]), user, name_only=True)
            else:
                send_form_question(config, str(chat["id"]), user,
                    bot_text(config, "Votre langue est le français. Utilisez /start dans votre groupe pour remplir le formulaire, ou /language pour changer la langue.",
                             "你的语言已设为中文。在群组发送 /start 开始填写，发送 /language 可以再次切换。"),
                    force_reply=False)
            return
        if data not in {"follow_yes", "follow_no"}:
            data = _personal_form_callback(config, callback)
            if data is None:
                return
        if str(data).startswith("form_equipe_"):
            equipe = str(data).removeprefix("form_equipe_")
            if equipe not in form_team_options(config, chat_id, user["id"]):
                return
            telegram_api(config, "answerCallbackQuery", {
                "callback_query_id": callback.get("id"),
                "text": group_label(equipe, config, load_terminology()),
            })
            with FORM_LOCK:
                state = FORM_STATES[key]
                state["equipe"] = equipe
                pinned_slot = state.get("_followup_slot")
                if not pinned_slot:
                    state.pop("slot", None)
                state.pop("seance", None)
                state.pop("wave_date", None)
            if pinned_slot:
                send_seance_question(config, str(chat["id"]), user, message.get("message_id"))
            else:
                send_slot_question(config, str(chat["id"]), user, message.get("message_id"))
            return
        if str(data).startswith("form_slot_"):
            slot = str(data).removeprefix("form_slot_")
            if slot not in chat_slots(config, str(chat["id"])):
                return
            telegram_api(config, "answerCallbackQuery", {
                "callback_query_id": callback.get("id"),
                "text": bot_text(config, f"{slot} sélectionné.", f'{slot} 已选择。'),
            })
            with FORM_LOCK:
                state = FORM_STATES[key]
                state["slot"] = slot
                if slot == "21h30":
                    valid_teams = teams_for_chat(config, chat_id)
                    if valid_teams and state.get("equipe") not in valid_teams:
                        state["equipe"] = valid_teams[0] if len(valid_teams) == 1 else ""
                if str(chat["id"]).endswith("@g.us") and slot in SHARED_SHEET_SLOTS:
                    assigned = equipe_for_chat_id(config, chat["id"], slot)
                    if assigned:
                        state["equipe"] = assigned
                if slot in SHARED_SHEET_SLOTS and state.get("equipe") not in EQUIPE_OPTIONS[:10]:
                    state["equipe"] = ""
                state.pop("seance", None)
                state.pop("wave_date", None)
            if not state.get("equipe"):
                send_equipe_question(config, chat_id, user)
            else:
                send_seance_question(config, str(chat["id"]), user, message.get("message_id"))
            return
        if str(data).startswith("form_seance_"):
            seance = str(data).removeprefix("form_seance_")
            if seance not in {str(number) for number in range(1, 9)}:
                return
            telegram_api(config, "answerCallbackQuery", {
                "callback_query_id": callback.get("id"),
                "text": bot_text(config, f"Séance {seance} sélectionnée.", f'场次 {seance} 已选择。'),
            })
            with FORM_LOCK:
                state = FORM_STATES[key]
                state["seance"] = seance
                state.pop("wave_date", None)
            send_wave_date_question(
                config, str(chat["id"]), user, message_id=message.get("message_id")
            )
            return
        if data == "form_wave_noop":
            telegram_api(config, "answerCallbackQuery", {
                "callback_query_id": callback.get("id"),
            })
            return
        if str(data).startswith("form_wave_month_"):
            value = str(data).removeprefix("form_wave_month_")
            if not re.fullmatch(r"\d{4}-\d{2}", value):
                return
            try:
                month = datetime.strptime(value, "%Y-%m").date()
            except ValueError:
                return
            telegram_api(config, "answerCallbackQuery", {
                "callback_query_id": callback.get("id"),
            })
            send_wave_date_question(
                config, str(chat["id"]), user, month, message.get("message_id")
            )
            return
        if str(data).startswith("form_wave_date_"):
            value = str(data).removeprefix("form_wave_date_")
            try:
                selected_date = date.fromisoformat(value)
            except ValueError:
                return
            if selected_date > date.today():
                return
            telegram_api(config, "answerCallbackQuery", {
                "callback_query_id": callback.get("id"),
                "text": f"{terms_for(config)['reference_date']} · {selected_date:%d/%m/%Y}",
            })
            clear_inline_buttons(config, str(chat["id"]), message.get("message_id"))
            with FORM_LOCK:
                state = FORM_STATES[key]
                state["wave_date"] = selected_date.isoformat()
            send_form_question(config, str(chat["id"]), user, form_template(config))
            return
        if data in {"duplicate_repeat", "duplicate_edit"}:
            with FORM_LOCK:
                state = FORM_STATES.get(key)
                duplicate_id = str((state or {}).get("duplicate_of") or "")
            if not duplicate_id:
                return
            record = next(
                (item for item in load_submissions() if str(item.get("id")) == duplicate_id), None,
            )
            if not _submission_owned_by(record, chat["id"], user):
                telegram_api(config, "answerCallbackQuery", {
                    "callback_query_id": callback.get("id"),
                    "text": bot_text(config, "Vous ne pouvez pas modifier cet enregistrement.",
                                     "你没有权限修改这条记录。"),
                })
                _reject_foreign_submission(config, str(chat["id"]), user)
                return
            telegram_api(config, "answerCallbackQuery", {
                "callback_query_id": callback.get("id"),
                "text": bot_text(config, "Renvoyez les informations à modifier.", '请重新发送要修改的信息。') if data == "duplicate_edit" else bot_text(config, "Confirmé.", '已确认。'),
            })
            clear_inline_buttons(config, str(chat["id"]), message.get("message_id"))
            if data == "duplicate_edit":
                with FORM_LOCK:
                    state["editing_submission_id"] = duplicate_id
                send_form_question(
                    config, str(chat["id"]), user,
                    bot_text(config, "Renvoyez les informations à modifier (deux lignes : nom et numéro) :\n\n", '请重新发送要修改的信息（两行：姓名、电话号码）：\n\n') + form_template(config),
                )
                return
            with FORM_LOCK:
                FORM_STATES.pop(key, None)
            backfilled, link_item = finish_submission(config, record, user)
            send_more_question(
                config, str(chat["id"]), user, backfilled, link_item,
                bot_text(config, "Cet enregistrement existe déjà ; aucune nouvelle donnée en double n’a été ajoutée.", '这条记录已经存在，没有重复添加。'),
                **submission_followup(record, link_item),
            )
            return
        if data == "follow_no":
            telegram_api(config, "answerCallbackQuery", {
                "callback_query_id": callback.get("id"),
                "text": bot_text(config, "Terminé.", "已完成。"),
            })
            return
        yes = data in {"follow_yes", "more_yes"}
        if data == "follow_yes" and (scope or {}).get("followup_id"):
            with FORM_LOCK:
                active = dict(FORM_STATES.get(key) or {})
            if active.get("_followup_id") == scope["followup_id"]:
                telegram_api(config, "answerCallbackQuery", {"callback_query_id": callback.get("id")})
                continue_form(config, chat_id, user, active)
                return
        if data == "more_yes":
            with FORM_LOCK:
                scope = dict((FORM_STATES.get(key) or {}).get("_more") or {})
        pinned_slot = (scope or {}).get("slot")
        if pinned_slot and pinned_slot not in chat_slots(config, chat_id):
            telegram_api(config, "answerCallbackQuery", {
                "callback_query_id": callback.get("id"),
                "text": bot_text(config, "Le créneau d’origine n’est plus disponible.", "原时段已停用。"),
            })
            return
        default_equipe = (scope or {}).get("equipe") or equipe_for_chat_id(config, chat.get("id"), pinned_slot)
        profile = load_terminology()
        telegram_api(config, "answerCallbackQuery", {
            "callback_query_id": callback.get("id"),
            "text": (
                (group_label(default_equipe, config, profile) if profile["presentation"]["show_group_labels"] else
                 bot_text(config, "Inscription ouverte.", "开始登记。")) if yes and default_equipe
                else (terms_for(config, profile)["group_question"] if yes else bot_text(config, "Terminé.", "已完成。"))
            ),
        })
        if data.startswith("more_"):
            clear_inline_buttons(config, str(chat["id"]), message.get("message_id"))
        with FORM_LOCK:
            FORM_STATES.pop(key, None)
            if yes:
                FORM_STATES[key] = {
                    "user": user,
                    "chat_title": chat.get("title") or chat.get("username") or "",
                    **({"equipe": default_equipe} if default_equipe else {}),
                    **({"slot": pinned_slot, "_followup_slot": pinned_slot} if pinned_slot else {}),
                }
                if pinned_slot and (scope or {}).get("workbooks"):
                    FORM_STATES[key].update(form_origin_fields(pinned_slot, scope["workbooks"]))
                if (scope or {}).get("followup_id"):
                    FORM_STATES[key]["_followup_id"] = scope["followup_id"]
                invitation_date = original_invitation_date(scope or {})
                if invitation_date:
                    FORM_STATES[key]["invitation_date"] = invitation_date
        if yes:
            if not saved_user_language(config, user["id"]):
                send_language_question(config, str(chat["id"]), user)
            else:
                with FORM_LOCK:
                    state = dict(FORM_STATES[key])
                continue_form(config, str(chat["id"]), user, state)
        return

    message = update.get("message") or {}
    user, chat = message.get("from") or {}, message.get("chat") or {}
    if not user.get("id") or not chat.get("id"):
        return
    key = (str(chat["id"]), str(user["id"]))
    value = str(message.get("text") or (message.get("contact") or {}).get("phone_number") or "").strip()
    if not value:
        return
    command = value.split(maxsplit=1)[0].split("@", 1)[0].lower()
    if command in {"/language", "/lang"}:
        if config.get("_channel") == "whatsapp":
            send_form_question(config, str(chat["id"]), user,
                "Le formulaire est en français. Envoyez /start pour commencer.", force_reply=False)
        else:
            send_language_question(config, str(chat["id"]), user)
        return
    if command == "/name":
        if bot_language(config) != "zh":
            send_form_question(config, str(chat["id"]), user,
                "En français, votre nom Telegram est utilisé automatiquement.", force_reply=False)
            return
        with FORM_LOCK:
            state = dict(FORM_STATES.get(key) or {})
        send_filler_name_question(config, str(chat["id"]), user,
                                  name_only=not state or bool(state.get("_name_only")))
        return
    if command in {"/start", "/ajouter", "/add"}:
        if command == "/start":
            with FORM_LOCK:
                active = dict(FORM_STATES.get(key) or {})
            if active:
                continue_form(config, key[0], user, active)
                return
        slots = chat_slots(config, key[0])
        sole_slot = slots[0] if len(slots) == 1 else None
        default_equipe = equipe_for_chat_id(config, key[0], sole_slot)
        with FORM_LOCK:
            FORM_STATES[key] = {
                "user": user,
                "chat_title": chat.get("title") or chat.get("username") or "",
                **({"equipe": default_equipe} if default_equipe else {}),
                **({"slot": sole_slot, "_followup_slot": sole_slot} if sole_slot else {}),
            }
        if not saved_user_language(config, user["id"]):
            send_language_question(config, str(chat["id"]), user)
        else:
            with FORM_LOCK:
                state = dict(FORM_STATES[key])
            continue_form(config, str(chat["id"]), user, state)
        return
    with FORM_LOCK:
        state = FORM_STATES.get(key)
    if state and state.get("_step") == "filler_name":
        if bot_language(config) != "zh":
            finish_filler_name_setting(config, str(chat["id"]), user)
            return
        reply_id = (message.get("reply_to_message") or {}).get("message_id")
        if reply_id and reply_id != state.get("_message_id"):
            send_filler_name_question(config, str(chat["id"]), user)
            return
        try:
            save_filler_name(config, user["id"], value)
        except ValueError as error:
            send_form_question(config, str(chat["id"]), user, html.escape(str(error)),
                               step="filler_name")
            return
        finish_filler_name_setting(config, str(chat["id"]), user)
        return
    if state and state.get("_step") == "more":
        state = None
    if not state:
        if robot_is_inaccurate(value):
            send_telegram(config, robot_accuracy_reply(value, config), str(chat["id"]))
            return
        # 固定意图直答：要 séance 链接就不绕 AI，避免 AI 挂了只会说"稍后再试"。
        seance_n = parse_seance_link_request(value)
        if seance_n is not None:
            try:
                if answer_seance_link(config, str(chat["id"]), user, seance_n):
                    return
            except Exception as error:
                log(f"seance link answer failed chat={chat['id']}: {error}")
        if is_bot_welcome(value) and wants_ai_reply(config, message, value):
            send_telegram(
                config,
                bot_text(config, "Bonjour 👋 Merci de m’avoir ajouté au groupe ! Je suis prêt à aider. "
                "Mentionnez-moi pour me parler.", '大家好 👋 谢谢把我加入群组！需要帮助时，请提及我。'),
                str(chat["id"]),
            )
            return
        if wants_ai_reply(config, message, value):
            try:
                send_ai_chat_reply(config, str(chat["id"]), user, value)
            except Exception as error:
                log(f"Gemini chat failed chat={chat['id']}: {error}")
                try:
                    send_telegram(
                        config,
                        bot_text(config, "Désolé, mon cerveau fait une petite sieste 😴 Réessaie dans un instant !\n"
                        "En attendant, tu peux me demander « lien séance 3 » 🙂", '抱歉，AI 回复暂时不可用，请稍后重试 😴\n你也可以直接问我“第三场链接” 🙂'),
                        str(chat["id"]),
                    )
                except Exception as send_error:
                    log(f"Gemini fallback reply failed chat={chat['id']}: {send_error}")
        return
    filler_name = saved_filler_name(config, user["id"]) if bot_language(config) == "zh" else telegram_user_name(user)
    if not filler_name:
        send_filler_name_question(config, str(chat["id"]), user)
        return
    if not state.get("equipe"):
        default_equipe = equipe_for_chat_id(config, chat.get("id"), state.get("slot"))
        if not default_equipe and state.get("_step") == "equipe":
            default_equipe = parse_group_code(value)
            if default_equipe not in form_team_options(config, key[0], user["id"]):
                default_equipe = None
        if default_equipe:
            with FORM_LOCK:
                state["equipe"] = default_equipe
        else:
            send_equipe_question(config, str(chat["id"]), user)
            return
    if not state.get("slot"):
        send_slot_question(config, str(chat["id"]), user)
        return
    if state["slot"] not in chat_slots(config, str(chat["id"])):
        if state.get("_followup_slot"):
            continue_form(config, str(chat["id"]), user, state)
        else:
            send_slot_question(config, str(chat["id"]), user)
        return
    if not state.get("seance"):
        send_seance_question(config, str(chat["id"]), user)
        return
    if not state.get("wave_date"):
        if config.get("_channel") == "whatsapp" and state.get("_step") == "wave":
            try:
                selected = datetime.strptime(value, "%d/%m/%Y").date()
            except ValueError:
                selected = None
            if selected and selected <= date.today():
                with FORM_LOCK:
                    state["wave_date"] = selected.isoformat()
                send_form_question(config, str(chat["id"]), user, form_template(config))
                return
        send_wave_date_question(config, str(chat["id"]), user)
        return
    if state.get("_step") == "duplicate":
        continue_form(config, str(chat["id"]), user, state)
        return
    reply_id = (message.get("reply_to_message") or {}).get("message_id")
    if reply_id and reply_id != state.get("_message_id"):
        send_form_question(config, str(chat["id"]), user, bot_text(config,
            "Cette réponse concerne un ancien formulaire. Répondez au formulaire actuel :\n\n",
            "你回复的是旧表单，请填写当前表单：\n\n") + form_template(config))
        return
    answers = parse_form_response(value, config)
    if not answers:
        send_form_question(config, str(chat["id"]), user, bot_text(config, "Format incomplet.\n\n", '填写内容不完整。\n\n') + form_template(config))
        return
    equipe = str(state.get("equipe") or "").strip()
    if not equipe:
        equipe = equipe_for_chat_id(config, chat.get("id"), state.get("slot")) or ""
    record = {
        "id": secrets.token_hex(8),
        "submitted_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "chat_id": str(chat["id"]),
        "chat_title": state["chat_title"],
        "channel": "whatsapp" if getattr(WHATSAPP_CHANNEL, "active", False) else "telegram",
        "channel_account": str(config.get("_whatsapp_account") or "") if getattr(WHATSAPP_CHANNEL, "active", False) else "",
        "user_id": str(user["id"]),
        "username": str(user.get("username") or ""),
        "name": filler_name,
        "telegram_name": telegram_user_name(user),
        "inviter_column": "I",
        "equipe": equipe,
        "slot": state["slot"],
        "seance": state["seance"],
        "wave_date": state["wave_date"],
        "participant_name": answers["participant_name"],
        "phone": answers["phone"],
        "language": bot_language(config),
        "backfilled": False,
    }
    if state.get("_followup_id"):
        record["followup_id"] = state["_followup_id"]
    if record["slot"] == "21h30" and state.get("invitation_date"):
        record["invitation_date"] = state["invitation_date"]
    workbooks = (state.get("source_workbook_ids") or []) if state.get("_source_slot") == record["slot"] else []
    workbooks = workbooks or form_workbooks(config, record["slot"], record["chat_id"], equipe)
    if len(workbooks) == 1:
        record["source_workbook_id"] = workbooks[0]
    elif workbooks:
        record["source_workbook_ids"] = workbooks
    editing_id = str(state.get("editing_submission_id") or "")
    if editing_id:
        owned_record = next((item for item in load_submissions() if str(item.get("id")) == editing_id), None)
        if not _submission_owned_by(owned_record, chat["id"], user):
            _reject_foreign_submission(config, str(chat["id"]), user)
            return
        try:
            existing = edit_submission(editing_id, answers["participant_name"], answers["phone"])
            backfilled, link_item = finish_submission(config, existing, user)
        except Exception as error:
            log(f"telegram duplicate edit failed id={editing_id}: {error}")
            send_telegram(
                config,
                bot_text(config, "La modification a échoué. Veuillez réessayer ou contacter l’administrateur.", '修改失败，请重试或联系管理员。'),
                str(chat["id"]),
            )
            return
        with FORM_LOCK:
            FORM_STATES.pop(key, None)
        send_more_question(
            config, str(chat["id"]), user, backfilled, link_item,
            bot_text(config, "L’enregistrement d’origine a été modifié et renvoyé.", '已修改并重新提交原记录。'),
            **submission_followup(existing, link_item),
        )
        return
    duplicate = save_submission(record)
    if duplicate:
        if not _submission_owned_by(duplicate, chat["id"], user):
            _reject_foreign_submission(config, str(chat["id"]), user)
            return
        with FORM_LOCK:
            state["duplicate_of"] = str(duplicate.get("id") or "")
        send_duplicate_question(config, str(chat["id"]), user, duplicate)
        return
    with FORM_LOCK:
        FORM_STATES.pop(key, None)
    backfilled, link_item = finish_submission(config, record, user)
    send_more_question(config, str(chat["id"]), user, backfilled, link_item, **submission_followup(record, link_item))


def send_sheet_locked_notice(config: dict, chat_id: str, user: dict, record: dict) -> None:
    """Rassure the submitter when the sheet is locked and schedules a retry."""
    config = config_for_user(config, user, record.get("language"))
    name = html.escape(telegram_user_name(user))
    participant = str(record.get("participant_name") or "").strip()
    slot = str(record.get("slot") or "").strip()
    text = (
        f'<a href="tg://user?id={user.get("id")}">{name}</a> ' + bot_text(config,
        f"C’est noté{(' pour ' + html.escape(participant)) if participant else ''} ✅\n"
        f"Le tableau de {slot} est temporairement verrouillé. Je garde la demande et je réessaierai chaque heure.\n"
        "Vous n’avez pas besoin de remplir à nouveau le formulaire. Envoyez-le plus tôt la prochaine fois 😊",
        f"已记下{html.escape(participant)}的信息 ✅\n{slot} 的表格暂时被锁定，申请已保存，我会每小时重试。\n"
        "不用重复填写，下次可以提前提交 😊")
    )
    telegram_api(config, "sendMessage", {
        "chat_id": chat_id, "text": text, "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    })


def _notify_backfill_recovered(config: dict, record: dict) -> None:
    """Tell the submitter that a locked-sheet retry succeeded."""
    chat_id = str(record.get("chat_id") or "").strip()
    user_id = str(record.get("user_id") or "").strip()
    if not chat_id or not user_id:
        return
    channel = str(record.get("channel") or "telegram")
    if channel == "whatsapp":
        config = {**config, "_channel": "whatsapp", "_whatsapp_account": str(record.get("channel_account") or "")}
    config = config_for_user(config, {"id": user_id}, record.get("language"))
    name = html.escape(str(record.get("name") or ""))
    participant = str(record.get("participant_name") or "").strip()
    links = submission_link_item(config, record)
    text = (
        f'<a href="tg://user?id={user_id}">{name}</a> ' + bot_text(config,
        "Le tableau est déverrouillé : "
        f"{html.escape(participant) if participant else 'l’enregistrement'} a été ajouté automatiquement ✅ Vous n’avez rien à faire.",
        f"表格已解锁，已自动添加{html.escape(participant) if participant else '记录'} ✅ 无需再次操作。")
        + (f"\n\n{preview_text([links], config=config)}" if links else "")
    )
    old_active = getattr(WHATSAPP_CHANNEL, "active", False)
    old_chat_id = getattr(WHATSAPP_CHANNEL, "chat_id", "")
    WHATSAPP_CHANNEL.active = channel == "whatsapp"
    WHATSAPP_CHANNEL.chat_id = chat_id
    try:
        telegram_api(config, "sendMessage", {
            "chat_id": chat_id, "text": text, "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        })
    finally:
        WHATSAPP_CHANNEL.active = old_active
        WHATSAPP_CHANNEL.chat_id = old_chat_id


# 瞬时失败/锁表重试最多持续 7 天（每小时一次），之后停手等手动处理。
BACKFILL_RETRY_MAX = 168


def retry_locked_backfills(config: dict | None = None) -> dict:
    """Retry backfills parked by a protected sheet or transient Google error."""
    config = config or load_config()
    result = {"retried": 0, "done": 0, "failed": 0}
    for record in load_submissions():
        retryable_error = _backfill_retryable(record.get("backfill_error"))
        if record.get("backfilled") or not (
            record.get("backfill_retry_locked") or retryable_error
        ):
            continue
        count = int(record.get("backfill_retry_count") or 0)
        if count >= BACKFILL_RETRY_MAX:
            update_submission(
                record["id"], backfill_retry_locked=False,
                backfill_error="回填连续失败超过 7 天，已停止自动重试，请手动回填",
            )
            log(f"backfill retry expired id={record['id']}")
            continue
        try:
            updated = run_submission_backfill(str(record["id"]))
            result["retried"] += 1
            if updated.get("backfilled"):
                result["done"] += 1
                try:
                    _notify_backfill_recovered(config, updated)
                except Exception as notice_error:
                    log(f"backfill recovered notice failed id={record['id']}: {notice_error}")
        except Exception as error:
            result["failed"] += 1
            if _backfill_retryable(error):
                update_submission(
                    record["id"], backfill_retry_count=count + 1,
                )
            else:
                update_submission(record["id"], backfill_retry_locked=False)
    if result["retried"]:
        log(f"backfill retry: {result['done']} done / {result['failed']} failed")
    return result


BACKFILL_RETRY_WORKER: threading.Thread | None = None
BACKFILL_RETRY_STOP = threading.Event()
BACKFILL_RETRY_THREAD_LOCK = threading.Lock()


def _backfill_retry_loop() -> None:
    log("backfill retry worker started (hourly transient-error retry)")
    while not BACKFILL_RETRY_STOP.is_set():
        try:
            retry_locked_backfills()
        except Exception as error:
            log(f"backfill retry worker error: {error}")
        if BACKFILL_RETRY_STOP.wait(3600):
            break
    log("backfill retry worker stopped")


def start_backfill_retry_worker() -> None:
    global BACKFILL_RETRY_WORKER
    with BACKFILL_RETRY_THREAD_LOCK:
        if BACKFILL_RETRY_WORKER and BACKFILL_RETRY_WORKER.is_alive():
            return
        BACKFILL_RETRY_STOP.clear()
        BACKFILL_RETRY_WORKER = threading.Thread(target=_backfill_retry_loop, daemon=True)
        BACKFILL_RETRY_WORKER.start()


def load_telegram_offset(token: str) -> int | None:
    try:
        data = json.loads(TELEGRAM_OFFSET_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("bot_id") == token.partition(":")[0]:
            return int(data["offset"])
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        pass
    return None


def save_telegram_offset(token: str, offset: int) -> None:
    atomic_write_json(TELEGRAM_OFFSET_PATH, {
        "bot_id": token.partition(":")[0], "offset": offset,
    })


def telegram_poll_loop() -> None:
    active_bot, offset, last_error = "", None, None
    active_language = ""
    log("Telegram response listener started")
    while not TELEGRAM_STOP_EVENT.is_set():
        try:
            config = load_config()
            token = config["telegram_bot_token"]
            if not token:
                TELEGRAM_STOP_EVENT.wait(5)
                continue
            bot_id = token.partition(":")[0]
            if bot_id != active_bot:
                offset = load_telegram_offset(token)
                if offset is None:
                    updates = telegram_api(config, "getUpdates", {
                        "offset": -1, "timeout": 0,
                        "allowed_updates": ["callback_query", "message"],
                    }, timeout=10) or []
                    offset = int(updates[-1]["update_id"]) + 1 if updates else 0
                    save_telegram_offset(token, offset)
                active_bot = bot_id
                active_language = ""
            if bot_language(config) != active_language:
                register_telegram_commands(config)
                active_language = bot_language(config)
                with AI_CHAT_LOCK:
                    AI_CHAT_HISTORY.clear()
            maybe_send_morning_greetings(config)
            updates = telegram_api(config, "getUpdates", {
                "offset": offset, "timeout": 25,
                "allowed_updates": ["callback_query", "message"],
            }, timeout=35) or []
            for update in updates:
                try:
                    message_config = load_config()
                    if message_config["telegram_bot_token"] != token:
                        break
                    handle_telegram_update(message_config, update)
                except Exception as error:
                    # One stale callback/query must not block newer button clicks
                    # and messages waiting behind it in the update queue.
                    log(
                        f"Telegram update skipped id={update.get('update_id')}: "
                        f"{str(error)[:300]}"
                    )
            if updates:
                offset = max(int(update["update_id"]) for update in updates) + 1
                save_telegram_offset(token, offset)
            last_error = None
        except Exception as error:
            message = str(error)[:300]
            if message != last_error:
                log(f"Telegram listener error: {message}")
                last_error = message
            TELEGRAM_STOP_EVENT.wait(5)


def start_telegram_listener() -> None:
    global TELEGRAM_LISTENER
    if TELEGRAM_LISTENER and TELEGRAM_LISTENER.is_alive():
        return
    TELEGRAM_LISTENER = threading.Thread(target=telegram_poll_loop, daemon=True)
    TELEGRAM_LISTENER.start()


def spreadsheet_id(value: str) -> str:
    match = re.search(r"/spreadsheets/d/([a-zA-Z0-9_-]+)", value)
    if match:
        return match.group(1)
    if re.fullmatch(r"[a-zA-Z0-9_-]{20,}", value):
        return value
    raise ValueError("请粘贴有效的 Google Sheet 链接")


def split_tab_title(title: str) -> tuple[str, str | None]:
    """Extract the single date in a tab title and return its preceding label."""
    text = str(title or "").strip()
    matches = list(re.finditer(
        r"(?<![\d/])(?<!\d-)(?:[0-9]{4}[/-])?[0-9]{1,2}[/-][0-9]{1,2}(?![\d/]|-\d)",
        text,
    ))
    if len(matches) != 1:
        return text, None
    match = matches[0]
    return text[:match.start()].strip(), match.group(0)


NEW_TABLE_START_DATE = date(2026, 8, 11)


def date_uses_new_columns(value: date | str) -> bool:
    if isinstance(value, str):
        value = datetime.strptime(value, "%Y-%m-%d").date()
    return value >= NEW_TABLE_START_DATE


def tab_uses_new_columns(title: str) -> bool:
    """New-format tabs start with an emoji/label before the date (e.g. 🌳8/11)."""
    prefix, date_text = split_tab_title(title)
    return bool(date_text) and bool(prefix)


def _tab_is_new(title: str, force_new: bool | None = None) -> bool:
    """All configured sheets use the current layout."""
    return True


def _backfill_layout(new_format: bool, record: dict | None = None) -> dict:
    """New rows use I; previously backfilled rows retain their saved column."""
    inviter_column = str(record.get("inviter_column") or "H") if record and record.get("backfilled") else "I"
    if inviter_column not in {"H", "I"}:
        raise ValueError("填写人列位置无效，已停止表格操作")
    return {
        "name": 14, "phones": (13, 15), "inviter": column_index(inviter_column) - 1,
        "min_columns": 16, "range_end": "P", "label": "N/P",
        "lookup_end": "P",
    }


def _row_has_phone(values: list, layout: dict, phone: str) -> bool:
    padded = values + [""] * (layout["phones"][1] + 1)
    return any(
        _phones_match(padded[index], phone)
        for index in layout["phones"]
    )


def _phones_match(left: object, right: object) -> bool:
    """Match full numbers, including standard French national/international forms."""
    a = re.sub(r"\D", "", str(left or ""))
    b = re.sub(r"\D", "", str(right or ""))
    if not a or not b:
        return False
    if a == b:
        return True
    french_a = re.fullmatch(r"(?:0|33|0033)([1-9]\d{8})", a)
    french_b = re.fullmatch(r"(?:0|33|0033)([1-9]\d{8})", b)
    return bool(french_a and french_b and french_a.group(1) == french_b.group(1))


def _row_matches_phone(values: list, layout: dict, phone: str) -> bool:
    padded = values + [""] * (layout["phones"][1] + 1)
    return any(
        _phones_match(padded[index], phone)
        for index in layout["phones"]
    )


def _is_sheet_locked(error: object) -> bool:
    """True when Google refused the write because the tab/range is protected."""
    text = str(error or "")
    return "受保护" in text or "被保护" in text or "protected" in text.lower()


def _backfill_retryable(error: object) -> bool:
    """True for backfill failures that may succeed on a later attempt."""
    return (
        _is_sheet_locked(error) or _google_transient(error)
        or "正在回填" in str(error) or "正在执行其他表格操作" in str(error)
    )


def _display_backfill_error(value: object) -> str:
    """接口层翻译：已存的旧报错原文也显示成人话，未知长文本保持原样。"""
    text = str(value or "")
    if not text:
        return ""
    friendly = _friendly_sheet_error(text)
    if friendly == text[:200] and len(text) > len(friendly):
        return text
    return friendly


def _friendly_sheet_error(error: object) -> str:
    """One-line human-readable error for the 填写结果 table detail line."""
    text = str(error or "")
    if _is_sheet_locked(error):
        return "表格被锁上了（受保护），每小时会自动重试，不用重新填写"
    if "HTTP 429" in text or "RESOURCE_EXHAUSTED" in text or "配额冷却中" in text:
        return "配额限流，稍后自动重试，不用重新填写"
    if "找不到日期分表" in text:
        return "表格里还没有当天分表，请联系管理员加表"
    if "找到多个" in text and "日期分表" in text:
        return "多张分表匹配同一天，已暂停回填，请联系管理员核对"
    return text[:200]


def parse_tab_date(title: str, today: date | None = None) -> date | None:
    today = today or date.today()
    _prefix, date_text = split_tab_title(title)
    if date_text is None:
        return None
    text = date_text
    for pattern in ("%Y/%m/%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            pass
    match = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})", text)
    if not match:
        return None
    month, day = map(int, match.groups())
    try:
        result = date(today.year, month, day)
        if result > today.replace(day=today.day) and (result - today).days > 180:
            result = date(today.year - 1, month, day)
        return result
    except ValueError:
        return None


def scan_date_tabs(titles: list[str], count: int, target: date | None = None) -> list[tuple[date, str]]:
    today = target or date.today()
    by_date: dict[date, list[str]] = {}
    for title in titles:
        parsed = parse_tab_date(title, today)
        if parsed and 0 <= (today - parsed).days < (1 if target else 8):
            by_date.setdefault(parsed, []).append(title)
    selected = []
    for day in sorted(by_date, reverse=True)[:count]:
        matches = by_date[day]
        if len(matches) > 1:
            raise ValueError(f"找到多个 {day.month}/{day.day} 日期分表，请核对：{'、'.join(matches)}")
        selected.append((day, matches[0]))
    return selected


def extract_links(note: str) -> list[str]:
    links = re.findall(
        r"https://(?:call|chat)\.whatsapp\.com/[^\s<>\"']+",
        note or "",
        flags=re.I,
    )
    return [link.rstrip(".,;，。；)") for link in links]


def cell_links(cell: dict) -> list[str]:
    links = [str(cell.get("hyperlink") or "").strip()]
    for run in cell.get("textFormatRuns") or []:
        links.append(str((((run.get("format") or {}).get("link") or {}).get("uri")) or "").strip())
    return list(dict.fromkeys(link for link in links if link))


def _group_links(cell: dict) -> list[str]:
    """Return the first WhatsApp group link from the selected L-column cell."""
    links = cell_links(cell)
    links.extend(extract_links(str(cell.get("formattedValue") or "")))
    links.extend(extract_links(str(cell.get("note") or "")))
    return [link for link in dict.fromkeys(links)
            if re.fullmatch(r"https://chat\.whatsapp\.com/[^\s<>\"']+", link, flags=re.I)][:1]


def next_daily_timestamp(value: str, now: datetime | None = None) -> float:
    now = now or datetime.now()
    hour, minute = map(int, value.split(":"))
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target.timestamp()


def _validated_google_oauth_uri(value: object, default_uri: str, allowed_hosts: frozenset[str]) -> str:
    uri = str(value or "").strip() or default_uri
    parsed = urllib.parse.urlsplit(uri)
    hostname = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or hostname not in allowed_hosts or parsed.username or parsed.password:
        raise RuntimeError("credentials.json 包含不受信任的 OAuth 地址")
    return uri


def _parse_google_oauth_client(raw_payload: object) -> dict:
    """Validate a Google OAuth desktop/web client JSON payload and its endpoints."""
    if not isinstance(raw_payload, dict):
        raise ValueError("credentials.json 不是有效的 Google OAuth 客户端文件")
    installed_block = raw_payload.get("installed")
    web_block = raw_payload.get("web")
    client_block = installed_block if isinstance(installed_block, dict) else (web_block if isinstance(web_block, dict) else None)
    if not isinstance(client_block, dict):
        raise ValueError("credentials.json 不是有效的 Google OAuth 客户端文件")
    client_id = str(client_block.get("client_id") or "").strip()
    client_secret = str(client_block.get("client_secret") or "").strip()
    if not client_id or not client_secret:
        raise ValueError("credentials.json 不是有效的 Google OAuth 客户端文件")
    validated_auth_uri = _validated_google_oauth_uri(
        client_block.get("auth_uri"), "https://accounts.google.com/o/oauth2/auth", _GOOGLE_AUTH_HOSTS
    )
    validated_token_uri = _validated_google_oauth_uri(
        client_block.get("token_uri"), "https://oauth2.googleapis.com/token", _GOOGLE_TOKEN_HOSTS
    )
    normalized_client = dict(client_block)
    normalized_client["client_id"] = client_id
    normalized_client["client_secret"] = client_secret
    normalized_client["auth_uri"] = validated_auth_uri
    normalized_client["token_uri"] = validated_token_uri
    return normalized_client


def _google_credentials_source() -> str:
    """Return 'user', 'bundled', or 'none' indicating which Google OAuth client source is active."""
    if CREDENTIALS_PATH.exists():
        return "user"
    if BUNDLED_CREDENTIALS_PATH.exists():
        return "bundled"
    return "none"


def _credentials() -> dict:
    for candidate_path in (CREDENTIALS_PATH, BUNDLED_CREDENTIALS_PATH):
        if not candidate_path.exists():
            continue
        raw_text = candidate_path.read_text(encoding="utf-8")
        return _parse_google_oauth_client(json.loads(raw_text))
    raise RuntimeError(f"尚未配置 Google 登录凭据，请点击「连接 Google」导入 credentials.json（或放到：{DATA_DIR}）")


def _save_google_credentials(raw_payload: object) -> dict:
    """Validate and atomically store a user-imported Google OAuth JSON client."""
    normalized_client = _parse_google_oauth_client(raw_payload)
    wrapper_key = "web" if isinstance(raw_payload, dict) and isinstance(raw_payload.get("web"), dict) and not isinstance(raw_payload.get("installed"), dict) else "installed"
    atomic_write_json(CREDENTIALS_PATH, {wrapper_key: normalized_client})
    return normalized_client


def _post_form(url: str, fields: dict) -> dict:
    request = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(fields).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Google 授权失败：{detail[:300]}") from error


def _save_google_token(token: dict) -> None:
    atomic_write_json(TOKEN_PATH, security_vault.protect_token_payload(token))
    try:
        os.chmod(TOKEN_PATH, 0o600)
    except OSError:
        pass


def _load_google_token() -> dict:
    raw = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
    plain = security_vault.unprotect_token_payload(raw)
    if security_vault.has_unprotected_token_secrets(raw):
        try:
            _save_google_token(plain)
        except OSError as error:
            log(f"token DPAPI migration skipped: {error}")
    return plain


def access_token() -> str:
    with TOKEN_LOCK:
        return _access_token_locked()


def _access_token_locked() -> str:
    if not TOKEN_PATH.exists():
        raise RuntimeError("Google 尚未连接，请先点击“连接 Google”")
    token = _load_google_token()
    if token.get("access_token") and float(token.get("expires_at") or 0) > time.time() + 60:
        return token["access_token"]
    if not token.get("refresh_token"):
        raise RuntimeError("Google 登录已过期，请重新连接")
    client = _credentials()
    fresh = _post_form(_validated_google_oauth_uri(client.get("token_uri"), "https://oauth2.googleapis.com/token", _GOOGLE_TOKEN_HOSTS), {
        "client_id": client["client_id"],
        "client_secret": client["client_secret"],
        "refresh_token": token["refresh_token"],
        "grant_type": "refresh_token",
    })
    token.update(fresh)
    token["expires_at"] = time.time() + int(fresh.get("expires_in") or 3600)
    _save_google_token(token)
    return token["access_token"]


# Retryable statuses: rate limit (429) plus transient backend failures. Google's
# Sheets API returns HTTP 500 "Internal error encountered." for short bursts; a
# few quick retries clear almost all of them without any data change.
_GOOGLE_TRANSIENT = {408, 429, 500, 502, 503, 504}

# 全局熔断：任何一次 429 都让全部 Sheets 流量进入冷却窗口。
# 配额是“每分钟每用户”共享的——一条记录撞墙，其余请求也必然撞墙，
# 与其让几十条记录排队各自失败，不如整体暂停等配额窗口翻页。
_SHEETS_PAUSE_UNTIL = 0.0
_SHEETS_PAUSE_LOCK = threading.Lock()
_SHEETS_REQUEST_LOCK = threading.Lock()
_SHEETS_NEXT_REQUEST_AT = 0.0
ADMIN_ALERT_LOCK = threading.Lock()


def _pause_sheets(seconds: float) -> None:
    global _SHEETS_PAUSE_UNTIL
    with _SHEETS_PAUSE_LOCK:
        until = time.monotonic() + max(float(seconds), 60.0)
        if until > _SHEETS_PAUSE_UNTIL:
            _SHEETS_PAUSE_UNTIL = until


def _sheets_cooldown_remaining() -> float:
    return max(0.0, _SHEETS_PAUSE_UNTIL - time.monotonic())


def _wait_for_sheets_request() -> None:
    global _SHEETS_NEXT_REQUEST_AT
    with _SHEETS_REQUEST_LOCK:
        paused = _sheets_cooldown_remaining()
        if paused:
            raise RuntimeError(f"Google Sheets 配额冷却中（还剩 {paused:.0f}s），本次已跳过网络请求")
        delay = _SHEETS_NEXT_REQUEST_AT - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        paused = _sheets_cooldown_remaining()
        if paused:
            raise RuntimeError(f"Google Sheets 配额冷却中（还剩 {paused:.0f}s），本次已跳过网络请求")
        # Share a conservative budget between this process's reads and writes.
        _SHEETS_NEXT_REQUEST_AT = time.monotonic() + 1.5


def _retry_delay(attempt: int, error: urllib.error.HTTPError) -> float:
    """Backoff (seconds). Honor Retry-After when present, else exponential."""
    try:
        retry_after = (error.headers or {}).get("Retry-After")
    except AttributeError:
        retry_after = None
    if retry_after:
        try:
            return max(float(retry_after), 1.0)
        except (TypeError, ValueError):
            pass
    return float(2 ** attempt)


def _google_transient(error: object) -> bool:
    """True for transient/rate-limit errors that make sense to retry later."""
    text = str(error or "")
    if any(marker in text for marker in ("配额冷却中", "配额限流", "稍后自动重试")):
        return True
    if any(f"HTTP {code}" in text for code in (408, 429, 500, 502, 503, 504)):
        return True
    return isinstance(error, OSError)


# 自动转移对瞬时失败（429/锁忙/5xx）最多重试这么多次，超过就停手等手动。
MAX_AUTO_TRANSFER_ATTEMPTS = 12
_LOCK_BUSY_HINT = "正在执行其他表格操作"


def _is_quota_error(error: object) -> bool:
    """True when Google told us to back off — the whole sweep must stop,
    otherwise every record behind it fails on the global cooldown too."""
    text = str(error or "")
    return "HTTP 429" in text or "配额冷却中" in text or "RESOURCE_EXHAUSTED" in text


def _validated_google_sheets_url(url: str) -> str:
    """Restrict Google Sheets API requests carrying Bearer tokens to HTTPS sheets.googleapis.com."""
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or parsed.username or parsed.password or host != "sheets.googleapis.com":
        raise ValueError("Invalid Google Sheets API endpoint URL")
    return urllib.parse.urlunsplit(parsed)


def google_get(url: str) -> dict:
    safe_url = _validated_google_sheets_url(url)
    paused = _sheets_cooldown_remaining()
    if paused:
        raise RuntimeError(f"Google Sheets 配额冷却中（还剩 {paused:.0f}s），本次已跳过网络请求")
    for attempt in range(3):
        request = urllib.request.Request(safe_url, headers={"Authorization": f"Bearer {access_token()}"})
        _wait_for_sheets_request()
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            if error.code == 429:
                # 撞限即全局冷却并立刻抛出；原地 sleep 重试只会继续烧每分钟配额
                _pause_sheets(_retry_delay(attempt, error))
                raise RuntimeError(
                    "Google Sheet 读取失败（HTTP 429 配额限流）：已进入全局冷却，稍后自动重试"
                ) from error
            if error.code not in _GOOGLE_TRANSIENT or attempt == 2:
                raise RuntimeError(
                    f"Google Sheet 读取失败（HTTP {error.code}）：{_redact_secrets(detail[:300])}"
                ) from error
            time.sleep(_retry_delay(attempt, error))
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as error:
            if attempt == 2:
                raise RuntimeError(f"Google Sheet 读取失败：{_redact_secrets(str(error)[:300])}") from error
            time.sleep(float(2 ** attempt))
    raise RuntimeError("Google Sheet 读取失败")


def google_write(url: str, payload: dict, method: str = "POST") -> dict:
    safe_url = _validated_google_sheets_url(url)
    paused = _sheets_cooldown_remaining()
    if paused:
        raise RuntimeError(f"Google Sheets 配额冷却中（还剩 {paused:.0f}s），本次写入已暂缓")
    request = urllib.request.Request(
        safe_url,
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={
            "Authorization": f"Bearer {access_token()}",
            "Content-Type": "application/json",
        },
        method=method,
    )
    _wait_for_sheets_request()
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        if error.code == 429:
            _pause_sheets(60.0)
        raise RuntimeError(f"Google Sheet 回填失败（HTTP {error.code}）：{_redact_secrets(detail[:300])}") from error


def column_letter(number: int) -> str:
    result = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def column_index(letters: str) -> int:
    value = 0
    for char in str(letters or "").upper():
        if not ("A" <= char <= "Z"):
            return 0
        value = value * 26 + (ord(char) - 64)
    return value




def target_date_for_submission(record: dict) -> date:
    match = re.search(r"\d+", str(record.get("seance") or ""))
    if not match:
        raise ValueError("场次无法识别，请填写 1ere、2eme、3eme 等数字场次")
    position = int(match.group())
    if position < 1 or position > 31:
        raise ValueError("场次必须在 1 到 31 之间")
    day = submission_day(record)
    if day is None:
        raise ValueError("填写时间无效，无法判断目标日期")
    return day - timedelta(days=position - 1)


def record_equipe_for_sheet(record: dict, slot: str | None = None) -> str | None:
    resolved_slot = str(slot or record.get("slot") or "").strip()
    equipe = str(record.get("equipe") or "").strip()
    if resolved_slot == "21h30" and equipe in {str(number) for number in range(1, 11)}:
        return equipe
    return None


def find_backfill_sheet(
    config: dict, slot: str, target: date, equipe: object = None, cache: dict | None = None,
    *, chat_id: str = "", workbook: str = "", tab_id: int | None = None, source_workbooks: list[str] | None = None,
) -> dict:
    teams = split_delivery_teams(config, slot, chat_id)
    if not workbook and not source_workbooks and teams and str(equipe or "") not in teams:
        raise ValueError(f"{slot} 此群关联多个分组，记录缺少原表及分组")
    urls = [workbook] if workbook else (source_workbooks or slot_sheet_urls(config, slot, equipe, chat_id=chat_id))
    if not urls:
        team = str(equipe or "").strip()
        display_group = group_label(team, {"bot_language": "zh"}, load_terminology()) if slot == "21h30" else ""
        hint = f"{slot} / {display_group}" if display_group else slot
        raise ValueError(f"{hint} 没有配置 Google Sheet 链接")
    matches = []
    for sheet_id in dict.fromkeys(map(spreadsheet_id, urls)):
        base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
        metadata_key = ("sheet-metadata", sheet_id)
        metadata = cache.get(metadata_key) if cache is not None else None
        if metadata is None:
            metadata = google_get(
                base + "?fields=sheets.properties(sheetId,title,gridProperties(rowCount,columnCount))"
            )
            if cache is not None:
                cache[metadata_key] = metadata
        for item in metadata.get("sheets") or []:
            props = item.get("properties") or {}
            title = str(props.get("title") or "")
            if tab_id is not None and props.get("sheetId") != tab_id:
                continue
            if tab_id is None and parse_tab_date(title, target) != target:
                continue
            matches.append({
                "spreadsheet_id": sheet_id,
                "sheet_id": int(props["sheetId"]),
                "title": title,
                "row_count": int((props.get("gridProperties") or {}).get("rowCount") or 0),
                "column_count": int((props.get("gridProperties") or {}).get("columnCount") or 0),
                "new_format": True,
            })
    if not matches:
        raise ValueError(f"{slot} 的表格中找不到日期分表 {target.month}/{target.day}")
    if len(matches) > 1:
        raise ValueError(f"{slot} 找到多个 {target.month}/{target.day} 日期分表，为避免写错已中止")
    # Protection does not prohibit reads. Let Google authorize the actual write
    # for this account and range; failures still enter the protected-sheet retry.
    return matches[0]


def submission_sheet(record: dict, config: dict, cache: dict | None = None, *, require_origin: bool = False) -> dict:
    workbook, tab = record.get("target_spreadsheet_id"), record.get("target_sheet_id")
    if require_origin and (not workbook or tab is None):
        raise ValueError("旧记录没有保存原表标识，请到 Google 表格核对并处理原行")
    slot = str(record.get("slot") or "")
    target = date.fromisoformat(str(record.get("target_date") or ""))
    return find_backfill_sheet(
        config, slot, target, record_equipe_for_sheet(record, slot), cache,
        chat_id=str(record.get("chat_id") or ""), workbook=str(workbook or record.get("source_workbook_id") or ""),
        tab_id=int(tab) if workbook and tab is not None else None,
        source_workbooks=record.get("source_workbook_ids"),
    )


def backfill_submission(record: dict, config: dict | None = None) -> dict:
    slot = str(record.get("slot") or "")
    if slot not in {"13h", "18h", "21h30"}:
        raise ValueError("缺少 13h / 18h / 21h30 时段，无法判断目标表格")
    target = target_date_for_submission(record)
    equipe = record.get("equipe") if slot == "21h30" else None
    sheet = find_backfill_sheet(
        config or load_config(), slot, target, equipe, chat_id=str(record.get("chat_id") or ""),
        workbook=str(record.get("source_workbook_id") or ""),
        source_workbooks=record.get("source_workbook_ids"),
    )
    origin = {"target_spreadsheet_id": sheet["spreadsheet_id"], "target_sheet_id": sheet["sheet_id"]}
    # 8/11 onward is always the new layout: phone lookup must use N/P.
    new_format = True
    layout = _backfill_layout(new_format, record)
    if sheet["column_count"] < layout["min_columns"]:
        raise ValueError(f"目标分表不足 {layout['range_end']} 列，已中止回填")
    base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet['spreadsheet_id']}"
    target_row = 7
    inviter = str(record.get("name") or record.get("username") or "").strip()
    name = str(record.get("participant_name") or "").strip()
    phone = re.sub(r"\D", "", str(record.get("phone") or ""))
    if not inviter or not name or not phone:
        raise ValueError("填写人、姓名或号码为空，已中止回填")
    # 去重：号码已在分表 N/P 列出现就不再插新行，直接复用既有行。
    # 调用方照常给填写人发链接（链接按时段/场次生成，与是否插行无关）。
    if sheet["row_count"] >= 1:
        title = sheet["title"].replace("'", "''")
        lookup = urllib.parse.quote(
            f"'{title}'!A1:{layout['range_end']}{sheet['row_count']}", safe=""
        )
        existing = google_get(f"{base}/values/{lookup}?majorDimension=ROWS").get("values") or []
        dupes = [
            index for index, values in enumerate(existing, start=1)
            if _row_matches_phone(values, layout, phone)
        ]
        if dupes:
            if len(dupes) > 1:
                dupes = [
                    index for index in dupes
                    if str((existing[index - 1] + [""] * 16)[layout["name"]]).strip() == name
                    and any(str((existing[index - 1] + [""] * 16)[column]).strip() == inviter
                            for column in {layout["inviter"], 7})
                ]
                if len(dupes) != 1:
                    raise ValueError("同号码存在多行，无法唯一确认原记录，已中止回填；请核对表格")
            row = dupes[0]
            values = existing[row - 1] + [""] * 16
            inviter_column = layout["inviter"]
            if str(values[inviter_column]).strip() != inviter and str(values[7]).strip() == inviter:
                inviter_column = 7
            log(f"backfill dedup: phone {phone} already at row {row}, skip insert")
            return {
                **origin,
                "target_date": target.isoformat(),
                "target_sheet": sheet["title"],
                "target_row": row,
                "target_range": f"A{row}:{layout['range_end']}{row}",
                "clean_phone": phone,
                "inviter_column": column_letter(inviter_column + 1),
                "duplicate": True,
            }
    requests = []
    if sheet["row_count"] < target_row:
        requests.append({"appendDimension": {
            "sheetId": sheet["sheet_id"],
            "dimension": "ROWS",
            "length": target_row - sheet["row_count"],
        }})
    requests.extend([
        {"insertDimension": {
            "range": {
                "sheetId": sheet["sheet_id"], "dimension": "ROWS",
                "startIndex": target_row - 1, "endIndex": target_row,
            },
            "inheritFromBefore": False,
        }},
        {"updateCells": {
            "range": {"sheetId": sheet["sheet_id"], "startRowIndex": target_row - 1,
                      "endRowIndex": target_row, "startColumnIndex": 0,
                      "endColumnIndex": sheet["column_count"]},
            "fields": "userEnteredFormat.backgroundColorStyle",
        }},
        {"updateCells": {
            "range": {"sheetId": sheet["sheet_id"], "startRowIndex": target_row - 1,
                      "endRowIndex": target_row, "startColumnIndex": 0, "endColumnIndex": 1},
            "rows": [{"values": [{"userEnteredValue": {"stringValue": "挂场"}}]}],
            "fields": "userEnteredValue",
        }},
        {"updateCells": {
            "range": {"sheetId": sheet["sheet_id"], "startRowIndex": target_row - 1,
                      "endRowIndex": target_row, "startColumnIndex": layout["inviter"],
                      "endColumnIndex": layout["inviter"] + 1},
            "rows": [{"values": [{"userEnteredValue": {"stringValue": inviter}}]}],
            "fields": "userEnteredValue",
        }},
        {"updateCells": {
            "range": {"sheetId": sheet["sheet_id"], "startRowIndex": target_row - 1,
                      "endRowIndex": target_row, "startColumnIndex": layout["name"],
                      "endColumnIndex": layout["name"] + 1},
            "rows": [{"values": [{"userEnteredValue": {"stringValue": name}}]}],
            "fields": "userEnteredValue",
        }},
    ])
    phone_request = {
        "updateCells": {
            "range": {"sheetId": sheet["sheet_id"], "startRowIndex": target_row - 1,
                      "endRowIndex": target_row, "startColumnIndex": layout["phones"][0],
                      "endColumnIndex": layout["phones"][1] + 1},
            "rows": [{"values": [
                {"userEnteredValue": {"stringValue": phone}},
                {"userEnteredValue": {"stringValue": phone}},
            ]}],
            "fields": "userEnteredValue",
        },
    }
    if layout["phones"][1] == layout["phones"][0] + 1:
        requests.append(phone_request)
    else:
        # New format keeps N and P separated by the O name column: two cells.
        for column_index in layout["phones"]:
            requests.append({"updateCells": {
                "range": {"sheetId": sheet["sheet_id"], "startRowIndex": target_row - 1,
                          "endRowIndex": target_row, "startColumnIndex": column_index,
                          "endColumnIndex": column_index + 1},
                "rows": [{"values": [{"userEnteredValue": {"stringValue": phone}}]}],
                "fields": "userEnteredValue",
            }})
    google_write(base + ":batchUpdate", {"requests": requests})
    return {
        **origin,
        "target_date": target.isoformat(),
        "target_sheet": sheet["title"],
        "target_row": target_row,
        "target_range": f"A{target_row}:{layout['range_end']}{target_row}",
        "clean_phone": phone,
        "inviter_column": column_letter(layout["inviter"] + 1),
    }


def run_submission_backfill(
    submission_id: str, force: bool = False, wait_for_lock: bool = False
) -> dict:
    acquired = BACKFILL_LOCK.acquire(timeout=60) if wait_for_lock else BACKFILL_LOCK.acquire(blocking=False)
    if not acquired:
        record = next((item for item in load_submissions() if item.get("id") == submission_id), None)
        if record and not record.get("backfilled"):
            update_submission(
                submission_id, backfill_status="error", backfill_retry_locked=True,
                backfill_error="已有一条记录正在回填，请稍后再试",
            )
        raise RuntimeError("已有一条记录正在回填，请稍后再试")
    try:
        record = next((item for item in load_submissions() if item.get("id") == submission_id), None)
        if not record:
            raise ValueError("填写结果不存在或已删除")
        if record.get("backfilled") and not force:
            return record
        if record.get("backfilled"):
            result = update_backfilled_values(
                record,
                str(record.get("participant_name") or "").strip(),
                str(record.get("clean_phone") or record.get("phone") or "").strip(),
                force=True,
            )
            return update_submission(
                submission_id, **result, backfilled=True, backfill_status="done",
                backfill_error="", backfilled_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            )
        update_submission(
            submission_id, backfill_status="running", backfill_error="",
        )
        try:
            result = backfill_submission(record)
        except Exception as error:
            changes: dict = {
                "backfilled": False, "backfill_status": "error",
                "backfill_error": _friendly_sheet_error(error),
            }
            if _backfill_retryable(error):
                # 瞬时失败或表格被锁：每小时自动重试一次，直到进去为止。
                changes["backfill_retry_locked"] = True
            update_submission(submission_id, **changes)
            send_admin_alert(load_config(), "Google Sheet 回填失败", error, f"backfill:{submission_id}")
            raise
        return update_submission(
            submission_id, **result, backfilled=True, backfill_status="done",
            backfill_error="", backfilled_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            backfill_retry_locked=False, backfill_retry_count=0,
        )
    finally:
        BACKFILL_LOCK.release()


def delete_submission_from_sheet(submission_id: str, config: dict | None = None) -> dict:
    if not BACKFILL_LOCK.acquire(blocking=False):
        raise RuntimeError("正在执行其他表格操作，请稍后再试")
    try:
        record = next((item for item in load_submissions() if item.get("id") == submission_id), None)
        if not record:
            raise ValueError("填写结果不存在或已删除")
        if not record.get("backfilled"):
            raise ValueError("这条记录尚未回填，Google Sheet 中没有可删除的行")
        if record.get("duplicate"):
            raise ValueError("这条记录复用了表格已有行，不能删除原始行；请仅删除本地记录")
        sheet = submission_sheet(record, config or load_config(), require_origin=True)
        phone = re.sub(r"\D", "", str(record.get("clean_phone") or record.get("phone") or ""))
        if not phone:
            raise ValueError("记录没有有效号码，无法定位号码列")
        layout = _backfill_layout(True, record)
        title = sheet["title"].replace("'", "''")
        base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet['spreadsheet_id']}"
        lookup = urllib.parse.quote(
            f"'{title}'!A1:{layout['range_end']}{sheet['row_count']}", safe=""
        )
        rows = google_get(f"{base}/values/{lookup}?majorDimension=ROWS").get("values") or []
        matches = [
            index for index, values in enumerate(rows, start=1)
            if _row_has_phone(values, layout, phone)
        ]
        for column_index, expected in (
            (layout["name"], str(record.get("participant_name") or "").strip()),
            (layout["inviter"], str(record.get("name") or record.get("username") or "").strip()),
            (0, "挂场"),
        ):
            narrowed = [
                index for index in matches
                if expected and str((rows[index - 1] + [""] * (layout["phones"][1] + 1))[column_index]).strip() == expected
            ]
            matches = narrowed
        if len(matches) != 1:
            reason = "找不到" if not matches else "找到多行"
            raise ValueError(f"{layout['label']} 列按号码{reason}，为避免删除错误行已中止")
        row = matches[0]
        google_write(base + ":batchUpdate", {"requests": [{"deleteDimension": {
            "range": {
                "sheetId": sheet["sheet_id"], "dimension": "ROWS",
                "startIndex": row - 1, "endIndex": row,
            },
        }}]})
        return update_submission(
            submission_id,
            backfilled=False,
            backfill_status="deleted",
            backfill_error="",
            sheet_deleted_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            sheet_deleted_from=f"{sheet['title']}!{row}",
            target_row=0,
            target_range="",
        )
    finally:
        BACKFILL_LOCK.release()


def update_backfilled_values(
    record: dict, participant_name: str, phone: str, config: dict | None = None,
    force: bool = False, inviter: str | None = None,
) -> dict:
    sheet = submission_sheet(record, config or load_config(), require_origin=True)
    row = int(record.get("target_row") or 0)
    if row < 1:
        raise ValueError("原回填位置无效，已中止编辑")
    layout = _backfill_layout(True, record)
    pad = layout["phones"][1] + 1
    title = sheet["title"].replace("'", "''")
    base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet['spreadsheet_id']}"
    check_range = urllib.parse.quote(f"'{title}'!A{row}:{layout['range_end']}{row}", safe="")
    values = google_get(f"{base}/values/{check_range}?majorDimension=ROWS").get("values") or [[]]
    current = (values[0] + [""] * pad)[:pad]
    old_phone = re.sub(r"\D", "", str(record.get("clean_phone") or record.get("phone") or ""))
    old_name = str(record.get("participant_name") or "").strip()
    old_inviter = str(record.get("name") or record.get("username") or "").strip()
    new_inviter = old_inviter if inviter is None else inviter.strip()

    def exact(values: list) -> bool:
        values = (values + [""] * pad)[:pad]
        return (
            str(values[0]).strip() in {"", "挂场"}
            and (not old_inviter or str(values[layout["inviter"]]).strip() == old_inviter)
            and str(values[layout["name"]]).strip() == old_name
            and _row_has_phone(values, layout, old_phone)
        )

    if not exact(current):
        lookup_range = urllib.parse.quote(
            f"'{title}'!A1:{layout['range_end']}{sheet['row_count']}", safe=""
        )
        rows = google_get(f"{base}/values/{lookup_range}?majorDimension=ROWS").get("values") or []
        matches = [
            index for index, values in enumerate(rows, start=1)
            if exact(values) and str((values + [""])[0]).strip() == "挂场"
        ]
        if len(matches) == 1:
            row = matches[0]
            current = (rows[row - 1] + [""] * pad)[:pad]
        else:
            partial = (
                str(current[0]).strip() in {"", "挂场"}
                and (not old_inviter or str(current[layout["inviter"]]).strip() == old_inviter)
                and (
                    str(current[layout["name"]]).strip() == old_name
                    or _row_has_phone(current, layout, old_phone)
                )
            )
            if not force:
                raise ValueError("Google Sheet 这一行已被修改，为避免覆盖别人内容，编辑已中止")
            if not partial:
                raise ValueError("无法安全定位原回填记录，已禁止强制覆盖")
    clean_phone = re.sub(r"\D", "", phone)
    write_requests = [
        {"updateCells": {
            "range": {"sheetId": sheet["sheet_id"], "startRowIndex": row - 1,
                      "endRowIndex": row, "startColumnIndex": 0, "endColumnIndex": 1},
            "rows": [{"values": [{"userEnteredValue": {"stringValue": "挂场"}}]}],
            "fields": "userEnteredValue",
        }},
        {"updateCells": {
            "range": {"sheetId": sheet["sheet_id"], "startRowIndex": row - 1,
                      "endRowIndex": row, "startColumnIndex": layout["name"],
                      "endColumnIndex": layout["name"] + 1},
            "rows": [{"values": [{"userEnteredValue": {"stringValue": participant_name}}]}],
            "fields": "userEnteredValue",
        }},
    ]
    if layout["phones"][1] == layout["phones"][0] + 1:
        write_requests.append({"updateCells": {
            "range": {"sheetId": sheet["sheet_id"], "startRowIndex": row - 1,
                      "endRowIndex": row, "startColumnIndex": layout["phones"][0],
                      "endColumnIndex": layout["phones"][1] + 1},
            "rows": [{"values": [
                {"userEnteredValue": {"stringValue": clean_phone}},
                {"userEnteredValue": {"stringValue": clean_phone}},
            ]}],
            "fields": "userEnteredValue",
        }})
    else:
        for column_index in layout["phones"]:
            write_requests.append({"updateCells": {
                "range": {"sheetId": sheet["sheet_id"], "startRowIndex": row - 1,
                          "endRowIndex": row, "startColumnIndex": column_index,
                          "endColumnIndex": column_index + 1},
                "rows": [{"values": [{"userEnteredValue": {"stringValue": clean_phone}}]}],
                "fields": "userEnteredValue",
            }})
    if inviter is not None:
        write_requests.append({"updateCells": {
            "range": {"sheetId": sheet["sheet_id"], "startRowIndex": row - 1,
                      "endRowIndex": row, "startColumnIndex": layout["inviter"],
                      "endColumnIndex": layout["inviter"] + 1},
            "rows": [{"values": [{"userEnteredValue": {"stringValue": new_inviter}}]}],
            "fields": "userEnteredValue",
        }})
    google_write(base + ":batchUpdate", {"requests": write_requests})
    return {
        "clean_phone": clean_phone, "target_row": row,
        "inviter_column": column_letter(layout["inviter"] + 1),
        "target_range": f"A{row}:{layout['range_end']}{row}", "target_sheet": sheet["title"],
    }


def ensure_backfill_marker(
    record: dict, config: dict | None = None, force: bool = False
) -> bool:
    sheet = submission_sheet(record, config or load_config(), require_origin=True)
    row = int(record.get("target_row") or 0)
    if row < 1:
        raise ValueError("原回填位置无效，无法补写挂场")
    title = sheet["title"].replace("'", "''")
    base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet['spreadsheet_id']}"
    cell_range = urllib.parse.quote(f"'{title}'!A{row}", safe="")
    values = google_get(f"{base}/values/{cell_range}?majorDimension=ROWS").get("values") or []
    current = str(values[0][0]).strip() if values and values[0] else ""
    if current == "挂场":
        return False
    if current and not force:
        raise ValueError("A 列已有其他内容，未覆盖")
    google_write(base + ":batchUpdate", {"requests": [{"updateCells": {
        "range": {"sheetId": sheet["sheet_id"], "startRowIndex": row - 1,
                  "endRowIndex": row, "startColumnIndex": 0, "endColumnIndex": 1},
        "rows": [{"values": [{"userEnteredValue": {"stringValue": "挂场"}}]}],
        "fields": "userEnteredValue",
    }}]})
    return True


def edit_submission(
    submission_id: str, participant_name: str, phone: str,
    attendance: str | None = None, force: bool = False, name: str | None = None,
) -> dict:
    participant_name, phone = participant_name.strip(), phone.strip()
    if not participant_name or not re.sub(r"\D", "", phone):
        raise ValueError("姓名和电话号码不能为空")
    if name is not None:
        name = name.strip()
        if not name:
            raise ValueError("填写人员不能为空")
    if not BACKFILL_LOCK.acquire(blocking=False):
        raise RuntimeError("正在执行其他表格操作，请稍后再试")
    try:
        record = next((item for item in load_submissions() if item.get("id") == submission_id), None)
        if not record:
            raise ValueError("填写结果不存在或已删除")
        duplicate = find_duplicate_submission(
            {**record, "participant_name": participant_name, "phone": phone,
             "clean_phone": re.sub(r"\D", "", phone)},
            exclude_id=submission_id,
        )
        if duplicate:
            raise ValueError("这个号码已经有另一条填写记录，请修改为其他号码")
        clean_phone = re.sub(r"\D", "", phone)
        identity_changed = (
            participant_name != str(record.get("participant_name") or "").strip()
            or not _phones_match(clean_phone, record.get("clean_phone") or record.get("phone"))
        )
        manual_attendance = attendance.strip()[:300] if attendance is not None else None
        attendance_changed = (
            manual_attendance is not None
            and manual_attendance != str(record.get("attendance") or "").strip()
        )
        changes = {"clean_phone": clean_phone}
        if record.get("backfilled"):
            changes.update(update_backfilled_values(
                record, participant_name, phone, force=force, inviter=name,
            ))
        if identity_changed:
            changes.update(
                attendance="", attendance_status="pending", attendance_error="",
                attendance_range="", attendance_checked_at="",
                attendance_final_checked_at="", attendance_attempted_at="",
                attendance_report_verified_at="", attendance_abandoned=False,
                attendance_manual_override=False, attendance_manual_value="",
                attendance_manual_at="", offline_notified_sig="", offline_notified_at="",
                attendance_transferred=False, attendance_transfer_status="",
                attendance_transfer_error="", attendance_transfer_skipped=False,
                attendance_transfer_skip_reason="", attendance_transfer_abandoned=False,
                attendance_transfer_attempts=0, attendance_transfer_attempted_at="",
                attendance_transfer_date="", attendance_transfer_sheet="",
                attendance_transfer_row=0, attendance_transfer_range="",
                attendance_transferred_at="", attendance_transfer_highlighted=False,
            )
        if attendance_changed:
            now = datetime.now()
            checked_at = now.strftime("%Y-%m-%d %H:%M:%S")
            try:
                final_check = now >= attendance_due_at(record)
            except (TypeError, ValueError):
                final_check = False
            changes.update(
                attendance=manual_attendance,
                attendance_status="done" if final_check else "monitoring",
                attendance_error="",
                attendance_checked_at=checked_at,
                attendance_final_checked_at=checked_at if final_check else "",
                attendance_report_verified_at="",
                attendance_attempted_at=checked_at,
                attendance_manual_override=True,
                attendance_manual_value=manual_attendance,
                attendance_manual_at=checked_at,
            )
        if name is not None:
            changes["name"] = name[:300]
        return update_submission(
            submission_id, participant_name=participant_name[:300], phone=phone[:300],
            **changes, edited_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        )
    finally:
        BACKFILL_LOCK.release()


def change_submission_slot(submission_id: str, slot: str) -> dict:
    with BACKFILL_LOCK:
        record = next((item for item in load_submissions() if item.get("id") == submission_id), None)
        if not record:
            raise ValueError("填写结果不存在或已删除")
        if record.get("slot") == slot:
            return record
        if record.get("backfilled") or record.get("attendance_transferred"):
            raise ValueError("这条记录已写入表格。请先核对并处理原表记录，再在目标时段重新登记")
        config = load_config()
        chat = str(record.get("chat_id") or "")
        if chat and slot not in chat_slots(config, chat):
            raise ValueError("该记录来源群未配置到目标时段")
        if not slot_sheet_urls(config, slot, record_equipe_for_sheet(record, slot), chat_id=chat):
            raise ValueError("请先配置目标时段对应的 Google 表格")
        updated = {**record, "slot": slot}
        if find_duplicate_submission(updated, exclude_id=submission_id):
            raise ValueError("目标时段已有相同提交")
        return update_submission(
            submission_id, slot=slot, invitation_date="", target_date="", target_sheet="", target_row=0, target_range="",
            source_workbook_id="", source_workbook_ids=[], target_spreadsheet_id="", target_sheet_id=None,
            backfill_status="pending", backfill_error="",
            backfill_retry_locked=False, backfill_retry_count=0, attendance="", attendance_status="pending",
            attendance_attempted_at="", attendance_checked_at="", attendance_final_checked_at="",
            attendance_report_verified_at="", attendance_transfer_status="", attendance_manual_override=False,
        )


def attendance_column(seance: object, new_format: bool = False) -> str:
    match = re.search(r"\d+", str(seance or ""))
    position = int(match.group()) if match else 0
    if position < 1 or position > 8:
        raise ValueError("场次必须在 1 到 8 之间")
    # Old: AA, AC, AE, AG, AI, AK, AM, AO.
    # New: AW, AY, BA, BC, BE, BG, BI, BK.
    return column_letter((47 if new_format else 25) + position * 2)


def attendance_session_date(record: dict) -> date:
    day = submission_day(record)
    if day is not None:
        return day
    target = date.fromisoformat(str(record.get("target_date") or ""))
    match = re.search(r"\d+", str(record.get("seance") or "1"))
    return target + timedelta(days=int(match.group()) - 1 if match else 0)


def attendance_due_at(record: dict) -> datetime:
    target = attendance_session_date(record)
    slot_time = {"13h": "13:00", "18h": "18:00", "21h30": "21:30"}.get(str(record.get("slot") or ""))
    if not slot_time:
        raise ValueError("缺少有效时段，无法计算时间记录读取时间")
    starts_at = datetime.combine(target, datetime.strptime(slot_time, "%H:%M").time())
    return starts_at + timedelta(hours=2, minutes=30)


def attendance_refresh_active(record: dict, now: datetime) -> bool:
    """Stop one slot's reads as soon as the next slot starts."""
    target = attendance_session_date(record)
    slot = str(record.get("slot") or "")
    next_slot = {
        "13h": (target, "18:00"),
        "18h": (target, "21:30"),
        "21h30": (target + timedelta(days=1), "13:00"),
    }.get(slot)
    if not next_slot:
        raise ValueError("缺少有效时段，无法计算自动刷新结束时间")
    end_date, end_time = next_slot
    return now < datetime.combine(end_date, datetime.strptime(end_time, "%H:%M").time())


def manual_refresh_slot(now: datetime | None = None) -> str:
    """Return the only slot eligible for the all-time bulk refresh today."""
    now = now or datetime.now()
    minutes = now.hour * 60 + now.minute
    if minutes < 16 * 60:
        return "13h"
    if minutes < 21 * 60:
        return "18h"
    return "21h30"


def _lookup_attendance_row(
    rows: list,
    expected_phone: str,
    record: dict,
    new_format: bool = False,
) -> list[int]:
    layout = _backfill_layout(new_format, record)
    matches = [
        index for index, values in enumerate(rows, start=1)
        if _row_has_phone(values, layout, expected_phone)
    ]
    name = str(record.get("participant_name") or "").strip()
    inviter = str(record.get("name") or record.get("username") or "").strip()
    for column_index, expected in ((layout["name"], name), (0, "挂场"), (layout["inviter"], inviter)):
        narrowed = [
            index for index in matches
            if expected and str((rows[index - 1] + [""] * (layout["phones"][1] + 1))[column_index]).strip() == expected
        ]
        matches = narrowed or matches
    return matches


def _choose_attendance_row(
    matches: list[int],
    attendance_by_row: dict[int, str],
    preferred_row: int,
) -> tuple[int, str]:
    """Resolve duplicate phone rows using actual attendance content.

    Populated rows win over empty placeholders. Conflicting populated values
    require manual review instead of choosing an arbitrary row.
    """
    populated = [row for row in matches if str(attendance_by_row.get(row) or "").strip()]
    if len({str(attendance_by_row[row]).strip() for row in populated}) > 1:
        raise ValueError("同号码多行考勤内容冲突，已停止自动选行；请核对表格")
    candidates = populated or matches
    chosen = min(candidates, key=lambda row: (abs(row - preferred_row), row))
    return chosen, str(attendance_by_row.get(chosen) or "").strip()


def attendance_sheet(record: dict, config: dict, cache: dict) -> dict:
    key = (record.get("slot"), record.get("target_date"), record.get("chat_id"),
           record.get("target_spreadsheet_id"), record.get("target_sheet_id"))
    if key not in cache:
        cache[key] = submission_sheet(record, config, cache)
    return cache[key]


def read_attendance(
    record: dict, config: dict | None = None, sheet: dict | None = None,
    sheet_cache: dict | None = None, preserve_manual: bool = True,
) -> dict:
    row = int(record.get("target_row") or 0)
    if not record.get("backfilled") or row < 1:
        raise ValueError("记录尚未回填，无法读取参加时长")
    expected_phone = re.sub(
        r"\D", "", str(record.get("clean_phone") or record.get("phone") or "")
    )
    if not expected_phone:
        raise ValueError("记录缺少号码，无法确认参加时长所在行")
    active_config = config or load_config()
    sheet = sheet or (
        attendance_sheet(record, active_config, sheet_cache)
        if sheet_cache is not None
        else submission_sheet(record, active_config)
    )
    # 8/11 onward is always the new layout: phone lookup must use N/P.
    new_format = True
    column = attendance_column(record.get("seance"), new_format)
    required_column = column_index(column)
    if sheet["column_count"] < required_column:
        raise ValueError(f"目标分表不足 {column} 列，无法读取参加时长")
    layout = _backfill_layout(new_format, record)
    title = sheet["title"].replace("'", "''")
    base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet['spreadsheet_id']}"
    row_count = max(1, int(sheet.get("row_count") or 1))
    # Read identities and attendance together so moved/duplicate rows are
    # checked against the same fresh response, including a populated old row.
    last_column = column_letter(max(required_column, column_index(layout["lookup_end"])))
    if sheet_cache is not None:
        # One fresh batch read covers every session column on this tab.
        last_column = column_letter(min(sheet["column_count"], column_index(attendance_column("8", True))))
    lookup_range = urllib.parse.quote(f"'{title}'!A1:{last_column}{row_count}", safe="")
    rows_key = ("attendance-rows", sheet["spreadsheet_id"], sheet["sheet_id"])
    rows = sheet_cache.get(rows_key) if sheet_cache is not None else None
    if rows is None:
        rows = google_get(f"{base}/values/{lookup_range}?majorDimension=ROWS").get("values") or []
        # Callers create this cache for one refresh batch, never for later runs.
        if sheet_cache is not None:
            sheet_cache[rows_key] = rows
    matches = _lookup_attendance_row(rows, expected_phone, record, new_format)
    if not matches:
        raise ValueError(f"原回填行已变化，{layout['label']} 列按号码找不到，已停止读取")
    attendance_by_row = {
        candidate: str((rows[candidate - 1] + [""] * required_column)[required_column - 1]).strip()
        for candidate in matches
    }
    row, value = _choose_attendance_row(matches, attendance_by_row, row)
    # Automatic checks and reports retain an explicit local correction. A manual
    # refresh can opt back into the sheet value after a successful fresh read.
    if preserve_manual and record.get("attendance_manual_override"):
        value = str(record.get("attendance_manual_value") or "").strip()
    return {
        "attendance": value, "attendance_range": f"{sheet['title']}!{column}{row}",
        "target_row": row, "target_range": f"A{row}:{layout['range_end']}{row}",
    }


# Bright lime green similar to the manual sheet highlight in screenshots.
ATTENDANCE_HIGHLIGHT_COLOR = {"red": 0.0, "green": 1.0, "blue": 0.0}


def attendance_transfer_cell_value(attendance: str, highlight: bool) -> dict:
    cell: dict = {"userEnteredValue": {"stringValue": attendance}}
    if highlight:
        cell["userEnteredFormat"] = {"backgroundColor": dict(ATTENDANCE_HIGHLIGHT_COLOR)}
    return cell


def _contains_any_keyword(text: str, keywords: list[str]) -> bool:
    folded = text.casefold()
    return any(keyword and keyword.casefold() in folded for keyword in keywords)


def attendance_minutes(value: object, profile: dict | None = None) -> int | None:
    text = str(value or "").strip()
    if not text or text == "/":
        return 0
    match = re.search(r"(\d+)\s*(?:mins?|分钟)", text, re.I)
    if match:
        return int(match.group(1))
    duration = re.fullmatch(r"(\d+):(\d+)(?::\d+)?", text)
    if duration:
        return int(duration.group(1)) * 60 + int(duration.group(2))
    rules = attendance_rules(profile)
    if _contains_any_keyword(text, rules["absent_keywords"]) or _contains_any_keyword(text, rules["offline_keywords"]):
        return 0
    return None


# 掉线提醒：满 40 分钟算达标，不提醒。
OFFLINE_STANDARD_MINUTES = 40
# 只提醒 24 小时内新发现的状态（新提交/新读到），多年旧账不翻出来打扰。
NOTIFY_FRESH_HOURS = 24
# 单轮最多提醒条数，防一次性刷屏（没发完的下轮继续）。
MAX_NOTIFY_PER_SWEEP = 10
# 各时段开会时刻：只提醒当前正在进行的时段，过点了的不说。
SLOT_STARTS = {"13h": "13:00", "18h": "18:00", "21h30": "21:30"}
SLOT_MEETING_MINUTES = 90


def _slot_active_now(slot: str, now: datetime) -> bool:
    start = SLOT_STARTS.get(str(slot or "").strip())
    if not start:
        return False
    begins = datetime.combine(now.date(), datetime.strptime(start, "%H:%M").time())
    return begins <= now <= begins + timedelta(minutes=SLOT_MEETING_MINUTES)


def _record_fresh(record: dict, now: datetime) -> bool:
    for key in ("submitted_at", "attendance_checked_at", "backfilled_at"):
        try:
            seen = datetime.strptime(str(record.get(key) or ""), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if timedelta(0) <= now - seen <= timedelta(hours=NOTIFY_FRESH_HOURS):
            return True
    return False


def _offline_minutes(attendance: str, profile: dict | None = None) -> int | None:
    """Extract listened minutes for an offline drop marker from terminology rules."""
    text = str(attendance or "")
    offline_keywords = attendance_rules(profile)["offline_keywords"]
    if not offline_keywords or not _contains_any_keyword(text, offline_keywords):
        return None
    match = re.search(r"(\d+)\s*(?:mins?|分钟)", text, re.I)
    if match:
        return int(match.group(1))
    clock = re.search(r"(\d+):(\d+)(?::\d+)?", text)
    if clock:
        return int(clock.group(1)) * 60 + int(clock.group(2))
    return None


def _missing_reason(record: dict, attendance: str, profile: dict | None = None) -> str | None:
    """Detect whether an empty or absent marker indicates missing attendance."""
    if (
        not record.get("backfilled")
        or not record.get("attendance_checked_at")
        or record.get("attendance_status") not in {"monitoring", "done"}
        or record.get("attendance_error")
    ):
        return None
    text = str(attendance or "").strip()
    if not text:
        if str(record.get("attendance_status") or "") == "error":
            return None
        return "empty"
    if _contains_any_keyword(text, attendance_rules(profile)["absent_keywords"]):
        return "absent"
    return None


def notify_offline_drops(config: dict | None = None, now: datetime | None = None) -> dict:
    """扫描已有考勤并提醒填表人（只读本地记录，不调 Google 接口）。

    两种情况都会提醒（发到填写所在的群）：
    - 掉线且不足 40 分钟 → 去喊人回来/跟进；
    - 未到场（考勤空 / 明确没有参加）→ 去确认找人。
    只看当前正在进行的时段（过点了的不说），只提醒 24 小时内新发现的状态，
    同一状态只提醒一次，同一接收人的提醒合并为一条，单轮最多 10 条消息。
    """
    config = config or load_config()
    now = now or datetime.now()
    profile = load_terminology()
    pass_minutes = attendance_rules(profile)["pass_minutes"]
    result = {"checked": 0, "notified": 0}
    pending: dict[tuple[str, str], dict] = {}
    for record in load_submissions():
        attendance = str(record.get("attendance") or "")
        minutes = _offline_minutes(attendance, profile)
        if minutes is not None and minutes < pass_minutes:
            kind, detail = "offline", minutes
        else:
            reason = _missing_reason(record, attendance, profile)
            if minutes is not None or reason is None:
                continue
            kind, detail = "missing", reason
        if not _slot_active_now(record.get("slot"), now):
            continue
        if not _record_fresh(record, now):
            continue
        result["checked"] += 1
        sig = f"{kind}:{re.sub(r'\s+', '', attendance)}"
        if record.get("offline_notified_sig") == sig:
            continue
        chat_id = str(record.get("chat_id") or "").strip()
        user_id = str(record.get("user_id") or "").strip()
        if not chat_id or not user_id:
            continue
        pending.setdefault((chat_id, user_id), {
            "chat_id": chat_id, "user_id": user_id,
            "filler": html.escape(str(record.get("name") or "")),
            "items": [],
        })["items"].append((record, kind, detail, sig))

    for group in pending.values():
        if result["notified"] >= MAX_NOTIFY_PER_SWEEP:
            break
        user_config = config_for_user(config, {"id": group["user_id"]}, group["items"][0][0].get("language"))
        bodies = []
        for record, kind, detail, sig in group["items"]:
            participant = html.escape(str(record.get("participant_name") or "").strip())
            who = participant if participant else bot_text(user_config, "La personne inscrite", "登记的参与者")
            if kind == "offline":
                body = bot_text(user_config, f"{who} est partie après {detail} minutes.", f'{who} 在参加 {detail} 分钟后离开了。')
            elif detail == "absent":
                body = bot_text(user_config, f"{who} n'est pas encore là.", f'{who} 还没有参加。')
            else:
                body = bot_text(user_config, f"{who} n'est pas encore là.", f'{who} 还没有参加。')
            bodies.append((record, sig, body))
        try:
            telegram_api(config, "sendMessage", {
                "chat_id": group["chat_id"],
                "text": f'<a href="tg://user?id={group["user_id"]}">@{group["filler"]}</a>\n' + "\n".join(body for _, _, body in bodies),
                "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": True},
            })
        except Exception as error:
            log(f"offline notice failed user_id={group['user_id']}: {error}")
            continue
        for record, sig, _ in bodies:
            update_submission(record["id"], offline_notified_sig=sig,
                              offline_notified_at=now.strftime("%Y-%m-%d %H:%M:%S"))
        result["notified"] += 1
        log(f"attendance notice sent user_id={group['user_id']} items={len(bodies)}")
    return result


def transfer_attendance(
    submission_id: str, target_date: str, force: bool = False, config: dict | None = None,
    destination_cache: dict | None = None, auto: bool = False,
) -> dict:
    try:
        target = date.fromisoformat(target_date)
    except ValueError as error:
        raise ValueError("请选择有效的目标日期") from error
    if not BACKFILL_LOCK.acquire(blocking=False):
        raise RuntimeError("正在执行其他表格操作，请稍后再试")
    record = None
    try:
        record = next((item for item in load_submissions() if item.get("id") == submission_id), None)
        if not record:
            raise ValueError("填写结果不存在或已删除")
        attendance = str(record.get("attendance") or "").strip()
        phone = re.sub(r"\D", "", str(record.get("clean_phone") or record.get("phone") or ""))
        if not attendance:
            raise ValueError("这条记录没有时间记录，请先点击时间记录“刷新”")
        if not phone:
            raise ValueError("这条记录没有有效号码，无法定位号码列")
        update_submission(
            submission_id, attendance_transfer_status="checking", attendance_transfer_error="",
            attendance_transfer_attempted_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            attendance_transfer_skipped=False, attendance_transfer_skip_reason="",
            attendance_transfer_abandoned=False,
        )
        active_config = config or load_config()
        source_slot = record.get("slot")
        destination_slot = "21h30"
        equipe = record_equipe_for_sheet(record, destination_slot)
        destination_chat = str(record.get("chat_id") or "")
        workbook = ""
        sources = []
        if destination_slot == source_slot:
            workbook = str(record.get("target_spreadsheet_id") or record.get("source_workbook_id") or "")
            if target.isoformat() != record.get("target_date"):
                sources = record.get("source_workbook_ids") or []
                if sources:
                    workbook = ""
        else:
            if not equipe and not record.get("equipe"):
                equipe = equipe_for_chat_id(active_config, destination_chat, source_slot)
            if equipe not in EQUIPE_OPTIONS[:10]:
                raise ValueError(f"{source_slot} 记录未确定所属分组，请在 WhatsApp 群组列表设置所属分组")
            sources = slot_sheet_urls(active_config, destination_slot, equipe)
            if not sources:
                label = group_label(equipe, {"bot_language": "zh"}, load_terminology())
                raise ValueError(f"{label}缺少回填表格，请在 21h30 的对应分组填写 Google 表格链接")
        sheet = find_backfill_sheet(
            active_config, destination_slot, target, equipe, destination_cache,
            chat_id=destination_chat, workbook=workbook, source_workbooks=sources,
        )
        new_format = True
        column = attendance_column(record.get("seance"), new_format)
        column_number = sum(
            (ord(char) - 64) * 26 ** index
            for index, char in enumerate(reversed(column))
        )
        if sheet["column_count"] < column_number:
            raise ValueError(f"{destination_slot} 目标分表不足 {column} 列，已中止转移")
        layout = _backfill_layout(new_format, record)
        title = sheet["title"].replace("'", "''")
        base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet['spreadsheet_id']}"
        # Row positions can change between calls while BACKFILL_LOCK is released.
        # Re-read identities and attendance together for every transfer.
        lookup = urllib.parse.quote(f"'{title}'!A1:{column}{sheet['row_count']}", safe="")
        rows = google_get(f"{base}/values/{lookup}?majorDimension=ROWS").get("values") or []
        matches = [
            index for index, values in enumerate(rows, start=1)
            if _row_has_phone(values, layout, phone)
        ]
        name = str(record.get("participant_name") or "").strip()
        named = [
            index for index in matches
            if name and str((rows[index - 1] + [""] * (layout["phones"][1] + 1))[layout["name"]]).strip() == name
        ]
        matches = named or matches
        if not matches:
            raise ValueError(f"{destination_slot} 的 {target.month}/{target.day} 分表中，{layout['label']} 列按号码找不到，已中止转移")
        if len(matches) > 1:
            # Prefer the candidate whose destination cell already contains an
            # attendance record; blank duplicate rows are placeholders.
            values_by_row = {
                candidate: str((rows[candidate - 1] + [""] * column_number)[column_number - 1]).strip()
                for candidate in matches
            }
            row, existing = _choose_attendance_row(matches, values_by_row, int(record.get("target_row") or matches[0]))
            log(f"transfer duplicate phone resolved id={submission_id} candidates={matches} chosen={row}")
        else:
            row = matches[0]
        cell = f"{column}{row}"
        current = str((rows[row - 1] + [""] * column_number)[column_number - 1]).strip()
        if current and current != attendance:
            old_minutes, new_minutes = attendance_minutes(current), attendance_minutes(attendance)
            comparable = old_minutes is not None and new_minutes is not None
            skip_reason = ""
            if comparable:
                if new_minutes > old_minutes:
                    force = True
                else:
                    skip_reason = f"当前 {new_minutes} 分钟不高于目标 {old_minutes} 分钟，保留目标记录"
            elif auto:
                skip_reason = f"无法识别分钟数，保留目标记录：{current}；新记录：{attendance}"
            if skip_reason:
                return update_submission(
                    submission_id,
                    attendance_transferred=False,
                    attendance_transfer_status="skipped",
                    attendance_transfer_error="",
                    attendance_transfer_skipped=True,
                    attendance_transfer_skip_reason=skip_reason,
                    attendance_transfer_date=target.isoformat(),
                    attendance_transfer_sheet=sheet["title"],
                    attendance_transfer_row=row,
                    attendance_transfer_range=f"{sheet['title']}!{cell}",
                )
        if current and current != attendance and not force:
            raise ValueError("目标记录已有不同内容")
        highlight = attendance_is_participation(attendance)
        # Always rewrite when value differs, or when we need the green highlight for >40 mins.
        if current != attendance or highlight:
            fields = "userEnteredValue"
            if highlight:
                fields += ",userEnteredFormat.backgroundColor"
            google_write(base + ":batchUpdate", {"requests": [{"updateCells": {
                "range": {
                    "sheetId": sheet["sheet_id"], "startRowIndex": row - 1,
                    "endRowIndex": row, "startColumnIndex": column_number - 1,
                    "endColumnIndex": column_number,
                },
                "rows": [{"values": [attendance_transfer_cell_value(attendance, highlight)]}],
                "fields": fields,
            }}]})
        return update_submission(
            submission_id,
            attendance_transferred=True,
            attendance_transfer_status="done",
            attendance_transfer_error="",
            attendance_transfer_attempts=0,
            attendance_transfer_skipped=False,
            attendance_transfer_abandoned=False,
            attendance_transfer_skip_reason="",
            attendance_transfer_date=target.isoformat(),
            attendance_transfer_sheet=sheet["title"],
            attendance_transfer_row=row,
            attendance_transfer_range=f"{sheet['title']}!{cell}",
            attendance_transferred_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            attendance_transfer_highlighted=bool(highlight),
        )
    except Exception as error:
        if record:
            update_submission(
                submission_id,
                attendance_transfer_status="conflict" if "目标记录已有不同内容" in str(error) else "failed",
                attendance_transfer_error=str(error)[:500],
            )
        raise
    finally:
        BACKFILL_LOCK.release()


def refresh_due_attendance(config: dict | None = None, now: datetime | None = None) -> None:
    with BACKFILL_LOCK:
        return _refresh_due_attendance_locked(config, now)


def _refresh_due_attendance_locked(config: dict | None = None, now: datetime | None = None) -> None:
    if _sheets_cooldown_remaining():
        return
    config = config or load_config()
    now = now or datetime.now()
    sheets: dict = {}
    for record in load_submissions():
        if not record.get("backfilled") or record.get("attendance_final_checked_at"):
            continue
        try:
            final_due = attendance_due_at(record)
            active = attendance_refresh_active(record, now)
        except (TypeError, ValueError):
            continue
        if not active:
            continue
        if now < final_due - timedelta(hours=2):
            continue
        final_check = now >= final_due
        if (
            final_check
            and record.get("wave_date")
            and not record.get("attendance_transferred")
        ):
            continue
        try:
            attempted = datetime.strptime(
                str(record.get("attendance_attempted_at") or ""), "%Y-%m-%d %H:%M:%S"
            )
            if now - attempted < timedelta(minutes=30) and not (
                final_check and attempted < final_due
            ):
                continue
        except ValueError:
            pass
        attempted_at = now.strftime("%Y-%m-%d %H:%M:%S")
        update_submission(record["id"], attendance_status="checking", attendance_attempted_at=attempted_at)
        try:
            result = read_attendance(record, config, None, sheets)
        except Exception as error:
            message = str(error)[:500]
            update_submission(
                record["id"], attendance_status="error", attendance_error=message,
            )
            log(f"attendance read failed id={record['id']}: {error}")
            send_admin_alert(config, "参加时长读取失败", error, f"attendance:{record['id']}", now)
            if _is_quota_error(error):
                break
            continue
        changes = {
            **result, "attendance_status": "done" if final_check else "monitoring",
            "attendance_error": "", "attendance_checked_at": attempted_at,
            "attendance_abandoned": False,
        }
        if final_check:
            changes["attendance_final_checked_at"] = attempted_at
        update_submission(record["id"], **changes)


def transfer_due_attendance(config: dict | None = None, now: datetime | None = None, *, only_slots: set[str] | None = None) -> dict:
    with BACKFILL_LOCK:
        return _transfer_due_attendance_locked(config, now, only_slots=only_slots)


def _transfer_due_attendance_locked(config: dict | None = None, now: datetime | None = None, *, only_slots: set[str] | None = None) -> dict:
    config, now = config or load_config(), now or datetime.now()
    if _sheets_cooldown_remaining() > 0:
        # 配额冷却中：整轮跳过，不记失败、不发汇总，等冷却过后再转。
        return {"due": 0, "transferred": 0, "failed": 0, "failed_items": [], "cooldown": True}
    source_sheets: dict = {}
    destination_sheets: dict = {}
    result = {"due": 0, "transferred": 0, "failed": 0, "failed_items": []}
    for record in load_submissions():
        if (
            (only_slots is not None and record.get("slot") not in only_slots)
            or not record.get("backfilled")
            or record.get("attendance_transfer_abandoned")
            or record.get("attendance_transferred")
            or record.get("attendance_transfer_skipped")
            or record.get("attendance_transfer_status") in {"done", "skipped"}
            or not record.get("wave_date")
        ):
            continue
        try:
            due_at = attendance_due_at(record)
            wave_date = date.fromisoformat(str(record["wave_date"]))
        except (TypeError, ValueError):
            continue
        # Automatic reads belong only to the current session window. Historical
        # records remain available through the manual refresh/transfer actions.
        if not attendance_refresh_active(record, now):
            continue
        if now < due_at:
            continue
        # Retry briefly inside the same session window without hammering Sheets.
        try:
            attempted = datetime.strptime(
                str(record.get("attendance_transfer_attempted_at") or ""),
                "%Y-%m-%d %H:%M:%S",
            )
            if now - attempted < timedelta(minutes=5):
                continue
        except ValueError:
            pass
        result["due"] += 1
        attempted_at = now.strftime("%Y-%m-%d %H:%M:%S")
        update_submission(
            record["id"],
            attendance_status="checking",
            attendance_transfer_status="checking",
            attendance_transfer_attempted_at=attempted_at,
        )
        try:
            latest = read_attendance(record, config, None, source_sheets)
            if not str(latest.get("attendance") or "").strip():
                # The participation record may not have been written yet.
                # Do NOT abandon, do NOT fail, do NOT send an admin alert.
                update_submission(
                    record["id"],
                    attendance_status="monitoring",
                    attendance_error="",
                    attendance_transfer_status="ignored",
                    attendance_transfer_error="",
                )
                log(f"auto attendance refresh ignored (empty) id={record['id']}")
                continue
            update_submission(
                record["id"], **latest,
                attendance_status="done", attendance_error="",
                attendance_checked_at=attempted_at,
                attendance_final_checked_at=attempted_at,
            )
        except Exception as error:
            if _LOCK_BUSY_HINT in str(error):
                # 锁被回填/编辑占着：静默等下轮，不记失败、不发汇总。
                update_submission(
                    record["id"],
                    attendance_status="monitoring",
                    attendance_transfer_status="",
                    attendance_transfer_error="",
                )
                log(f"auto attendance refresh deferred (locked) id={record['id']}")
                continue
            transient = _google_transient(error)
            attempts = int(record.get("attendance_transfer_attempts") or 0) + 1
            give_up = (not transient) or attempts >= MAX_AUTO_TRANSFER_ATTEMPTS
            note = str(error)[:500]
            if transient and attempts >= MAX_AUTO_TRANSFER_ATTEMPTS:
                note = f"自动重试{attempts}次仍失败，已暂停自动转移（可手动转移）：{error}"[:500]
            update_submission(
                record["id"],
                attendance_status="error",
                attendance_error=str(error)[:500],
                attendance_transfer_status="failed",
                attendance_transfer_error=note,
                attendance_transfer_attempts=attempts,
                **({} if not give_up else {
                    "attendance_transfer_abandoned": True,
                    "attendance_transfer_abandoned_at": attempted_at,
                }),
            )
            result["failed"] += 1
            result["failed_items"].append({
                "id": record.get("id"),
                "name": record.get("participant_name") or "",
                "phone": record.get("clean_phone") or record.get("phone") or "",
                "wave_date": str(record.get("wave_date") or ""),
                "stage": "refresh",
                "error": note[:300],
            })
            log(
                f"auto attendance refresh {'abandoned' if give_up else 'retry'} "
                f"id={record['id']}: {error}"
            )
            if _is_quota_error(error):
                # 熔断：本轮剩下的记录不动，等冷却过后下轮再转。
                log("auto attendance sweep stopped on quota error, rest deferred")
                break
            continue
        try:
            transferred = transfer_attendance(
                record["id"], wave_date.isoformat(), config=config,
                destination_cache=destination_sheets, auto=True,
            )
            if transferred.get("attendance_transfer_skipped"):
                result["skipped"] = result.get("skipped", 0) + 1
                log(f"auto attendance transfer skipped id={record['id']} target={wave_date}")
            else:
                result["transferred"] += 1
                log(f"auto attendance transfer ok id={record['id']} target={wave_date}")
        except Exception as error:
            if _LOCK_BUSY_HINT in str(error):
                # 锁被回填/编辑占着：静默等下轮，不记失败、不发汇总。
                update_submission(
                    record["id"],
                    attendance_transfer_status="",
                    attendance_transfer_error="",
                )
                log(f"auto attendance transfer deferred (locked) id={record['id']}")
                continue
            transient = _google_transient(error)
            attempts = int(record.get("attendance_transfer_attempts") or 0) + 1
            give_up = (not transient) or attempts >= MAX_AUTO_TRANSFER_ATTEMPTS
            note = str(error)[:500]
            if transient and attempts >= MAX_AUTO_TRANSFER_ATTEMPTS:
                note = f"自动重试{attempts}次仍失败，已暂停自动转移（可手动转移）：{error}"[:500]
            update_submission(
                record["id"],
                attendance_transfer_status="failed",
                attendance_transfer_error=note,
                attendance_transfer_attempts=attempts,
                **({} if not give_up else {
                    "attendance_transfer_abandoned": True,
                    "attendance_transfer_abandoned_at": attempted_at,
                }),
            )
            result["failed"] += 1
            result["failed_items"].append({
                "id": record.get("id"),
                "name": record.get("participant_name") or "",
                "phone": record.get("clean_phone") or record.get("phone") or "",
                "wave_date": str(record.get("wave_date") or ""),
                "stage": "transfer",
                "error": str(error)[:300],
            })
            log(
                f"auto attendance transfer {'abandoned' if give_up else 'retry'} "
                f"id={record['id']}: {error}"
            )
            if _is_quota_error(error):
                # 熔断：本轮剩下的记录不动，等冷却过后下轮再转。
                log("auto attendance sweep stopped on quota error, rest deferred")
                break
    return result


def bulk_backfill_submissions(submission_ids: list[str]) -> dict:
    wanted = {str(value) for value in submission_ids[:500] if str(value)}
    result = {"requested": len(wanted), "backfilled": 0, "skipped": 0, "failed": 0, "errors": []}
    for record in load_submissions():
        if record.get("id") not in wanted:
            continue
        try:
            before = bool(record.get("backfilled"))
            updated = run_submission_backfill(str(record["id"]))
            if before or updated.get("backfilled") and updated.get("backfill_status") == "done":
                result["skipped" if before else "backfilled"] += 1
        except Exception as error:
            result["failed"] += 1
            result["errors"].append({
                "id": record.get("id"),
                "name": record.get("participant_name") or record.get("id"),
                "error": str(error)[:300],
            })
    return result


def refresh_attendance_records(
    submission_ids: list[str], config: dict | None = None, now: datetime | None = None,
    all_time: bool = False, on_progress=None,
) -> dict:
    with BACKFILL_LOCK:
        return _refresh_attendance_records_locked(submission_ids, config, now, all_time, on_progress)


def _refresh_attendance_records_locked(
    submission_ids: list[str], config: dict | None = None, now: datetime | None = None,
    all_time: bool = False, on_progress=None,
) -> dict:
    wanted = list(dict.fromkeys(str(value) for value in submission_ids[:200] if str(value)))
    config, now = config or load_config(), now or datetime.now()
    today = now.date().isoformat()
    active_slot = manual_refresh_slot(now) if all_time else ""
    sheets: dict = {}
    result = {"requested": len(wanted), "updated": 0, "empty": 0, "failed": 0, "skipped": 0, "deferred": 0}
    records = {record.get("id"): record for record in load_submissions()}
    quota_error = ""

    def report(state, index, submission_id, **extra):
        if on_progress:
            on_progress({"state": state, "index": index, "total": len(wanted), "id": submission_id, **extra})

    for index, submission_id in enumerate(wanted, 1):
        record = records.get(submission_id)
        if not record or not record.get("backfilled") or (all_time and (
            str(record.get("submitted_at") or "")[:10] != today
            or str(record.get("slot") or "") != active_slot
        )):
            result["skipped"] += 1
            report("skipped", index, submission_id)
            continue
        paused = _sheets_cooldown_remaining()
        if quota_error or paused:
            result["deferred"] += 1
            report("deferred", index, submission_id, error=quota_error or f"Google Sheets 配额冷却中（还剩 {paused:.0f}s）")
            continue
        checked_at = now.strftime("%Y-%m-%d %H:%M:%S")
        report("checking", index, submission_id)
        update_submission(record["id"], attendance_status="checking", attendance_attempted_at=checked_at)
        try:
            attendance = read_attendance(record, config, None, sheets, preserve_manual=False)
            final_check = now >= attendance_due_at(record)
        except Exception as error:
            updated = update_submission(
                record["id"], attendance_status="error", attendance_error=str(error)[:500],
            )
            quota_error = str(error)[:500] if _is_quota_error(error) else ""
            state = "deferred" if quota_error else "error"
            result["deferred" if quota_error else "failed"] += 1
            report(state, index, submission_id, submission=updated, error=str(error)[:500])
            continue
        changes = {
            **attendance, "attendance_status": "done" if final_check else "monitoring",
            "attendance_error": "", "attendance_checked_at": checked_at,
            "attendance_final_checked_at": checked_at if final_check else "",
            "attendance_abandoned": False,
            "attendance_manual_override": False,
            "attendance_manual_value": "",
            "attendance_manual_at": "",
            "attendance_report_verified_at": "",
        }
        updated = update_submission(record["id"], **changes)
        result["updated"] += 1
        empty = str(attendance.get("attendance") or "").strip() in {"", "/"}
        if empty:
            result["empty"] += 1
        report("empty" if empty else "updated", index, submission_id, submission=updated)
    return result


def attendance_is_participation(value: object, profile: dict | None = None) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    rules = attendance_rules(profile)
    if _contains_any_keyword(text, rules["offline_keywords"]) or _contains_any_keyword(text, rules["absent_keywords"]):
        return False
    if _contains_any_keyword(text, rules["online_keywords"]):
        return True
    folded = text.casefold()
    if any(prefix and folded.startswith(prefix.casefold()) for prefix in rules["pass_prefixes"]):
        return True
    pass_minutes = rules["pass_minutes"]
    minutes = re.search(r"(\d+)\s*(?:mins?|分钟)", text, re.I)
    if minutes:
        return int(minutes.group(1)) > pass_minutes
    duration = re.fullmatch(r"(\d+):(\d+)(?::\d+)?", text)
    return bool(duration and int(duration.group(1)) * 60 + int(duration.group(2)) > pass_minutes)


def ranking_report(records: list[dict], title: str, config: dict | None = None) -> str:
    profile = load_terminology()
    labels = terms_for(config, profile)
    options = profile["presentation"]
    registered, attended = labels["report_registered"], labels["report_attended"]
    people: dict[str, dict] = {}
    for record in records:
        key = str(record.get("user_id") or record.get("name") or "inconnu")
        person = people.setdefault(key, {
            "name": display_text(str(record.get("name") or record.get("username") or bot_text(config, "Inconnu", '未知')), options),
            "invite": 0,
            "attended": 0,
            "pending": 0,
        })
        person["invite"] += 1
        pending = bool(record.get("_report_attendance_pending"))
        person["pending"] += pending
        person["attended"] += not pending and attendance_is_participation(record.get("attendance"), profile)
    ranked = sorted(
        people.values(),
        key=lambda item: (-item["invite"], -item["attended"], item["name"].casefold()),
    )
    medals = ("🥇", "🥈", "🥉")
    lines = [
        f"{index}. {medals[index - 1] + ' ' if index <= 3 else ''}{item['name']}"
        f" — {registered} {item['invite']} · {attended} {item['attended']}"
        + pending_report_label(labels, item["pending"])
        for index, item in enumerate(ranked, start=1)
    ]
    return "\n".join([
        title,
        "",
        *(lines or [labels["report_empty"]]),
        "",
        f"{labels['report_total']} : {registered} {len(records)} · "
        f"{attended} {sum(person['attended'] for person in ranked)}"
        + pending_report_label(labels, sum(person["pending"] for person in ranked)),
    ])


def pending_report_label(labels: dict, count: int) -> str:
    return f" · {labels['report_pending']} {count}" if count else ""


def submission_day(record: dict) -> date | None:
    invitation_date = record.get("invitation_date") if record.get("slot") == "21h30" else None
    for value in (invitation_date, str(record.get("submitted_at") or "")[:10]):
        if value:
            try:
                return date.fromisoformat(value)
            except ValueError:
                continue
    return None


def attendance_duration(value: object, config: dict | None = None, profile: dict | None = None) -> str:
    profile = profile or load_terminology()
    labels = terms_for(config, profile)
    text = str(value or "").strip()
    minutes = attendance_minutes(text)
    if minutes == 0:
        return labels["attendance_none"]
    if minutes is not None:
        return bot_text(config, f"{minutes} min", f"{minutes} 分钟")
    if profile["presentation"]["show_source_details"]:
        return text
    return labels["attendance_present" if attendance_is_participation(text) else "attendance_unknown"]


def equipe_title_suffix(equipe: object, config: dict | None, profile: dict, show_team: bool = False) -> str:
    label = group_label(equipe, config, profile) if profile["presentation"]["show_group_labels"] else ""
    if show_team and not label:
        label = TERMINOLOGY_DEFAULTS["group_aliases"].get(str(equipe or ""))
        label = label or bot_text(config, "Sans groupe attribué", "未分组")
    return f" — {label}" if label else ""


def session_report(
    records: list[dict], slot: str, report_date: date, equipe: object = None,
    config: dict | None = None, show_team: bool = False,
) -> str:
    profile = load_terminology()
    options = profile["presentation"]
    labels = terms_for(config, profile)
    people: dict[str, dict] = {}
    for record in sorted(records, key=lambda item: str(item.get("submitted_at") or "")):
        key = str(record.get("user_id") or record.get("name") or "inconnu")
        person = people.setdefault(key, {
            "name": str(record.get("name") or bot_text(config, "Inconnu", '未知')),
            "username": str(record.get("username") or "").lstrip("@"),
            "records": [],
        })
        person["records"].append(record)
    activity = labels["activity"]
    group = equipe_title_suffix(equipe, config, profile, show_team)
    lines = [f"📋 {labels['session_report']} — {activity} · {slot}{group} — {report_date:%d/%m}"]
    for person in people.values():
        items = person["records"]
        pending = sum(bool(item.get("_report_attendance_pending")) for item in items)
        attended = sum(not item.get("_report_attendance_pending")
                       and attendance_is_participation(item.get("attendance")) for item in items)
        user_label = display_text(person["username"], options)
        mention = f"@{user_label} " if user_label == person["username"] and user_label else ""
        filer = display_text(person["name"], options)
        lines.extend([
            "",
            f"{mention}{filer} — {activity} · {slot}",
            f"{labels['report_registered']} : {len(items)} · {labels['report_attended']} : {attended}"
            + pending_report_label(labels, pending),
            f"{labels['report_details']} :",
        ])
        for index, item in enumerate(items, start=1):
            name = display_text(str(item.get("participant_name") or bot_text(config, "Sans nom", "未填写姓名")), options)
            duration = (labels["report_pending"] if item.get("_report_attendance_pending")
                        else attendance_duration(item.get("attendance"), config, profile))
            lines.append(f"{index}. {name} — {duration}")
    return "\n".join(lines)


def daily_report_title(report_date: date, equipe: object = None, config: dict | None = None, show_team: bool = False) -> str:
    profile = load_terminology()
    title = terms_for(config, profile)["daily_report"]
    return f"📊 {title}{equipe_title_suffix(equipe, config, profile, show_team)} — {report_date:%d/%m}"


def weekly_report_title(
    week_start: date, week_end: date, equipe: object = None, config: dict | None = None, show_team: bool = False,
) -> str:
    profile = load_terminology()
    title = terms_for(config, profile)["weekly_report"]
    return f"📊 {title}{equipe_title_suffix(equipe, config, profile, show_team)} — {week_start:%d/%m}–{week_end:%d/%m}"


def report_routes(config: dict) -> dict[tuple[str, str], set[str]]:
    routes = {}
    for slot in config["slots"]:
        for channel, chats in slot_delivery_targets(config, slot).items():
            for chat in chats:
                if is_group_chat(chat):
                    routes.setdefault((channel, chat), set()).add(slot)
    return routes


def report_periods(records: list[dict], kind: str, slot: str) -> dict[date, list[dict]]:
    periods: dict[date, list[dict]] = {}
    for record in records:
        day = submission_day(record)
        if day is None or (kind == "session" and record.get("slot") != slot):
            continue
        end = day + timedelta(days=6 - day.weekday()) if kind == "weekly" else day
        periods.setdefault(end, []).append(record)
    return periods


def report_teams(records: list[dict]) -> dict[str, list[dict]]:
    teams: dict[str, list[dict]] = {}
    for record in records:
        team = str(record.get("equipe") or "").strip()
        teams.setdefault(team, []).append(record)
    return teams


def report_key(channel: str, chat_id: str, kind: str, slot: str, end: date, team: str) -> str:
    return f"report:sent:{channel}:{chat_id}:{kind}:{slot}:{end.isoformat()}:{team}"


def unsent_report_rows(records: list[dict], receipt: dict) -> list[dict]:
    if "sent_ids" not in receipt:
        return records
    sent_ids = set(receipt["sent_ids"])
    return [record for record in records if record.get("id") and record["id"] not in sent_ids]


def format_group_report(config: dict, kind: str, slot: str, end: date, team: str,
                        rows: list[dict], show_team: bool, supplement: bool) -> str:
    if kind == "session":
        text = session_report(rows, slot, end, team, config, show_team)
    else:
        title = (daily_report_title(end, team, config, show_team) if kind == "daily"
                 else weekly_report_title(end - timedelta(days=6), end, team, config, show_team))
        text = ranking_report(rows, title, config)
    if supplement:
        return bot_text(config, "➕ Complément au rapport", "➕ 报告补充") + "\n" + text
    return text


def send_group_report(config: dict, channel: str, chat_id: str, text: str, label: str, *, key: str) -> int | None:
    if channel == "telegram":
        return send_telegram(config, text, chat_id)
    account = str(whatsapp_bridge_status().get("account_jid") or "")
    if not account:
        raise RuntimeError("WhatsApp 尚未连接")
    message_id = "3EB0" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:18].upper()
    whatsapp_send_text(chat_id, text, slot=label, account=account, message_id=message_id)
    return None


class ReportDeliveryUncertain(RuntimeError):
    pass


def telegram_report_parts(text: str) -> list[str]:
    # Leave space for the part number and count emoji as two UTF-16 units.
    limit = 3900
    parts = []
    while len(text.encode("utf-16-le")) // 2 > limit:
        units = 0
        for end, char in enumerate(text):
            units += 2 if ord(char) > 0xFFFF else 1
            if units > limit:
                break
        line_end = text.rfind("\n", 0, end + 1)
        if line_end > 0:
            parts.append(text[:line_end])
            text = text[line_end + 1:]
        else:
            parts.append(text[:end])
            text = text[end:]
    parts.append(text)
    if len(parts) == 1:
        return parts
    return [f"[{index}/{len(parts)}] {part}" for index, part in enumerate(parts, 1)]


def save_telegram_report_progress(key: str, receipt: dict, batch: dict) -> dict:
    updated = {**receipt, "telegram_batch": batch}
    if batch["next_part"] == len(batch["parts"]):
        updated = {"sent_ids": [*receipt.get("sent_ids", []), *batch["row_ids"]]}
    save_task_runs({key: updated})
    return updated


def send_telegram_report(config: dict, chat_id: str, label: str, key: str, receipt: dict, batch: dict) -> int:
    if batch.get("in_flight"):
        raise ReportDeliveryUncertain("Telegram 报告有分段待核对，请在手动报告中查看")
    while batch["next_part"] < len(batch["parts"]):
        index = batch["next_part"]
        part = batch["parts"][index]
        batch["in_flight"] = secrets.token_hex(12)
        receipt = save_telegram_report_progress(key, receipt, batch)
        try:
            message_id = send_group_report(config, "telegram", chat_id, part, label, key=key)
            if not message_id:
                raise RuntimeError("Telegram 未返回消息编号")
            batch.update(next_part=index + 1, in_flight="")
            receipt = save_telegram_report_progress(key, receipt, batch)
        except TelegramRejected as error:
            batch["in_flight"] = ""
            save_telegram_report_progress(key, receipt, batch)
            record_send("telegram", chat_id, part, label, "failed", error=str(error))
            raise
        except Exception as error:
            detail = f"报告第 {index + 1}/{len(batch['parts'])} 段待核对。请在设置页打开对应日期的手动报告核对。"
            record_send("telegram", chat_id, part, label, "uncertain", error=detail)
            raise ReportDeliveryUncertain(detail) from error
        record_send("telegram", chat_id, part, label, "sent", str(message_id))
    return batch["record_count"]


def resolve_telegram_report(attempt_id: str, received: bool) -> None:
    if not re.fullmatch(r"[a-f0-9]{24}", attempt_id) or not isinstance(received, bool):
        raise ValueError("请选择待核对的报告和核对结果")
    with REPORT_LOCK:
        for key, receipt in load_task_runs().items():
            if not key.startswith("report:sent:telegram:"):
                continue
            batch = (receipt or {}).get("telegram_batch") or {}
            if batch.get("in_flight") != attempt_id:
                continue
            batch["in_flight"] = ""
            if received:
                batch["next_part"] += 1
            receipt.pop("retry", None)
            save_telegram_report_progress(key, receipt, batch)
            return
    raise ValueError("这段报告已处理，请重新读取报告")


def deliver_report(config: dict, channel: str, chat_id: str, kind: str, slot: str, end: date,
                   team: str, rows: list[dict], show_team: bool, key: str, receipt: dict,
                   now: datetime, *, allow_pending: bool = False) -> int:
    label = slot or kind
    batch = receipt.get("telegram_batch")
    if batch:
        if not set(batch["row_ids"]).issubset({record.get("id") for record in rows}):
            raise RuntimeError("待发送报告中的记录归属已变更，请核对已发分段")
        return send_telegram_report(config, chat_id, label, key, receipt, batch)
    rows = [dict(record) for record in rows]
    refresh_report_attendance(rows, config, now, allow_pending=allow_pending)
    if (set(report_teams(rows)) != {team} or report_periods(rows, kind, slot) != {end: rows}
            or any(str(record.get("chat_id")) != chat_id for record in rows)):
        raise RuntimeError("报告中的记录归属已变更，请重试")
    sent_ids = receipt.get("sent_ids", [])
    text = format_group_report(config, kind, slot, end, team, rows, show_team, "sent_ids" in receipt)
    row_ids = [record["id"] for record in rows if record.get("id")]
    if channel == "telegram":
        batch = {"parts": telegram_report_parts(text), "next_part": 0, "row_ids": row_ids, "record_count": len(rows)}
        return send_telegram_report(config, chat_id, label, key, receipt, batch)
    send_group_report(config, channel, chat_id, text, label, key=f"{key}:{len(sent_ids)}")
    updated = {"sent_ids": [*sent_ids, *row_ids]}
    save_task_runs({key: updated})
    return len(rows)


def send_manual_report(
    kind: str, slot: str = "", report_date: str = "", config: dict | None = None,
    now: datetime | None = None, *, preview: bool = False,
) -> dict:
    if kind not in {"session", "daily", "weekly"}:
        raise ValueError("报告类型无效")
    if kind == "session" and slot not in {"13h", "18h", "21h30"}:
        raise ValueError("请先选择 13h、18h 或 21h30 时段")
    slot = slot if kind == "session" else ""
    config, now = config or load_config(), now or datetime.now()
    selected_date = date.fromisoformat(report_date) if report_date else now.date()
    end = selected_date + timedelta(days=6 - selected_date.weekday()) if kind == "weekly" else selected_date
    sent = records_sent = already_sent = newly_uncertain = 0
    failures = []
    previews = []
    uncertain = []
    options = load_terminology()["presentation"]
    with REPORT_LOCK:
        runs = load_task_runs()
        records = load_submissions()
        for (channel, chat_id), slots in report_routes(config).items():
            routed = [record for record in records if str(record.get("chat_id")) == chat_id and record.get("slot") in slots]
            teams = report_teams(report_periods(routed, kind, slot).get(end, []))
            show_team = len(teams) > 1 or len(teams_for_chat(config, chat_id)) > 1
            destination = f"{DELIVERY_CHANNEL_NAMES[channel]} · {report_destination(chat_id, options)}"
            for team, selected in teams.items():
                key = report_key(channel, chat_id, kind, slot, end, team)
                receipt = runs.get(key) or {}
                batch = receipt.get("telegram_batch") or {}
                if batch.get("in_flight"):
                    index = batch["next_part"]
                    uncertain.append({"id": batch["in_flight"], "text": batch["parts"][index],
                                      "destination": destination + equipe_title_suffix(team, config, load_terminology(), show_team),
                                      "part": index + 1, "parts": len(batch["parts"])})
                    continue
                rows = unsent_report_rows(selected, receipt)
                if not rows:
                    already_sent += 1
                    continue
                if preview:
                    if batch:
                        text = "\n\n".join(batch["parts"][batch["next_part"]:])
                    else:
                        text = format_group_report(config, kind, slot, end, team, rows, show_team, "sent_ids" in receipt)
                        if channel == "telegram":
                            text = "\n\n".join(telegram_report_parts(text))
                    previews.append({"destination": destination, "text": text})
                    continue
                try:
                    records_sent += deliver_report(config, channel, chat_id, kind, slot, end, team, rows,
                                                   show_team, key, receipt, now)
                except ReportDeliveryUncertain:
                    newly_uncertain += 1
                    continue
                except Exception as error:
                    failures.append(f"{destination}{equipe_title_suffix(team, config, load_terminology(), show_team)} {error}")
                    continue
                sent += 1
    if preview:
        return {"previews": previews, "already_sent_count": already_sent, "uncertain": uncertain}
    if not sent and not already_sent and not uncertain and not newly_uncertain:
        raise ValueError("；".join(failures) or "所选日期和时段没有可发送的群组记录")
    return {"group_count": sent, "record_count": records_sent, "already_sent_count": already_sent,
            "uncertain_count": len(uncertain) + newly_uncertain, "failures": failures}


def latest_daily_run_date(clock: str, now: datetime) -> date:
    due = datetime.combine(now.date(), datetime.strptime(clock, "%H:%M").time())
    return now.date() if now >= due else now.date() - timedelta(days=1)


def session_start_clock(slot: str) -> str:
    starts = {"13h": "13:00", "18h": "18:00", "21h30": "21:30"}
    if slot not in starts:
        raise ValueError(f"未知时段：{slot}")
    return starts[slot]


def default_session_report_clock(slot: str) -> str:
    """Legacy default = session start + 3 hours."""
    start = datetime.strptime(session_start_clock(slot), "%H:%M")
    return (start + timedelta(hours=3)).strftime("%H:%M")


def session_report_clock(config: dict | None, slot: str) -> str:
    key = {
        "13h": "session_report_time_13h",
        "18h": "session_report_time_18h",
        "21h30": "session_report_time_21h30",
    }.get(slot)
    raw = str((config or {}).get(key) or "").strip() if key else ""
    if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", raw):
        return raw
    return default_session_report_clock(slot)


def session_report_due_at(slot: str, session_day: date, due_clock: str) -> datetime:
    """When the session report for session_day becomes sendable."""
    start_t = datetime.strptime(session_start_clock(slot), "%H:%M").time()
    due_t = datetime.strptime(due_clock, "%H:%M").time()
    due = datetime.combine(session_day, due_t)
    # If the configured clock is not after session start (e.g. 00:30 for 21h30),
    # the report is due the next calendar day.
    if due_t <= start_t:
        due += timedelta(days=1)
    return due


def latest_report_date(slot: str, now: datetime, config: dict | None = None) -> date:
    due_clock = session_report_clock(config, slot)
    target = now.date()
    # Walk back until the due time for that session day is not in the future.
    while session_report_due_at(slot, target, due_clock) > now:
        target -= timedelta(days=1)
    return target


def latest_week_end(now: datetime, clock: str = "00:40") -> date:
    week_end = now.date() - timedelta(days=(now.weekday() + 1) % 7)
    if datetime.combine(week_end + timedelta(days=1), datetime.strptime(clock, "%H:%M").time()) > now:
        week_end -= timedelta(days=7)
    return week_end


def refresh_report_attendance(records: list[dict], config: dict, now: datetime, *, allow_pending: bool = False) -> None:
    with BACKFILL_LOCK:
        current = {str(record.get("id")): record for record in load_submissions()}
        for record in records:
            latest = current.get(str(record.get("id")))
            if latest is None:
                raise RuntimeError("发送已取消：报告中的填写记录已删除，请重新生成报告")
            latest = dict(latest)
            record.clear()
            record.update(latest)
        return _refresh_report_attendance_locked(records, config, now, allow_pending=allow_pending)


def _refresh_report_attendance_locked(records: list[dict], config: dict, now: datetime, *, allow_pending: bool = False) -> None:
    checked_at = now.strftime("%Y-%m-%d %H:%M:%S")
    sheets: dict = {}
    failed = 0
    failed_records: list[str] = []
    for record in records:
        if not record.get("backfilled"):
            record["_report_attendance_pending"] = True
            failed += 1
            failed_records.append(str(record.get("participant_name") or record.get("id") or "未知记录"))
            log(f"final attendance read skipped id={record.get('id')}: 记录尚未回填")
            continue
        record["attendance_report_verified_at"] = ""
        update_submission(record["id"], attendance_report_verified_at="")
        try:
            result = read_attendance(record, config, None, sheets)
            final_check = now >= attendance_due_at(record)
        except Exception as error:
            if _is_quota_error(error):
                raise RuntimeError(f"发送已暂缓：{error}；稍后自动重试") from error
            record["_report_attendance_pending"] = True
            failed += 1
            failed_records.append(str(record.get("participant_name") or record.get("id") or "未知记录"))
            log(f"final attendance read failed id={record.get('id')}: {error}")
            update_submission(record["id"], attendance_error=str(error))
            try:
                send_admin_alert(
                    config, "报告前时间记录复查失败", error,
                    f"attendance-final:{record.get('id')}", now,
                )
            except Exception as alert_error:
                log(f"final attendance alert failed: {alert_error}")
            continue
        changes = {
            **result, "attendance_status": "done" if final_check else "monitoring",
            "attendance_error": "", "attendance_checked_at": checked_at,
            "attendance_final_checked_at": checked_at if final_check else "",
            "attendance_report_verified_at": checked_at,
            "attendance_abandoned": False,
        }
        updated = update_submission(record["id"], **changes)
        if updated is None:
            failed += 1
            failed_records.append(str(record.get("participant_name") or record.get("id") or "未知记录"))
            log(f"final attendance read cancelled id={record.get('id')}: 填写记录已删除")
            continue
        updated = dict(updated)
        record.clear()
        record.update(updated)
    if failed and not allow_pending:
        names = "、".join(failed_records[:8])
        suffix = f"（{names}{' 等' if len(failed_records) > 8 else ''}）" if names else ""
        raise RuntimeError(
            f"发送已取消：{failed} 条时间记录尚未确认{suffix}，请点击对应记录的“刷新”后重试"
        )


def send_due_reports(config: dict, now: datetime | None = None) -> None:
    if _sheets_cooldown_remaining():
        return
    now = now or datetime.now()
    windows = [
        ("session", slot, latest_report_date(slot, now, config))
        for slot in ("13h", "18h", "21h30")
    ] + [
        ("daily", "", latest_daily_run_date(config.get("daily_report_time", "00:00"), now) - timedelta(days=1)),
        ("weekly", "", latest_week_end(now, config.get("weekly_report_time", "00:40"))),
    ]
    with REPORT_LOCK:
        records = load_submissions()
        runs = load_task_runs()
        for (channel, chat_id), slots in report_routes(config).items():
            routed = [record for record in records if str(record.get("chat_id")) == chat_id and record.get("slot") in slots]
            for kind, slot, latest in windows:
                if slot and slot not in slots:
                    continue
                legacy_key = f"{kind}:{chat_id}" + (f":{slot}" if slot else "")
                legacy_retry = runs.get(f"retry:{legacy_key}") or {}
                baseline_key = f"report:baseline:{channel}:{legacy_key}"
                baseline = runs.get(baseline_key)
                if baseline is None:
                    # On upgrade resume from the old checkpoint. A new route starts with the latest due report.
                    previous = latest - timedelta(days=7 if kind == "weekly" else 1)
                    baseline = runs.get(legacy_key) or previous.isoformat()
                    save_task_runs({baseline_key: baseline})
                for end, selected in sorted(report_periods(routed, kind, slot).items()):
                    if end > latest:
                        continue
                    target = end.isoformat()
                    retrying_legacy = legacy_retry.get("target") == target
                    teams = report_teams(selected)
                    show_team = len(teams) > 1 or len(teams_for_chat(config, chat_id)) > 1
                    for team, team_records in teams.items():
                        key = report_key(channel, chat_id, kind, slot, end, team)
                        receipt = runs.get(key) or {}
                        if target <= baseline and not retrying_legacy and not receipt:
                            continue
                        if (receipt.get("telegram_batch") or {}).get("in_flight"):
                            continue
                        retry = receipt.get("retry") or (legacy_retry if retrying_legacy and not receipt else {})
                        if time.time() < float(retry.get("next_retry_at") or 0):
                            continue
                        rows = unsent_report_rows(team_records, receipt)
                        if not rows:
                            continue
                        try:
                            deliver_report(config, channel, chat_id, kind, slot, end, team, rows,
                                           show_team, key, receipt, now, allow_pending=True)
                        except Exception as error:
                            if not isinstance(error, ReportDeliveryUncertain):
                                current = load_task_runs().get(key) or {}
                                retry = {"attempts": retry.get("attempts", 0)}
                                _delivery_retry_later(retry)
                                save_task_runs({key: {**current, "retry": retry}})
                            log(f"automatic report pending key={key}: {error}")
                            try:
                                send_admin_alert(config, "自动报告发送失败", error, key, now)
                            except Exception as alert_error:
                                log(f"automatic report alert failed key={key}: {alert_error}")
                            if _is_quota_error(error):
                                return


def scan_one_sheet(
    sheet_url: str, marker: str, days: int, force_new: bool | None = None,
    target_date: date | None = None, link_limit: int = DEFAULT_CALL_LINK_COUNT,
) -> list[dict]:
    if not marker:
        raise ValueError("H/L 列查找文字不能为空")
    sheet_id = spreadsheet_id(sheet_url)
    base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"
    metadata = google_get(base + "?fields=sheets.properties.title")
    titles = [item["properties"]["title"] for item in metadata.get("sheets", [])]
    selected = scan_date_tabs(titles, 1 if target_date is not None else days, target_date)
    results = []
    if not selected:
        return results
    # Current format: L 列找群链接 + O 列按「1-WSP通话链接 / 2-WSP通话链接」备注取链接.
    range_specs = [
        part
        for title in (value.replace("'", "''") for _, value in selected)
        for part in (f"'{title}'!L:L", f"'{title}'!O:O")
    ]
    ranges = "&".join(
        "ranges=" + urllib.parse.quote(value, safe="") for value in range_specs
    )
    fields = urllib.parse.quote(
        "sheets(properties.title,data(startRow,startColumn,rowData(values(formattedValue,note,hyperlink,textFormatRuns(format(link(uri)))))))",
        safe=",()",
    )
    data = google_get(f"{base}?includeGridData=true&{ranges}&fields={fields}")
    grids_by_title = {
        str(sheet.get("properties", {}).get("title") or ""): sheet.get("data") or []
        for sheet in data.get("sheets") or []
    }
    for day, title in selected:
        grids = grids_by_title.get(title, [])
        marker_grid, note_grid = _scan_grids(grids)
        start_row = int(marker_grid.get("startRow") or 0)
        fixed_links = _note_links(note_grid, link_limit)
        for offset, row in enumerate(marker_grid.get("rowData") or []):
            cells = row.get("values") or []
            marker_value = str((cells[0] if cells else {}).get("formattedValue") or "")
            if marker.casefold() not in marker_value.casefold():
                continue
            results.append({
                "sheet": title, "row": start_row + offset + 1,
                "_date": day.isoformat(),
                "marker": marker_value,
                "marker_links": _group_links(cells[0] if cells else {}),
                "links": list(dict.fromkeys(fixed_links)),
                "new_format": True,
            })
            break
        else:
            # New format: no marker cell found in L column, fall back to the first
            # L-column cell that already carries a WhatsApp group link.
            for offset, row in enumerate(marker_grid.get("rowData") or []):
                cells = row.get("values") or []
                links = _group_links(cells[0] if cells else {})
                if not links:
                    continue
                results.append({
                    "sheet": title, "row": start_row + offset + 1,
                    "_date": day.isoformat(),
                    "marker": str((cells[0] if cells else {}).get("formattedValue") or ""),
                    "marker_links": links,
                    "links": list(dict.fromkeys(fixed_links)),
                    "new_format": True,
                })
                break
    return [item for item in results if item["marker_links"] or any(item["links"])]


def _scan_grids(grids: list) -> tuple[dict, dict]:
    marker_grid = next((g for g in grids if int(g.get("startColumn") or 0) == 11), {})
    note_grid = next((g for g in grids if int(g.get("startColumn") or 0) == 14), {})
    return marker_grid, note_grid


def _note_links(note_grid: dict, limit: int = DEFAULT_CALL_LINK_COUNT) -> list[str]:
    """Call links from O:O, ordered by the numeric WSP label.

    The text after ``1-WSP`` is not stable (链接、通话链接, etc.), so only
    the numeric prefix is significant. Empty notes are skipped naturally.
    """
    labeled = []
    for row in note_grid.get("rowData") or []:
        for cell in (row.get("values") or []):
            label = str(cell.get("formattedValue") or "").strip()
            match = re.match(r"^(\d+)\s*[-－]?\s*WSP(?![A-Za-z0-9_])", label, flags=re.I)
            if not match:
                continue
            links = cell_links(cell) + extract_links(str(cell.get("note") or ""))
            labeled.append((int(match.group(1)), links))
    labeled.sort(key=lambda item: item[0])
    result = []
    for _number, links in labeled:
        result.extend(links)
    return [link for _index, link in seance_call_links(result, limit)]




def scan_sheet(
    config: dict | None = None, only_slots: set[str] | None = None,
    target_date: date | None = None, *, chat_id: str = "", errors: dict | None = None, workbook: str = "",
    source_workbooks: list[str] | None = None, equipe: str = "", allow_empty_team_preview: bool = False,
) -> list[dict]:
    config = config or load_config()
    all_results = []
    cached = {}
    for label in ("13h", "18h", "21h30"):
        if only_slots and label not in only_slots:
            continue
        chats = [chat_id]
        group_sheets = slot_uses_group_sheets(label)
        if group_sheets and not chat_id and not (workbook or source_workbooks):
            chats = [chat for ids in slot_delivery_targets(config, label).values() for chat in ids] or [""]
        sources = {}
        for chat in chats:
            for url in ([workbook] if workbook else source_workbooks or slot_sheet_urls(config, label, equipe, chat_id=chat)):
                sources.setdefault(spreadsheet_id(url), url)
        if not sources and only_slots and not (label == "21h30" and allow_empty_team_preview):
            raise ValueError(f"{label} 请先填写{'收件人或分组的专用' if group_sheets else '共享'} Google 表格链接")
        by_date = {}
        for sheet_id, url in sources.items():
            try:
                if sheet_id not in cached:
                    cached[sheet_id] = scan_one_sheet(
                        url, config["marker"], config["days"], True, target_date, call_link_count(config),
                    )
            except Exception as error:
                if not group_sheets or errors is None:
                    raise
                errors[sheet_id] = str(error)[:250]
                continue
            for item in cached[sheet_id]:
                key = (sheet_id, item["_date"]) if group_sheets else item["_date"]
                current = by_date.get(key)
                score = len(item["marker_links"]) + sum(bool(link) for link in item["links"])
                if not current or score > len(current["marker_links"]) + sum(bool(link) for link in current["links"]):
                    by_date[key] = {**item, "slot": label, "workbook": sheet_id}
        all_results.extend(sorted(by_date.values(), key=lambda item: item["_date"], reverse=True))
    return all_results


def seance_label(day_index: int, config: dict | None = None) -> str:
    n = max(1, int(day_index))
    return f"{terms_for(config)['session']} {n}"


def preview_text(results: list[dict], *, empty_hint: str = "", config: dict | None = None) -> str:
    """One plain text block, ordered by date: today first = 1ere seance."""
    if not results:
        return empty_hint or "没有找到可发送的内容"

    today = date.today()
    # newest day first (today -> 1ere seance)
    ordered = sorted(
        results,
        key=lambda item: str(item.get("_date") or ""),
        reverse=True,
    )
    lines: list[str] = []
    profile = load_terminology()
    labels = terms_for(config, profile)
    for item in ordered:
        raw_date = str(item.get("_date") or "")
        try:
            item_date = date.fromisoformat(raw_date)
            day_index = (today - item_date).days + 1
        except ValueError:
            continue
        if not 1 <= day_index <= int((config or {}).get("days") or 8):
            continue
        header = f"{labels['session']} {day_index} ({item_date:%m/%d})"
        lines.append(header + published_sheet_suffix(item, config, profile))
        lines.extend(activity_link_lines(item, labels, config))
        lines.append("")
    return "\n".join(lines).strip()


def slot_link_messages(config: dict, slot: str, items: list[dict], equipe: str = "") -> list[str]:
    activity = terms_for(config)["activity"]
    title = f"{activity} · {invitation_title(config, slot, equipe)}\n"
    return [title + text for item in items if (text := preview_text([item], config=config))]


def scoped_sheet_items(slot: str, items: list[dict], workbooks: tuple[str, ...], errors: dict) -> tuple[list[dict], str]:
    if not workbooks:
        return [], "请先填写专用表格链接。"
    if any(workbook in errors for workbook in workbooks):
        return [], "表格读取失败，请检查各链接和读取权限。"
    matching = [item for item in items if item["workbook"] in workbooks]
    if slot == "21h30" and len({item["_date"] for item in matching}) != len(matching):
        return [], "该队多张表含有同一天的场次，请核对日期分表后再发送。"
    return matching, ""


def slot_scan_messages(config: dict, slot: str, items: list[dict], targets: dict[str, list[str]],
                       errors: dict | None = None) -> dict[str, list[str]]:
    messages = {}
    for key, (chat, team) in slot_delivery_scopes(config, slot, targets).items():
        matching = items
        if slot_uses_group_sheets(slot):
            workbooks = tuple(workbook_ids(slot_sheet_urls(config, slot, team, chat_id=chat)))
            matching, _ = scoped_sheet_items(slot, items, workbooks, errors or {})
        messages[key] = slot_link_messages(config, slot, matching, team)
    return messages


def team_delivery_previews(config: dict, items: list[dict], targets: dict, errors: dict, profile: dict) -> list[dict]:
    slot = "21h30"
    scopes = slot_delivery_scopes(config, slot, targets)
    outgoing = slot_scan_messages(config, slot, items, targets, errors)
    wa_labels = terms_for({"bot_language": "fr"}, profile)
    tg_config = {**config, "bot_language": config.get("_group_language", bot_language(config))}
    tg_labels = terms_for(tg_config, profile)
    results = []
    for channel, chats in targets.items():
        for key, (chat, team) in scopes.items():
            if chat not in chats:
                continue
            urls = slot_sheet_urls(config, slot, team, chat_id=chat)
            messages = outgoing[key]
            if not urls:
                if channel == "whatsapp" and isinstance(config.get("whatsapp_recipients"), list) and not teams_for_chat(config, chat):
                    group_name = terms_for({"bot_language": "zh"}, profile)["group"]
                    text = (f"缺少{group_name}归属。请在 21h30 关联群组或在 WhatsApp 的群组列表设置{group_name}。"
                            if is_group_chat(chat) else f"缺少{group_name}归属。请在「统一收件人」为此联系人选择 21h30 {group_name}。")
                else:
                    text = "缺少专用 Google 表格链接。"
            elif not messages:
                workbooks = tuple(workbook_ids(urls))
                _, warning = scoped_sheet_items(slot, items, workbooks, errors)
                detail = next((errors[workbook] for workbook in workbooks if workbook in errors), "")
                text = (detail if profile["presentation"]["show_source_details"] and detail else warning
                        or "表格里没有可发送的场次。")
            else:
                blocks = list(messages)
                if is_group_chat(chat):
                    if channel == "whatsapp":
                        blocks.append(whatsapp_followup_prompt(slot, team, profile) + "\n"
                                      + f"{wa_labels['poll_yes']} / {wa_labels['poll_no']}")
                    else:
                        blocks.append(telegram_followup_text(tg_config, slot, team, tg_labels) + "\n"
                                      + f"{tg_labels['choice_yes']} / {tg_labels['choice_no']}")
                text = "\n\n".join(blocks)
            results.append({
                "team": team or equipe_for_chat_id(config, chat, slot) or "",
                "chat_id": chat, "channel": channel, "text": text, "count": len(messages),
            })
    return results


DELIVERY_PREVIEWS: dict[str, tuple[str, str, str, list[dict], dict]] = {}
MANUAL_SEND_LOCK = threading.Lock()


def run_scan(
    config: dict | None = None, only_slots: set[str] | None = None, *, save_preview: bool = True,
) -> dict:
    config = config or load_config()
    profile = load_terminology()
    options = profile["presentation"]
    errors = {}
    results = scan_sheet(config, only_slots, errors=errors, allow_empty_team_preview=save_preview)
    counts = {
        label: sum(1 for item in results if item["slot"] == label)
        for label in ("13h", "18h", "21h30")
    }
    nonempty = [label for label, count in counts.items() if count > 0]
    previews = {}
    messages = {}
    signatures = {}
    preview_ids = {}
    team_previews = []
    display_times = {"13h": "13h00", "18h": "18h00", "21h30": "21h30"}
    for label in ("13h", "18h", "21h30"):
        slot_items = [item for item in results if item["slot"] == label]
        messages[label] = slot_link_messages(config, label, slot_items)
        others = [f"{name} {counts[name]}条" for name in nonempty if name != label]
        hint = (
            f"{label} 暂无待发送内容"
            + (f"（可切换到：{' / '.join(others)}）" if others else "")
        )
        text = preview_text(slot_items, empty_hint=hint, config=config)
        if slot_uses_group_sheets(label) and (not only_slots or label in only_slots):
            targets = slot_delivery_targets(config, label)
            if label == "21h30" and save_preview:
                team_previews = team_delivery_previews(config, slot_items, targets, errors, profile)
                scoped = slot_scan_messages(config, label, slot_items, targets, errors)
                messages[label] = list(dict.fromkeys(message for batch in scoped.values() for message in batch))
            groups = {}
            for chat, team in slot_delivery_scopes(config, label, targets).values():
                workbooks = tuple(workbook_ids(slot_sheet_urls(config, label, team, chat_id=chat)))
                name = report_destination(chat, options)
                if team:
                    name = f"{invitation_title({'bot_language': 'zh'}, label, team, profile)} · {name}"
                groups.setdefault(workbooks, []).append(name)
            blocks = []
            for workbooks, names in groups.items():
                matching, warning = scoped_sheet_items(label, slot_items, workbooks, errors)
                detail = next((errors[workbook] for workbook in workbooks if workbook in errors), "")
                body = (detail if options["show_source_details"] and detail else warning
                        or preview_text(matching, config=config))
                blocks.append(f"收件人 {'、'.join(names)}\n{body}")
            if blocks:
                text = "\n\n".join(blocks)
        previews[label] = f"【{display_times[label]}】\n{text}" if slot_items else text
        if save_preview and (not only_slots or label in only_slots):
            signatures[label] = slot_route_signature(config, label, slot_delivery_targets(config, label))
            preview_ids[label] = secrets.token_hex(12)
    preview = preview_text(results, config=config)
    preferred = nonempty[0] if nonempty else "13h"
    with STATE_LOCK:
        STATE.update(
            last_run_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            last_ok=True,
            last_error=None,
        )
        if save_preview:
            scanned_slots = only_slots or set(counts)
            for slot in scanned_slots:
                DELIVERY_PREVIEWS[slot] = (
                    preview_ids[slot], date.today().isoformat(), signatures[slot],
                    [item for item in results if item["slot"] == slot], errors,
                )
            STATE["last_results"] = [
                item for item in STATE["last_results"] if item["slot"] not in scanned_slots
            ] + results
            for key, values in (("last_previews", previews), ("last_messages", messages), ("last_counts", counts)):
                STATE[key] = {**STATE[key], **{slot: values[slot] for slot in scanned_slots}}
            STATE.update(last_preview=preview, preferred_slot=preferred)
    log(
        "scan ok tabs="
        + str(len(results))
        + " "
        + " ".join(f"{k}={v}" for k, v in counts.items())
    )
    return {
        "ok": True,
        "results": results,
        "preview": preview,
        "previews": previews,
        "messages": messages,
        "counts": counts,
        "preferred_slot": preferred,
        "preview_ids": preview_ids,
        "team_previews": team_previews,
        **({"sheet_errors": errors} if not save_preview else {}),
    }


def send_slot_manually(
    config: dict, slot: str, *, whatsapp_only: bool = False, preview_id: str = "", retry: bool = False,
) -> dict:
    if not MANUAL_SEND_LOCK.acquire(blocking=False):
        raise ValueError("已有一批消息正在手动发送，请稍候")
    try:
        return _send_manual_batch(config, slot, whatsapp_only, preview_id, retry)
    finally:
        MANUAL_SEND_LOCK.release()


def _send_manual_batch(config: dict, slot: str, whatsapp_only: bool, preview_id: str, retry: bool) -> dict:
    targets = slot_delivery_targets(config, slot, whatsapp_only=whatsapp_only)
    validate_slot_routes(config, slot, targets)
    routes = slot_route_signature(config, slot, targets)
    today = date.today().isoformat()
    key = f"delivery:manual:{slot}"
    pending = load_task_runs().get(key) or {}

    def checkpoint():
        save_task_runs({key: pending})

    with STATE_LOCK:
        preview = DELIVERY_PREVIEWS.get(slot)
    if retry:
        if pending.get("date") != today or pending.get("routes") != routes or not any(
            not item.get("sent") for item in pending.get("queue", [])
        ):
            raise ValueError("没有可补发的当日批次，或收件人、表格和词汇已变更")
    else:
        if not preview or preview[1] != today or preview[2] != routes or (preview_id and preview_id != preview[0]):
            raise ValueError(f"{slot} 预览已失效，请重新读取表格并核对收件人")
        messages = slot_scan_messages(config, slot, preview[3], targets, preview[4])
        queue = build_slot_delivery_queue(slot, targets, messages)
        if not queue:
            raise ValueError(f"{slot} 暂无可发送内容")
        missing = [chat for chat, content in messages.items() if not content]
        if missing:
            raise ValueError(f"{slot} 有 {len(missing)} 个收件对象的表格无可发送内容，请检查预览")
        digest = hashlib.sha256(json.dumps(queue, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if pending.get("date") == today and pending.get("routes") == routes and pending.get("digest") == digest:
            raise ValueError("同一批内容已发送过，有失败项时请点「补发失败项」")
        if pending.get("date") == today and pending.get("routes") == routes and any(
            not item.get("sent") for item in pending.get("queue", [])
        ):
            raise ValueError("有未完成的手动批次，请先补发失败项")
        pending = {"date": today, "routes": routes, "digest": digest, "queue": queue}
        checkpoint()

    queue = pending["queue"]
    deliveries = []
    for channel, chat_ids in targets.items():
        channel_queue = [item for item in queue if item["channel"] == channel]
        outstanding = [item for item in channel_queue if not item["sent"]]
        errors = []
        if outstanding:
            try:
                account = check_delivery_account(config, channel, pending, checkpoint)
                errors = deliver_slot_queue(config, slot, channel, outstanding, checkpoint, TELEGRAM_STOP_EVENT,
                                            account=account, delivery_day=today)
            except Exception as error:
                errors = [str(error)]
        sent = sum(item["sent"] for item in channel_queue)
        deliveries.append({
            "channel": channel,
            "recipient_count": len(chat_ids),
            "sent": sent,
            "already_sent": sum(bool(item.get("already_sent")) for item in channel_queue),
            "unsent": len(channel_queue) - sent,
            "error": errors[0] if errors else "",
        })

    message_ids = [item["message_id"] for item in queue if item["sent"]]
    if message_ids:
        with STATE_LOCK:
            STATE.update(last_send_at=time.strftime("%Y-%m-%d %H:%M:%S"), last_send_slot=slot)
    log(f"{slot} manual send: {len(message_ids)}/{len(queue)} messages")
    return {
        "ok": True,
        "deliveries": deliveries,
        "item_count": len({item["text"] for item in queue if item["text"] is not None}),
        "message_count": len(message_ids),
        "message_ids": message_ids,
        "recipient_count": sum(len(ids) for ids in targets.values()),
        "group_count": sum(
            chat_id.endswith("@g.us") or chat_id.startswith("-")
            for ids in targets.values() for chat_id in ids
        ),
        "targets": ", ".join(chat_id for ids in targets.values() for chat_id in ids),
    }


def shared_transfer_slots(config: dict) -> set[str]:
    slot = config["slots"].get("21h30", {})
    if not (slot.get("team_sheets") or slot.get("team_previous_sheets")):
        return set()
    return {slot for slot in SHARED_SHEET_SLOTS if slot_sheet_urls(config, slot)}


def scheduler_needed(config: dict) -> bool:
    return bool(config.get("automatic_reports_enabled") or shared_transfer_slots(config)) or any(
        slot["enabled"] and slot_has_urls(label, slot) for label, slot in config["slots"].items()
    )


def run_attendance_jobs(config: dict, now: datetime, *, transfer_only_slots: set[str] | None = None) -> None:
    if transfer_only_slots is None:
        try:
            refresh_due_attendance(config, now)
        except Exception as error:
            log(f"attendance scheduler error: {error}")
    try:
        transfer_result = transfer_due_attendance(config, now, only_slots=transfer_only_slots)
        _maybe_send_transfer_failure_summary(config, transfer_result, now)
    except Exception as error:
        log(f"transfer_due_attendance fatal: {error}")
        try:
            send_admin_alert(config, "自动转移调度异常", error, "transfer-scheduler", now)
        except Exception as alert_error:
            log(f"transfer scheduler alert failed: {alert_error}")
    if transfer_only_slots is not None:
        return
    try:
        notify_offline_drops(config, now)
    except Exception as error:
        log(f"offline notify sweep failed: {error}")


def worker_loop() -> None:
    log("slot scheduler started")
    while not STOP_EVENT.is_set():
        try:
            config = load_config()
            enabled = {
                label: slot
                for label, slot in config["slots"].items()
                if slot["enabled"] and slot_has_urls(label, slot)
            }
            runs = load_task_runs()
        except Exception as error:
            log(f"slot scheduler config/state read failed: {error}")
            STOP_EVENT.wait(20)
            continue
        reports_enabled = config.get("automatic_reports_enabled", False)
        shared_transfer = shared_transfer_slots(config)
        if not enabled and not reports_enabled and not shared_transfer:
            break
        now = datetime.now()
        due = {}
        for label, slot in enabled.items():
            target = latest_daily_run_date(slot["send_time"], now).isoformat()
            key = f"send:{label}"
            pending = runs.get(f"delivery:send:{label}") or {}
            if pending:
                if time.time() >= float(pending.get("next_retry_at") or 0):
                    due[label] = (pending["target"], pending)
            elif key not in runs:
                runs[key] = target
                save_task_runs({key: runs[key]})
            elif runs[key] != target:
                due[label] = (target, {"target": target})
        for label, (target, pending) in due.items():
            try:
                _send_scheduled_messages(config, label, target, pending)
            except Exception as error:
                _delivery_retry_later(pending)
                save_task_runs({f"delivery:send:{label}": pending})
                with STATE_LOCK:
                    STATE.update(last_run_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                                 last_ok=False, last_error=str(error)[:300])
                log(f"{label} scan failed: {error}")
                try:
                    send_admin_alert(config, f"{label} 定时扫描或发送失败", error, f"scan:{label}:{target}", now)
                except Exception as alert_error:
                    log(f"slot scheduler alert failed: {alert_error}")
        if enabled:
            run_attendance_jobs(config, now)
        elif shared_transfer:
            run_attendance_jobs(config, now, transfer_only_slots=shared_transfer)
        if reports_enabled:
            try:
                send_due_reports(config, now)
            except Exception as error:
                log(f"automatic reports failed: {error}")
                try:
                    send_admin_alert(config, "自动报告发送失败", error, "ranking-report", now)
                except Exception as alert_error:
                    log(f"ranking report alert failed: {alert_error}")
        next_runs = {label: next_daily_timestamp(slot["send_time"], now) for label, slot in enabled.items()}
        with STATE_LOCK:
            STATE["running"] = True
            STATE["next_run_at"] = " ｜ ".join(
                f"{label} {time.strftime('%Y-%m-%d %H:%M', time.localtime(timestamp))}"
                for label, timestamp in next_runs.items()
            )
        # ponytail: 20-second polling keeps live config changes simple; replace only if scale requires it.
        STOP_EVENT.wait(20)
    with STATE_LOCK:
        STATE.update(running=False, next_run_at=None)
    log("slot scheduler stopped")


SCHEDULER_LOCK = threading.Lock()
SCHEDULER_WANTED = False


def _scheduler_worker_entry() -> None:
    global WORKER
    try:
        worker_loop()
    except Exception as error:
        log(f"slot scheduler unexpected error: {error}")
        STOP_EVENT.wait(20)
    finally:
        with SCHEDULER_LOCK:
            WORKER = None
            try:
                enabled = scheduler_needed(load_config())
            except Exception as error:
                enabled = False
                log(f"slot scheduler restart check failed: {error}")
            if SCHEDULER_WANTED and enabled:
                STOP_EVENT.clear()
                WORKER = threading.Thread(target=_scheduler_worker_entry, daemon=True)
                WORKER.start()


def start_scheduler() -> None:
    global WORKER, SCHEDULER_WANTED
    with SCHEDULER_LOCK:
        SCHEDULER_WANTED = True
        if WORKER and WORKER.is_alive():
            # An exiting worker's finally block will honor the latest start request.
            return
        STOP_EVENT.clear()
        WORKER = threading.Thread(target=_scheduler_worker_entry, daemon=True)
        WORKER.start()


def stop_scheduler() -> None:
    global SCHEDULER_WANTED
    with SCHEDULER_LOCK:
        SCHEDULER_WANTED = False
        STOP_EVENT.set()


def sync_scheduler() -> None:
    if scheduler_needed(load_config()):
        start_scheduler()
    else:
        stop_scheduler()


def _gemini_chat(api_key: str, model: str, contents: list[dict], language: str = "fr") -> str:
    if not api_key:
        raise ValueError("Gemini API Key 未填写")
    model = str(model or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", model):
        raise ValueError("Gemini 模型名称无效")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{
                "text": (
                "Tu es un assistant de suivi amical, positif et concis. "
                "Tu échanges uniquement au sujet du suivi, du formulaire, de la participation, des séances et des encouragements du groupe. "
                "Félicite chaleureusement les personnes assidues et encourage le groupe à suivre. "
                "Tu peux plaisanter gentiment quand c’est approprié, sans te moquer ni offenser. "
                "Si quelqu’un signale une erreur, excuse-toi sincèrement, reconnais que tu apprends et remercie la personne. "
                "Pour les autres sujets, explique poliment que tu es dédié au suivi des participations. "
                "Utilise naturellement 1 à 3 emojis adaptés, sans excès. " +
                ("所有回复必须使用简体中文，无论用户使用什么语言。 " if language == "zh" else
                 "Toutes les réponses doivent être exclusivement en français, quelle que soit la langue de l’utilisateur. ") +
                "Ne mélange pas les langues, sauf pour les noms propres indispensables. "
                "Réponds seulement à la question et n’invente jamais une opération effectuée dans Google Sheets ou Telegram."
            ),
        }]},
        "contents": contents[-12:],
        "generationConfig": {"temperature": 0.7, "maxOutputTokens": 512},
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
    )
    last_error: Exception | None = None
    result: dict = {}
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                result = json.loads(response.read().decode())
            break
        except urllib.error.HTTPError as error:
            detail = _redact_secrets(error.read().decode(errors="replace")[:300])
            if error.code in (400, 401, 403, 404):
                # key/模型/参数问题，重试没用，直接抛。
                raise RuntimeError(f"Gemini HTTP {error.code}: {detail}") from error
            last_error = RuntimeError(f"Gemini HTTP {error.code}: {detail}")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as error:
            last_error = RuntimeError(f"Gemini 网络超时/中断: {_redact_secrets(error)}")
        if attempt < 2:
            time.sleep(2 * (attempt + 1))
    else:
        raise last_error if last_error else RuntimeError("Gemini 无响应")
    text = "".join(
        str(part.get("text") or "")
        for candidate in result.get("candidates") or []
        for part in (candidate.get("content") or {}).get("parts") or []
    ).strip()
    if not text:
        raise RuntimeError("Gemini 没有返回文字")
    return text


def wants_ai_reply(config: dict, message: dict, text: str) -> bool:
    if not load_terminology()["presentation"]["allow_ai_replies"]:
        return False
    chat = message.get("chat") or {}
    if str(chat.get("type") or "") == "private":
        return True
    reply = message.get("reply_to_message") or {}
    reply_from = reply.get("from") or {}
    bot_id = str(config.get("telegram_bot_token") or "").partition(":")[0]
    if reply_from.get("is_bot") and str(reply_from.get("id") or "") == bot_id:
        return True
    return bool(re.search(
        r"(?:^|\s)(?:@?[A-Za-z0-9_]*bot|robot|机器人|assistant|gemini|ai|ia|alex)(?:\b|\s|[!?，。])|/chat(?:\s|$)|/ask(?:\s|$)",
        text,
        re.IGNORECASE,
    )) or "🤖" in text


def is_bot_welcome(text: str) -> bool:
    return bool(re.search(
        r"bienvenue|bienvenu|welcome|hello|bonjour|欢迎|你好",
        str(text or ""),
        re.IGNORECASE,
    ))


def robot_is_inaccurate(text: str) -> bool:
    lowered = str(text or "").lower()
    mentions_robot = bool(re.search(r"robot|机器人|\bbot\b", lowered))
    says_inaccurate = bool(re.search(
        r"不准确|不对|不正确|不准|错误|不是真的|not accurate|wrong|incorrect|"
        r"pas exact|pas précis|pas précise|incorrect|inexact|faux",
        lowered,
    ))
    return mentions_robot and says_inaccurate


def robot_accuracy_reply(text: str, config: dict | None = None) -> str:
    return bot_text(config, "Désolé, je vais m’améliorer, je suis encore en train d’apprendre 😊 Merci pour votre patience !", '抱歉，我会继续改进，我还在学习中 😊 谢谢你的耐心！')


def _consume_ai_chat_quota(chat_id: str, now_ts: float | None = None) -> bool:
    """Enforce per-chat per-minute and daily Gemini call budgets."""
    current = time.monotonic() if now_ts is None else float(now_ts)
    day_cutoff = current - 86400.0
    minute_cutoff = current - 60.0
    with AI_CHAT_LOCK:
        stamps = [ts for ts in AI_CHAT_RATE_HISTORY.get(chat_id, []) if ts > day_cutoff]
        recent_minute = sum(1 for ts in stamps if ts > minute_cutoff)
        if recent_minute >= AI_CHAT_MAX_PER_MINUTE or len(stamps) >= AI_CHAT_MAX_PER_DAY:
            AI_CHAT_RATE_HISTORY[chat_id] = stamps
            return False
        stamps.append(current)
        AI_CHAT_RATE_HISTORY[chat_id] = stamps
        if len(AI_CHAT_RATE_HISTORY) > 500:
            AI_CHAT_RATE_HISTORY.pop(next(iter(AI_CHAT_RATE_HISTORY)))
        return True


def send_ai_chat_reply(config: dict, chat_id: str, user: dict, text: str) -> None:
    if not _consume_ai_chat_quota(str(chat_id)):
        log(f"Gemini chat rate limited chat={chat_id}")
        return
    config = config_for_user(config, user)
    gemini = config.get("gemini") or {}
    api_key = str(gemini.get("api_key") or "").strip()
    model = str(gemini.get("model") or "").strip() or "gemini-3.5-flash-lite"
    name = telegram_user_name(user)
    prompt = f"{name}: {text}" if name else text
    history_key = (str(config.get("telegram_bot_token") or "").partition(":")[0],
                   str(chat_id), str(user.get("id") or ""), bot_language(config))
    with AI_CHAT_LOCK:
        history = list(AI_CHAT_HISTORY.get(history_key) or [])
    reply = _gemini_chat(
        api_key,
        model,
        history + [{"role": "user", "parts": [{"text": prompt}]}],
        language=bot_language(config),
    )
    if bot_language(config) == "fr" and re.search(r"[\u3400-\u9fff]", reply):
        log(f"Gemini returned non-French text; replaced chat reply for {chat_id}")
        reply = "Je réponds uniquement en français. Pouvez-vous reformuler votre demande ? 😊"
    send_telegram(config, reply, chat_id)
    with AI_CHAT_LOCK:
        updated = history + [
            {"role": "user", "parts": [{"text": prompt}]},
            {"role": "model", "parts": [{"text": reply}]},
        ]
        AI_CHAT_HISTORY[history_key] = updated[-12:]


def maybe_send_morning_greetings(config: dict, now: datetime | None = None) -> None:
    now = now or datetime.now()
    if now.hour != 8 or not str((config.get("gemini") or {}).get("api_key") or "").strip():
        return
    chat_ids = list(dict.fromkeys(equipe_whatsapp_group_map(config).values()))
    if not chat_ids:
        return
    runs = load_task_runs()
    today = now.date().isoformat()
    updates = {}
    text = terms_for(config)["morning_greeting"]
    for chat_id in chat_ids:
        key = f"alex-morning:{chat_id}"
        if runs.get(key) == today:
            continue
        try:
            whatsapp_send_text(chat_id, text)
            runs[key] = today
            updates[key] = today
            log(f"Alex WhatsApp morning greeting sent group={chat_id}")
        except Exception as error:
            log(f"Alex morning greeting failed chat={chat_id}: {error}")
    if updates:
        save_task_runs(updates)


def _format_transfer_failure_summary(result: dict, config: dict | None = None) -> str:
    """Build a human-readable summary of failed transfer attempts."""
    due = result.get("due", 0)
    transferred = result.get("transferred", 0)
    failed = result.get("failed", 0)
    skipped = result.get("skipped", 0)
    items = result.get("failed_items") or []
    head = bot_text(config, f"📋 Résumé des transferts automatiques : {due} analysés · {transferred} réussis · {skipped} ignorés · {failed} échoués", f"📋 自动转移汇总：检查 {due} · 成功 {transferred} · 跳过 {skipped} · 失败 {failed}")
    if not load_terminology()["presentation"]["show_source_details"]:
        return head
    if not items:
        return head + bot_text(config, "\n\n(Aucun échec.)", '\n\n（没有失败。）') if failed else head
    # Group by (stage, error_signature) so the user can see the root cause once,
    # then list every affected id under it.
    groups: dict[tuple[str, str], list[dict]] = {}
    for item in items:
        sig = re.sub(r"\d+", "#", str(item.get("error") or ""))[:80]
        key = (item.get("stage") or "?", sig)
        groups.setdefault(key, []).append(item)
    lines = [head, ""]
    for (stage, sig), bucket in groups.items():
        stage_label = bot_text(config, "Actualisation de la présence", '刷新考勤') if stage == "refresh" else bot_text(config, "Écriture de la présence", '写入考勤')
        lines.append(f"[{stage_label}] {sig} (x{len(bucket)})")
        for item in bucket[:10]:
            name = item.get("name") or bot_text(config, "(sans nom)", '（未填写姓名）')
            phone = item.get("phone") or ""
            wave = item.get("wave_date") or ""
            tag = f"{wave}" if wave else ""
            lines.append(f"  • {name} {phone} {tag}  id={item.get('id', '')}")
        if len(bucket) > 10:
            lines.append(bot_text(config, f"  … {len(bucket) - 10} autres erreurs identiques", f'  … {len(bucket) - 10} 条相同错误'))
        lines.append("")
    return "\n".join(lines).rstrip()


def _maybe_send_transfer_failure_summary(config: dict, result: dict, now: datetime) -> None:
    """Send at most one summary per hour when there are failed transfers."""
    failed = int(result.get("failed") or 0)
    items = result.get("failed_items") or []
    if failed <= 0 or not items:
        return
    chat_id = str(config.get("telegram_alert_chat_id") or "").strip()
    bot_token = str(config.get("telegram_bot_token") or "").strip()
    if not chat_id or not bot_token:
        return
    config = config_for_user(config, {"id": chat_id})
    # Once per hour is plenty — the loop runs every 20s, so without this guard
    # a single transfer wave would still re-send the summary every poll.
    runs = load_task_runs()
    key = "alert:transfer-failure-summary"
    try:
        last = datetime.strptime(runs.get(key, ""), "%Y-%m-%d %H:%M:%S")
        if now - last < timedelta(hours=1):
            return
    except ValueError:
        pass
    text = _format_transfer_failure_summary(result, config)
    try:
        send_telegram(config, text, chat_id)
        runs[key] = now.strftime("%Y-%m-%d %H:%M:%S")
        save_task_runs({key: runs[key]})
        log(f"transfer-failure summary sent: {failed} failed / {result.get('transferred', 0)} transferred")
    except Exception as error:
        log(f"transfer-failure summary send failed: {error}")



def _parse_host_header(raw_host: str) -> tuple[str, int | None]:
    """Parse an HTTP Host header into lowercase hostname and optional integer port."""
    candidate = raw_host.strip().lower()
    if not candidate:
        return "", None
    if candidate.startswith("["):
        end_bracket = candidate.find("]")
        if end_bracket <= 1:
            return "", None
        host_name = candidate[1:end_bracket]
        remainder = candidate[end_bracket + 1:]
        if not remainder:
            return host_name, None
        if not remainder.startswith(":") or not remainder[1:].isdigit():
            return "", None
        return host_name, int(remainder[1:])
    if ":" in candidate:
        host_name, port_text = candidate.split(":", 1)
        if not port_text.isdigit():
            return "", None
        return host_name, int(port_text)
    return candidate, None


class Handler(BaseHTTPRequestHandler):
    # Prevent slow-loris / half-open local connections from exhausting handler threads.
    timeout = 30

    def _is_trusted_local_request(self, *, check_post_csrf: bool = False, path: str = "") -> bool:
        """Reject non-loopback peers/hosts, browser-initiated API calls, and simple-form POSTs."""
        peer_ip = str((self.client_address or ("", 0))[0] or "").strip().lower()
        if peer_ip and peer_ip not in {"127.0.0.1", "::1", "::ffff:127.0.0.1"}:
            return False
        host_name, host_port = _parse_host_header(self.headers.get("Host") or "")
        if host_name not in _LOOPBACK_HOSTS:
            return False
        server_port = getattr(self.server, "server_port", None)
        if host_port is not None and server_port is not None and host_port != server_port:
            return False
        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        fetch_mode = (self.headers.get("Sec-Fetch-Mode") or "").strip().lower()
        origin_header = (self.headers.get("Origin") or "").strip()
        referer_header = (self.headers.get("Referer") or "").strip()
        if path == "/oauth/callback":
            # Only allow browser top-level navigation redirects for OAuth callbacks.
            if fetch_site == "cross-site" and fetch_mode not in {"", "navigate"}:
                return False
        elif path == "/oauth/login":
            if fetch_site in {"cross-site", "same-site"}:
                return False
            for header_value in (origin_header, referer_header):
                if header_value:
                    parsed_hdr = urllib.parse.urlsplit(header_value)
                    hdr_host = (parsed_hdr.hostname or "").lower()
                    if hdr_host not in _LOOPBACK_HOSTS:
                        return False
                    if parsed_hdr.port is not None and server_port is not None and parsed_hdr.port != server_port:
                        return False
        else:
            # Desktop/bridge HTTP clients do not send browser Origin/Referer/Sec-Fetch-Site headers.
            if fetch_site or origin_header or referer_header:
                return False
        if check_post_csrf:
            media_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if media_type in {"application/x-www-form-urlencoded", "multipart/form-data", "text/plain"}:
                return False
        return True

    def _is_authorized_api_request(self, path: str) -> bool:
        """Require per-session desktop API token on local API endpoints when configured."""
        if not API_AUTH_SECRET or path in {"/api/health", "/api/whatsapp/update", "/oauth/login", "/oauth/callback"}:
            return True
        provided_token = (self.headers.get("X-ScheduleDesk-Token") or "").strip()
        return secrets.compare_digest(provided_token, API_AUTH_SECRET)

    def _send_security_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")

    def _json(self, data: dict, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self, max_bytes: int = MAX_REQUEST_BODY_BYTES) -> dict:
        transfer_encoding = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in transfer_encoding:
            chunks = []
            total_bytes = 0
            while True:
                size_line = self.rfile.readline(256).split(b";", 1)[0].strip()
                if not size_line:
                    break
                chunk_size = int(size_line, 16)
                if chunk_size < 0 or total_bytes + chunk_size > max_bytes:
                    raise ValueError("请求体过大或格式无效")
                if chunk_size == 0:
                    while True:
                        trailer = self.rfile.readline(4096)
                        if not trailer or trailer in (b"\r\n", b"\n"):
                            break
                    break
                chunks.append(self.rfile.read(chunk_size))
                total_bytes += chunk_size
                self.rfile.readline(64)
            raw = b"".join(chunks)
            return json.loads(raw) if raw else {}
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > max_bytes:
            self.close_connection = True
            raise ValueError("请求体过大或格式无效")
        return json.loads(self.rfile.read(length)) if length else {}

    def _refresh_attendance(self, data: dict) -> None:
        ids = data.get("ids") or []
        if not isinstance(ids, list):
            raise ValueError("Invalid submission ids")
        if data.get("stream") is not True:
            self._json({"ok": True, **refresh_attendance_records(ids, all_time=bool(data.get("all_time")))})
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

        def send(event):
            self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
            self.wfile.flush()

        try:
            send({"state": "waiting"})
            result = refresh_attendance_records(ids, all_time=bool(data.get("all_time")), on_progress=send)
            send({"state": "complete", **result})
        except OSError:
            # A closed page stops this read-only batch instead of wasting quota.
            return
        except Exception as error:
            try:
                send({"state": "fatal", "error": _redact_secrets(error)[:500]})
            except OSError:
                pass

    def do_GET(self) -> None:
        global OAUTH_STATE, OAUTH_CODE_VERIFIER, OAUTH_STATE_EXPIRES_AT
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if not self._is_trusted_local_request(path=path):
                self._json({"ok": False, "error": "Forbidden"}, 403)
                return
            if not self._is_authorized_api_request(path):
                self._json({"ok": False, "error": "Unauthorized"}, 401)
                return
            if path == "/api/health":
                self._json({
                    "ok": True,
                    "service": "schedule-desk",
                    "api_version": 25,
                    "app_version": APP_VERSION,
                    "auth_required": bool(API_AUTH_SECRET),
                })
            elif path == "/api/whatsapp/status":
                self._json(whatsapp_bridge_status())
            elif path == "/api/whatsapp/groups":
                self._json(_whatsapp_bridge_request("GET", "/groups"))
            elif path == "/api/whatsapp/directory":
                cached = urllib.parse.parse_qs(parsed.query).get("cached", [""])[0] == "1"
                groups_path = "/groups?cached=1" if cached else "/groups"
                groups = _whatsapp_bridge_request("GET", groups_path).get("groups") or []
                contacts = _whatsapp_bridge_request("GET", "/contacts").get("contacts") or []
                self._json({"ok": True, "groups": groups, "contacts": contacts, "cached": cached})
            elif path in {"/api/history", "/api/whatsapp/history"}:
                history = load_send_history()
                if path == "/api/whatsapp/history":
                    history = [item for item in history if item.get("channel", "whatsapp") == "whatsapp"]
                options = load_terminology()["presentation"]
                visible_history = [
                    {key: display_text(value, options) if key in {"text", "error"} and isinstance(value, str) else value
                     for key, value in item.items()}
                    for item in history[:250]
                ]
                self._json({"ok": True, "history": visible_history})
            elif path == "/api/google/status":
                cred_source = _google_credentials_source()
                self._json({
                    "ok": True,
                    "google_connected": TOKEN_PATH.exists(),
                    "has_credentials": cred_source != "none",
                    "credentials_source": cred_source,
                })
            elif path == "/api/status":
                with STATE_LOCK:
                    state = dict(STATE)
                logs = []
                if LOG_PATH.exists():
                    logs = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-60:]
                self._json({
                    "ok": True,
                    "config": _sanitize_config_for_client(load_config()),
                    "state": state,
                    "google_connected": TOKEN_PATH.exists(),
                    "data_dir": str(DATA_DIR),
                    "logs": logs,
                })
            elif path == "/api/telegram/submissions":
                backfill_missing_equipes()
                submissions = load_submissions()
                shown = []
                for record in submissions[-200:][::-1]:
                    if record.get("backfill_error"):
                        record = dict(
                            record,
                            backfill_error=_display_backfill_error(record.get("backfill_error")),
                        )
                    shown.append(record)
                self._json({"ok": True, "submissions": shown})
            elif path == "/api/telegram/backups":
                self._json({"ok": True, "backups": list_data_backups()})
            elif path == "/oauth/login":
                try:
                    client = _credentials()
                    with OAUTH_LOCK:
                        OAUTH_STATE = secrets.token_urlsafe(24)
                        OAUTH_CODE_VERIFIER = secrets.token_urlsafe(64)
                        OAUTH_STATE_EXPIRES_AT = time.monotonic() + OAUTH_STATE_TTL_SECONDS
                        challenge = base64.urlsafe_b64encode(
                            hashlib.sha256(OAUTH_CODE_VERIFIER.encode("ascii")).digest()
                        ).rstrip(b"=").decode("ascii")
                        state_value = OAUTH_STATE
                    redirect = f"http://127.0.0.1:{load_config()['port']}/oauth/callback"
                    query = urllib.parse.urlencode({
                        "client_id": client["client_id"], "redirect_uri": redirect,
                        "response_type": "code", "scope": SCOPE, "access_type": "offline",
                        "prompt": "consent", "state": state_value,
                        "code_challenge": challenge, "code_challenge_method": "S256",
                    })
                    auth_uri = _validated_google_oauth_uri(client.get("auth_uri"), "https://accounts.google.com/o/oauth2/auth", _GOOGLE_AUTH_HOSTS)
                    self.send_response(302)
                    self.send_header("Location", auth_uri + "?" + query)
                    self._send_security_headers()
                    self.end_headers()
                except Exception as error:
                    self._json({"ok": False, "error": _redact_secrets(error)}, 400)
            elif path == "/oauth/callback":
                try:
                    query = urllib.parse.parse_qs(parsed.query)
                    with OAUTH_LOCK:
                        expected_state = OAUTH_STATE
                        expires_at = OAUTH_STATE_EXPIRES_AT
                        code_verifier = OAUTH_CODE_VERIFIER
                        provided_state = query.get("state", [""])[0]
                        if not expected_state or time.monotonic() > expires_at:
                            OAUTH_STATE = ""
                            OAUTH_CODE_VERIFIER = ""
                            OAUTH_STATE_EXPIRES_AT = 0.0
                            raise RuntimeError("Google 授权已过期，请重新连接")
                        if not secrets.compare_digest(provided_state, expected_state):
                            raise RuntimeError("Google 回调校验失败，请重新连接")
                        OAUTH_STATE = ""
                        OAUTH_CODE_VERIFIER = ""
                        OAUTH_STATE_EXPIRES_AT = 0.0
                    code = query.get("code", [""])[0]
                    if not code:
                        raise RuntimeError(query.get("error", ["Google 未返回授权码"])[0])
                    client = _credentials()
                    redirect = f"http://127.0.0.1:{load_config()['port']}/oauth/callback"
                    token_fields = {
                        "code": code, "client_id": client["client_id"],
                        "client_secret": client["client_secret"], "redirect_uri": redirect,
                        "grant_type": "authorization_code",
                    }
                    if code_verifier:
                        token_fields["code_verifier"] = code_verifier
                    token = _post_form(_validated_google_oauth_uri(client.get("token_uri"), "https://oauth2.googleapis.com/token", _GOOGLE_TOKEN_HOSTS), token_fields)
                    token["expires_at"] = time.time() + int(token.get("expires_in") or 3600)
                    with TOKEN_LOCK:
                        _save_google_token(token)
                    body = (
                        "<!doctype html><meta charset='utf-8'><title>Google 已连接</title>"
                        "<main style='font:16px/1.6 system-ui,sans-serif;max-width:620px;margin:15vh auto'>"
                        "<h2>Google 已连接</h2><p>授权完成，请返回日程台软件窗口。</p></main>"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self._send_security_headers()
                    self.end_headers()
                    self.wfile.write(body)
                except Exception as error:
                    self._json({"ok": False, "error": _redact_secrets(error)}, 400)
            else:
                self.send_error(404)
        except Exception as error:
            self._json({"ok": False, "error": _redact_secrets(error)[:500]}, 400)

    def do_POST(self) -> None:
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if not self._is_trusted_local_request(check_post_csrf=True, path=path):
                self._json({"ok": False, "error": "Forbidden"}, 403)
                return
            if not self._is_authorized_api_request(path):
                self._json({"ok": False, "error": "Unauthorized"}, 401)
                return
            if path == "/api/whatsapp/update":
                bridge_secret = self.headers.get("x-scheduledesk-bridge-secret") or ""
                if not secrets.compare_digest(bridge_secret, WHATSAPP_BRIDGE_SECRET):
                    self._json({"ok": False, "error": "Unauthorized"}, 401)
                    return
                event = self._read_json()
                event_key = (str(event.get("chat_id") or ""), str(event.get("message_id") or ""))
                if not all(event_key):
                    raise ValueError("WhatsApp 消息缺少群组或消息 ID")
                with WHATSAPP_EVENT_LOCK:
                    if event_key in WHATSAPP_PROCESSED:
                        self._json({"ok": True})
                        return
                    if event_key in WHATSAPP_INFLIGHT:
                        self._json({"ok": False, "error": "消息处理中"}, 503)
                        return
                    WHATSAPP_INFLIGHT.add(event_key)
                try:
                    handle_whatsapp_event(event)
                    with WHATSAPP_EVENT_LOCK:
                        WHATSAPP_PROCESSED[event_key] = None
                        if len(WHATSAPP_PROCESSED) > 3000:
                            del WHATSAPP_PROCESSED[next(iter(WHATSAPP_PROCESSED))]
                finally:
                    with WHATSAPP_EVENT_LOCK:
                        WHATSAPP_INFLIGHT.discard(event_key)
                self._json({"ok": True})
            elif path == "/api/shutdown":
                self._json({"ok": True})
                threading.Timer(0.2, self.server.shutdown).start()
            elif path == "/api/google/credentials":
                _save_google_credentials(self._read_json(max_bytes=65536))
                self._json({"ok": True, "has_credentials": True, "credentials_source": "user"})
            elif path == "/api/config":
                config = save_config(self._read_json())
                backfill = backfill_missing_equipes(config)
                sync_scheduler()
                self._json({
                    "ok": True,
                    "config": _sanitize_config_for_client(config),
                    "equipe_backfill": backfill,
                })
            elif path == "/api/terminology":
                terms = validate_terminology(self._read_json())
                with CONFIG_LOCK:
                    if any(terms.values()):
                        atomic_write_json(TERMINOLOGY_PATH, terms)
                    else:
                        TERMINOLOGY_PATH.unlink(missing_ok=True)
                self._json({"ok": True})
            elif path == "/api/scan":
                slot = urllib.parse.parse_qs(parsed.query).get("slot", [""])[0]
                if slot and slot not in {"13h", "18h", "21h30"}:
                    raise ValueError("Invalid time slot")
                payload = self._read_json() if slot else {}
                config = None
                if payload:
                    if set(payload) != {"slots"} or not isinstance(payload["slots"], dict) or set(payload["slots"]) != {slot}:
                        raise ValueError("预览只接受当前时段的配置")
                    with CONFIG_LOCK:
                        config = _save_config_locked(payload, persist=False)
                self._json(run_scan(config, only_slots={slot} if slot else None))
            elif path in {"/api/send", "/api/whatsapp/send"}:
                slot = urllib.parse.parse_qs(parsed.query).get("slot", [""])[0]
                if slot not in {"13h", "18h", "21h30"}:
                    raise ValueError("Invalid time slot")
                whatsapp_only = path == "/api/whatsapp/send"
                data = self._read_json()
                result = send_slot_manually(
                    load_config(), slot, whatsapp_only=whatsapp_only,
                    preview_id=str(data.get("preview_id") or ""), retry=data.get("retry") is True,
                )
                if whatsapp_only and result["deliveries"][0]["error"]:
                    raise RuntimeError(result["deliveries"][0]["error"])
                self._json(result)
            elif path == "/api/whatsapp/contacts/resolve":
                self._json(_whatsapp_bridge_request(
                    "POST", "/contacts/resolve", self._read_json(), timeout=30,
                ))
            elif path == "/api/whatsapp/avatars":
                self._json(_whatsapp_bridge_request(
                    "POST", "/avatars", self._read_json(), timeout=30,
                ))
            elif path in {"/api/whatsapp/reconnect", "/api/whatsapp/relogin"}:
                action = path.rsplit("/", 1)[-1]
                self._json(reconnect_whatsapp_bridge(action))
            elif path in {"/api/report", "/api/whatsapp/report"}:
                data = self._read_json()
                self._json({
                    "ok": True,
                    **send_manual_report(
                        str(data.get("kind") or ""),
                        str(data.get("slot") or ""),
                        str(data.get("report_date") or ""),
                        preview=data.get("preview") is True,
                    ),
                })
            elif path == "/api/report/resolve-delivery":
                data = self._read_json()
                resolve_telegram_report(str(data.get("id") or ""), data.get("received"))
                self._json({"ok": True})
            elif path == "/api/telegram/submissions/delete":
                submission_id = str(self._read_json().get("id") or "").strip()
                if not submission_id:
                    raise ValueError("Missing submission id")
                if not delete_submission(submission_id):
                    raise ValueError("填写结果不存在或已删除")
                self._json({"ok": True})
            elif path == "/api/telegram/backups":
                reason = str(self._read_json().get("reason") or "manual")
                self._json({"ok": True, "backup": run_data_backup(reason)})
            elif path == "/api/telegram/backups/restore":
                day = str(self._read_json().get("date") or "").strip()
                self._json({"ok": True, **restore_data_backup(day)})
            elif path == "/api/telegram/submissions/sheet/delete":
                submission_id = str(self._read_json().get("id") or "").strip()
                if not submission_id:
                    raise ValueError("Missing submission id")
                self._json({
                    "ok": True,
                    "submission": delete_submission_from_sheet(submission_id),
                })
            elif path == "/api/telegram/submissions/backfill":
                data = self._read_json()
                submission_id = str(data.get("id") or "").strip()
                if not submission_id:
                    raise ValueError("Missing submission id")
                self._json({"ok": True, "submission": run_submission_backfill(
                    submission_id, force=bool(data.get("force")),
                )})
            elif path == "/api/telegram/submissions/backfill-all":
                ids = self._read_json().get("ids") or []
                if not isinstance(ids, list):
                    raise ValueError("Invalid submission ids")
                self._json({"ok": True, **bulk_backfill_submissions(ids)})
            elif path == "/api/telegram/submissions/attendance/refresh":
                self._refresh_attendance(self._read_json())
            elif path == "/api/telegram/submissions/attendance/transfer":
                data = self._read_json()
                self._json({
                    "ok": True,
                    "submission": transfer_attendance(
                        str(data.get("id") or ""),
                        str(data.get("target_date") or ""),
                        data.get("force") is True,
                    ),
                })
            elif path == "/api/telegram/submissions/update":
                data = self._read_json()
                submission_id = str(data.get("id") or "").strip()
                if not submission_id:
                    raise ValueError("Missing submission id")
                raw_name = str(data.get("name") or "").strip() if "name" in data else None
                self._json({"ok": True, "submission": edit_submission(
                    submission_id,
                    str(data.get("participant_name") or ""),
                    str(data.get("phone") or ""),
                    str(data.get("attendance")) if "attendance" in data else None,
                    data.get("force") is True,
                    raw_name or None,
                )})
            elif path == "/api/telegram/submissions/slot":
                data = self._read_json()
                submission_id = str(data.get("id") or "").strip()
                slot = str(data.get("slot") or "").strip()
                if not submission_id or slot not in {"13h", "18h", "21h30"}:
                    raise ValueError("Invalid submission or time slot")
                record = change_submission_slot(submission_id, slot)
                self._json({"ok": True, "submission": record})
            elif path == "/api/disconnect":
                with TOKEN_LOCK:
                    TOKEN_PATH.unlink(missing_ok=True)
                self._json({"ok": True})
            else:
                self.send_error(404)
        except Exception as error:
            self._json({"ok": False, "error": _redact_secrets(error)[:500]}, 400)

    def log_message(self, *_args) -> None:
        pass


def _migrate_plaintext_secrets_on_startup() -> None:
    """Encrypt legacy plaintext config/token credentials on Windows in place."""
    try:
        with CONFIG_LOCK:
            if CONFIG_PATH.exists():
                raw_cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if security_vault.has_unprotected_config_secrets(raw_cfg):
                    atomic_write_json(CONFIG_PATH, security_vault.protect_config_for_disk(raw_cfg))
                    try:
                        os.chmod(CONFIG_PATH, 0o600)
                    except OSError:
                        pass
                    log("migrated plaintext config secrets to DPAPI storage")
    except Exception as error:
        log(f"config DPAPI migration skipped: {error}")
    try:
        with TOKEN_LOCK:
            if TOKEN_PATH.exists():
                _load_google_token()
    except Exception as error:
        log(f"token DPAPI migration skipped: {error}")


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    _migrate_plaintext_secrets_on_startup()
    config = load_config()
    host, port = config["host"], config["port"]
    # Bind before starting workers so a second copy cannot race on shared data.
    try:
        server = _SingleInstanceHTTPServer((host, port), Handler)
    except OSError as error:
        log(f"startup blocked: local port {port} is already in use: {error}")
        return

    log(f"schedule-desk API listening on http://{host}:{port}")
    restore_form_progress()

    # Do not make the desktop health check wait for WhatsApp, backups, or a
    # stale account directory. The API must answer immediately; slow startup
    # work can finish in the background while the native UI shows its status.
    atexit.register(stop_whatsapp_bridge)
    threading.Thread(target=watch_whatsapp_bridge, name="whatsapp-bridge", daemon=True).start()

    def initialize_runtime() -> None:
        try:
            ensure_daily_backup()
            start_backup_worker()
            start_backfill_retry_worker()
            backfill = backfill_missing_equipes(config)
            if backfill.get("updated"):
                log(
                    f"startup equipe backfill updated={backfill['updated']} "
                    f"unmapped={backfill.get('unmapped', 0)} total={backfill.get('total', 0)}"
                )
            sync_scheduler()
            start_telegram_listener()
        except Exception as error:
            log(f"background startup failed: {error}")

    threading.Thread(target=initialize_runtime, name="runtime-startup", daemon=True).start()
    try:
        server.serve_forever()
    finally:
        server.server_close()
        STOP_EVENT.set()
        TELEGRAM_STOP_EVENT.set()
        BACKFILL_RETRY_STOP.set()
        BACKUP_STOP.set()
        WHATSAPP_BRIDGE_STOP.set()
        stop_whatsapp_bridge()


if __name__ == "__main__":
    main()
