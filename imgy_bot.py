from __future__ import annotations

import asyncio
import contextvars
import inspect
import io
import math
import os
import random
import re
import secrets
import sqlite3
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from html import escape
from pathlib import Path
from urllib.parse import quote

import aiohttp
from aiohttp import web
import httpx
from gradio_client import Client
from telebot import types
from telebot.async_telebot import AsyncTeleBot
from telebot.asyncio_handler_backends import BaseMiddleware, CancelUpdate

# ----------- < Credentials > ---------

BOT_TOKEN = "8789521904:AAFHYeJK2HOspd37jRRg69_k_46rZUhL2Ag"
ADMIN_ID = 5938003450

if not BOT_TOKEN or not ADMIN_ID:
    raise SystemExit("Fill in BOT_TOKEN and ADMIN_ID at the top of the file first.")

# ----------- < Settings > ---------

MODEL_NAME = "lehehroi/Illustrious130_3"
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
MAX_SEED = 2_147_483_647
MAX_BATCH = 10
MAX_HISTORY = 30
MAX_FILE_BYTES = 200_000
MAX_FILE_PROMPTS = 10
PROGRESS_INTERVAL = 2.0
BAR_WIDTH = 12
QUEUE_CODES = ("PENDING", "STARTING", "JOINING_QUEUE", "QUEUED")

PROXY_FILE = Path(__file__).resolve().parent / "proxies.txt"
# Render persistent disk is mounted at /var/data. Locally, keep the database beside the bot.
DATA_DIR = Path("/var/data") if Path("/var/data").exists() else Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("IMGY_DB_PATH", str(DATA_DIR / "imgy.sqlite3")))
INVITE_MAX_USES = 10
INVITE_VALID_DAYS = 7
PROXY_KWARG = "proxy" if "proxy" in inspect.signature(httpx.Client.__init__).parameters else "proxies"
QUOTA_COOLDOWN = 3600
QUOTA_MARGIN = 30
PROXY_COOLDOWN = 600
PROBE_URL = "https://api.ipify.org"
PROBE_TIMEOUT = 12
PROBE_CONCURRENCY = 10
QUOTA_MARKERS = (
    "gpu quota", "exceeded your", "daily usage", "zerogpu", "too many requests", "rate limit",
)
RESET_PATTERN = re.compile(r"try again in\s+(\d+):(\d{2}):(\d{2})", re.IGNORECASE)

DEFAULT_TAGS = ["masterpiece", "best quality"]
DEFAULT_NEGATIVE = (
    "monochrome, (low quality, worst quality:1.2), "
    "very displeasing, 3d, watermark, signature, ugly, poorly drawn,"
)

SIZE_PRESETS = {
    "portrait": (1024, 1216),
    "square": (1024, 1024),
    "landscape": (1216, 1024),
    "wide": (1344, 768),
    "tall": (768, 1344),
}

STYLE_TAGS = [
    "masterpiece", "best quality", "highly detailed", "cinematic lighting",
    "soft lighting", "vibrant colors", "detailed background", "depth of field",
    "anime", "illustration", "sharp focus", "dramatic angle",
]

RANDOM_SUBJECTS = [
    "1girl, long silver hair, red eyes",
    "1boy, messy black hair, hoodie",
    "1girl, twin tails, school uniform",
    "1girl, white dress, sun hat",
    "2girls, back to back, holding swords",
    "1girl, cat ears, oversized sweater",
    "1boy, dark armor, glowing sword",
]
RANDOM_SCENES = [
    "neon city at night, rain",
    "cherry blossom park",
    "abandoned cathedral, dust in the air",
    "snowy mountain village",
    "futuristic train station",
    "flower field at sunset",
    "rooftop, city skyline",
    "underwater ruins, bubbles",
]
RANDOM_LIGHTS = [
    "cinematic lighting", "golden hour", "soft rim light", "moonlight", "volumetric light",
]
RANDOM_EXTRAS = [
    "depth of field", "wide shot", "from below", "looking at viewer", "dynamic pose",
]

# ----------- < Messages > ---------

HELP_TEXT = (
    "<b>🎨 IMGY Bot</b>\n"
    "Send a prompt as a message, or upload a <code>.txt</code> file.\n"
    "Put several prompts in one file by separating them with a line containing only <code>---</code>.\n\n"
    "<b>Generate</b>\n"
    "/again — repeat the last prompt\n"
    "/random — surprise prompt\n"
    "/cancel — stop everything that is running\n\n"
    "<b>Parameters</b>\n"
    "/size — pick a size (or <code>/size 1024x1216</code>)\n"
    "/swap — swap width and height\n"
    "/batch N — images per prompt (1-10)\n"
    "/steps N — inference steps (1-60)\n"
    "/cfg N — guidance scale (1-20)\n"
    "/seed N|random — lock or randomize the seed\n"
    "/neg text|reset|clear — negative prompt\n"
    "/tags — toggle style tags\n"
    "/tag a, b, c — toggle custom tags\n"
    "/lora1 name [weight] — LoRA slot 1, <code>off</code> to disable\n"
    "/lora2 name [weight] — LoRA slot 2\n"
    "/spoiler on|off — send images as spoilers\n\n"
    "<b>Panels</b>\n"
    "/panel — main control panel\n"
    "/admin — administrator panel (admin only)\n"
    "/proxy — IP rotation panel (admin only)\n\n"
    "<b>Info</b>\n"
    "/show — current settings\n"
    "/history — recent prompts\n"
    "/reuse N — restore prompt and settings of a past image\n"
    "/stats — session statistics\n"
    "/reset — restore default settings"
)

COMMAND_MENU = [
    ("panel", "Open the control panel"),
    ("again", "Repeat the last prompt"),
    ("random", "Generate from a random prompt"),
    ("cancel", "Cancel running jobs"),
    ("size", "Pick an image size"),
    ("batch", "Images per prompt"),
    ("tags", "Toggle style tags"),
    ("spoiler", "Toggle spoiler mode"),
    ("show", "Current settings"),
    ("history", "Recent prompts"),
    ("stats", "Session statistics"),
    ("help", "All commands"),
    ("reset", "Restore default settings"),
    ("swap", "Swap image width and height"),
    ("steps", "Set inference steps"),
    ("cfg", "Set guidance scale"),
    ("seed", "Set or randomize seed"),
    ("neg", "Set negative prompt"),
    ("tag", "Toggle custom tags"),
    ("lora1", "Configure LoRA slot 1"),
    ("lora2", "Configure LoRA slot 2"),
]

QUEUED_TEXT = "⏳ <b>Queued</b>\nWaiting for the previous job to finish…"
STARTING_TEXT = "🚀 <b>Starting…</b>"

# ----------- < Errors > ---------


class GenerationError(Exception):
    pass


class GenerationCancelled(Exception):
    pass


# ----------- < Config > ---------


def clamp(value, low, high):
    return max(low, min(high, value))


@dataclass
class Settings:
    negative_prompt: str = DEFAULT_NEGATIVE
    tags: list = field(default_factory=lambda: list(DEFAULT_TAGS))
    seed: int = 0
    randomize_seed: bool = True
    width: int = 1024
    height: int = 1216
    guidance_scale: float = 7.0
    num_inference_steps: int = 28
    lora_name: str = "none"
    lora_weight: float = 0.85
    lora_name2: str = "none"
    lora_weight2: float = 0.5
    batch: int = 1
    spoiler: bool = True

    def normalize(self):
        self.width = clamp(int(self.width), 256, 2048) // 8 * 8
        self.height = clamp(int(self.height), 256, 2048) // 8 * 8
        self.num_inference_steps = clamp(int(self.num_inference_steps), 1, 60)
        self.guidance_scale = clamp(float(self.guidance_scale), 1.0, 20.0)
        self.seed = clamp(int(self.seed), 0, MAX_SEED)
        self.batch = clamp(int(self.batch), 1, MAX_BATCH)
        self.lora_weight = clamp(float(self.lora_weight), 0.0, 2.0)
        self.lora_weight2 = clamp(float(self.lora_weight2), 0.0, 2.0)
        self.lora_name = str(self.lora_name).strip() or "none"
        self.lora_name2 = str(self.lora_name2).strip() or "none"
        self.tags = [str(tag) for tag in self.tags]


@dataclass
class Record:
    raw: str
    prompt: str
    negative_prompt: str
    seed: int
    width: int
    height: int
    guidance_scale: float
    num_inference_steps: int
    lora_name: str
    lora_weight: float
    lora_name2: str
    lora_weight2: float
    elapsed: float
    count: int


@dataclass
class Route:
    label: str
    url: str | None = None
    secrets: tuple = ()
    blocked_until: float = 0.0
    reason: str = ""
    host: str = ""
    exit_ip: str = ""

    @property
    def group(self):
        return self.exit_ip or self.host or self.label

    def remaining(self):
        return max(0.0, self.blocked_until - time.time())

    def is_ready(self):
        return self.remaining() <= 0


class ProxyPool:
    def __init__(self, routes):
        self.routes = routes
        self.index = 0

    @property
    def current(self):
        return self.routes[self.index]

    def ensure_current(self):
        if self.current.is_ready():
            return self.current
        return self.advance()

    def advance(self):
        total = len(self.routes)
        for step in range(1, total + 1):
            candidate = (self.index + step) % total
            if self.routes[candidate].is_ready():
                self.index = candidate
                return self.routes[candidate]
        return None

    def block(self, route, seconds, reason):
        targets = [route]
        if reason == "quota":
            targets = [other for other in self.routes if other.group == route.group]
        for target in targets:
            target.blocked_until = time.time() + seconds
            target.reason = reason

    def proxies(self):
        return self.routes[1:]

    def group_count(self):
        return len({route.group for route in self.proxies()})

    def reset(self):
        for route in self.routes:
            route.blocked_until = 0.0
            route.reason = ""

    def earliest_reset(self):
        return min(route.remaining() for route in self.routes)

    def scrub(self, text):
        for route in self.routes:
            for secret in route.secrets:
                if secret:
                    text = text.replace(secret, "***")
        return text


def load_routes():
    routes = [Route(label="direct")]
    try:
        lines = PROXY_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return routes
    seen = set()
    counts = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or line in seen:
            continue
        parts = line.split(":", 3)
        if len(parts) not in (2, 4) or not parts[1].isdigit():
            continue
        seen.add(line)
        host, port = parts[0], parts[1]
        base = f"{host}:{port}"
        counts[base] = counts.get(base, 0) + 1
        label = base if counts[base] == 1 else f"{base} #{counts[base]}"
        if len(parts) == 4:
            user, password = parts[2], parts[3]
            url = f"http://{quote(user, safe='')}:{quote(password, safe='')}@{base}"
            routes.append(Route(label=label, url=url, secrets=(user, password), host=host))
        else:
            routes.append(Route(label=label, url=f"http://{base}", host=host))
    return routes


class State:
    def __init__(self):
        self.settings = Settings()
        self.history = deque(maxlen=MAX_HISTORY)
        self.last = None
        self.pool = ProxyPool([Route(label="direct")])
        self.clients = {}
        self.rotations = 0
        self.probing = False
        self.session = None
        self.lock = None
        self.client_lock = None
        self.jobs = {}
        self.job_counter = 0
        self.tasks = set()
        self.started_at = time.time()
        self.images_made = 0
        self.busy_seconds = 0.0

    def setup(self):
        self.lock = asyncio.Lock()
        self.client_lock = asyncio.Lock()
        self.pool = ProxyPool(load_routes())


# Shared backend resources; user preferences/history are isolated per Telegram user.
_backend_state = State()
_user_states = {}
_current_user_state = contextvars.ContextVar("imgy_user_state", default=None)
_USER_SCOPED_FIELDS = {
    "settings", "history", "last", "jobs", "job_counter", "started_at",
    "images_made", "busy_seconds",
}


class StateProxy:
    def __getattr__(self, name):
        if name in _USER_SCOPED_FIELDS:
            current = _current_user_state.get()
            if current is not None:
                return getattr(current, name)
        return getattr(_backend_state, name)

    def __setattr__(self, name, value):
        if name in _USER_SCOPED_FIELDS:
            current = _current_user_state.get()
            if current is not None:
                setattr(current, name, value)
                return
        setattr(_backend_state, name, value)


state = StateProxy()
bot = AsyncTeleBot(BOT_TOKEN, parse_mode="HTML")
BOT_USERNAME = ""

# ----------- < Helpers > ---------


def esc(text):
    return escape(str(text), quote=False)


def swallow(future):
    if not future.cancelled():
        future.exception()


def launch(coroutine):
    task = asyncio.ensure_future(coroutine)
    state.tasks.add(task)
    task.add_done_callback(state.tasks.discard)
    return task


def command_args(message):
    parts = (message.text or "").split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


def shorten(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def compose_prompt(text, tags):
    base = text.strip().strip(",").strip()
    lowered = base.lower()
    extra = [tag for tag in tags if tag.lower() not in lowered]
    return ", ".join(part for part in [*extra, base] if part)


def build_params(settings, prompt):
    return {
        "prompt": prompt,
        "negative_prompt": settings.negative_prompt.strip(),
        "seed": settings.seed,
        "randomize_seed": settings.randomize_seed,
        "width": settings.width,
        "height": settings.height,
        "guidance_scale": float(settings.guidance_scale),
        "num_inference_steps": int(settings.num_inference_steps),
        "lora_name": settings.lora_name,
        "lora_weight": float(settings.lora_weight),
        "lora_name2": settings.lora_name2,
        "lora_weight2": float(settings.lora_weight2),
    }


def parse_size(text):
    key = text.strip().lower()
    if key in SIZE_PRESETS:
        return SIZE_PRESETS[key]
    numbers = re.findall(r"\d+", key)
    if len(numbers) == 2:
        return int(numbers[0]), int(numbers[1])
    return None


def decode_text(raw):
    return raw.decode("utf-8-sig", errors="replace")


def split_prompts(text):
    chunks = re.split(r"(?m)^\s*-{3,}\s*$", text)
    prompts = [" ".join(chunk.split()) for chunk in chunks]
    return [prompt for prompt in prompts if prompt]


def random_prompt():
    parts = [
        random.choice(RANDOM_SUBJECTS),
        random.choice(RANDOM_SCENES),
        random.choice(RANDOM_LIGHTS),
        random.choice(RANDOM_EXTRAS),
    ]
    return ", ".join(parts)


def format_duration(seconds):
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def progress_text(headline, fraction, detail, started, number, total):
    percent = int(clamp(fraction, 0.0, 1.0) * 100)
    filled = round(percent / 100 * BAR_WIDTH)
    bar = "▰" * filled + "▱" * (BAR_WIDTH - filled)
    lines = [f"<b>{headline}</b>"]
    if total > 1:
        lines.append(f"📝 Prompt {number}/{total}")
    lines.append(f"<code>{bar} {percent:>3}%</code>")
    lines.append(f"{detail}  ·  ⏱ {time.monotonic() - started:.0f}s")
    lines.append(f"🌐 <code>{esc(state.pool.current.label)}</code>")
    return "\n".join(lines)


def settings_text():
    s = state.settings
    seed = f"{s.seed} (random)" if s.randomize_seed else f"{s.seed} (locked)"
    lines = [
        "<b>⚙️ Current settings</b>",
        f"📐 Size: <code>{s.width}×{s.height}</code>",
        f"🪜 Steps: <code>{s.num_inference_steps}</code>  ·  🎚 CFG: <code>{s.guidance_scale:g}</code>",
        f"🌱 Seed: <code>{seed}</code>",
        f"🖼 Batch: <code>{s.batch}</code>  ·  🙈 Spoiler: <code>{'on' if s.spoiler else 'off'}</code>",
        f"🏷 Tags: {esc(', '.join(s.tags) or '(none)')}",
        f"🚫 Negative: {esc(shorten(s.negative_prompt, 90) or '(empty)')}",
        f"🧩 LoRA 1: <code>{esc(s.lora_name)}</code> ({s.lora_weight:.2f})",
        f"🧩 LoRA 2: <code>{esc(s.lora_name2)}</code> ({s.lora_weight2:.2f})",
    ]
    return "\n".join(lines)


def build_caption(record, seeds):
    shown = ", ".join(str(seed) for seed in seeds[:4]) + ("…" if len(seeds) > 4 else "")
    prompt = record.raw if len(record.raw) <= 500 else record.raw[:497] + "..."
    return (
        f"<blockquote expandable>{esc(prompt)}</blockquote>\n"
        f"🌱 <code>{shown}</code>  ·  📐 {record.width}×{record.height}  ·  ⏱ {record.elapsed:.1f}s"
    )


def panel_text():
    s = state.settings
    jobs = len(state.jobs)
    status = f"🔥 {jobs} job(s) running" if jobs else "🟢 Idle"
    last = esc(shorten(state.last.raw, 80)) if state.last else "—"
    return (
        "🎛 <b>IMGY Control Panel</b>\n"
        f"{status}\n"
        f"🌐 Route: <code>{esc(state.pool.current.label)}</code>\n"
        f"📐 <code>{s.width}×{s.height}</code>  ·  🖼 Batch <code>{s.batch}</code>  ·  "
        f"🙈 Spoiler <code>{'on' if s.spoiler else 'off'}</code>\n"
        f"📝 Last: {last}\n\n"
        "Send a prompt or upload a <code>.txt</code> file to generate."
    )


def stats_text():
    average = state.busy_seconds / state.images_made if state.images_made else 0.0
    lines = [
        "<b>📊 Session stats</b>",
        f"⏳ Uptime: <code>{format_duration(time.time() - state.started_at)}</code>",
        f"🖼 Images made: <code>{state.images_made}</code>",
        f"⏱ Average per image: <code>{average:.1f}s</code>",
        f"🗂 Prompts in history: <code>{len(state.history)}</code>",
        f"🔄 Active jobs: <code>{len(state.jobs)}</code>",
        f"🔀 IP rotations: <code>{state.rotations}</code>",
        f"🌐 Current route: <code>{esc(state.pool.current.label)}</code>",
    ]
    return "\n".join(lines)


def proxy_text():
    pool = state.pool
    proxies = pool.proxies()
    tested = any(route.exit_ip for route in proxies)
    blocked = [route for route in pool.routes if not route.is_ready()]
    ready = sum(1 for route in proxies if route.is_ready())
    lines = [
        "<b>🌐 IP rotation</b>",
        f"Proxies: <code>{len(proxies)}</code> + direct  ·  Rotations: <code>{state.rotations}</code>",
        f"Unique IPs: <code>{pool.group_count()}</code> "
        f"({'verified by test' if tested else 'assumed from host, run Test IPs'})",
        "",
        f"🟢 Active: <code>{esc(pool.current.label)}</code>"
        + (f" → <code>{esc(pool.current.exit_ip)}</code>" if pool.current.exit_ip else ""),
        f"⚪ Ready proxies: <code>{ready}</code>  ·  🔴 Blocked: <code>{len(blocked)}</code>",
    ]
    if blocked:
        lines.append("")
    for route in blocked[:12]:
        lines.append(f"🔴 <code>{esc(route.label)}</code> — {route.reason} · {format_duration(route.remaining())} left")
    if len(blocked) > 12:
        lines.append(f"… and {len(blocked) - 12} more")
    if not proxies:
        lines.append("\nNo proxies loaded. Put <code>proxies.txt</code> next to the bot and press Reload.")
    return "\n".join(lines)


def history_view():
    if not state.history:
        return None
    lines = ["<b>🕘 Recent prompts</b>"]
    shown = list(state.history)[:10]
    for index, record in enumerate(shown, start=1):
        lines.append(
            f"\n<b>{index}.</b> 🌱 <code>{record.seed}</code> · {record.width}×{record.height}\n"
            f"{esc(shorten(record.raw, 110))}"
        )
    lines.append("\nTap a number to restore its prompt and settings.")
    return "\n".join(lines), history_keyboard(len(shown))


def blob_file(blob, index):
    stream = io.BytesIO(blob)
    stream.name = f"image_{index}.png"
    return stream


async def reply(message, text, markup=None):
    return await bot.send_message(message.chat.id, text, reply_markup=markup)


# ----------- < Keyboards > ---------


def button(text, data):
    return types.InlineKeyboardButton(text, callback_data=data)


def cancel_keyboard(job_id):
    markup = types.InlineKeyboardMarkup()
    markup.row(button("❌ Cancel", f"gen:cancel:{job_id}"))
    return markup


def result_keyboard():
    lock_label = "🔒 Lock seed" if state.settings.randomize_seed else "🔓 Unlock seed"
    markup = types.InlineKeyboardMarkup()
    markup.row(button("🔁 Again", "gen:again"), button(lock_label, "gen:lock"))
    markup.row(button("⚙️ Settings", "menu:open"))
    return markup


def settings_keyboard():
    s = state.settings
    markup = types.InlineKeyboardMarkup()
    markup.row(button("📐 Size", "menu:size"), button("🏷 Tags", "menu:tags"))
    markup.row(button(f"🙈 Spoiler: {'ON' if s.spoiler else 'OFF'}", "set:spoiler"))
    markup.row(
        button("➖", "set:batch-"),
        button(f"🖼 Batch {s.batch}", "set:noop"),
        button("➕", "set:batch+"),
    )
    markup.row(button("🎛 Panel", "panel:open"))
    return markup


def panel_keyboard(is_admin=False):
    markup = types.InlineKeyboardMarkup()
    markup.row(button("🎲 Random", "panel:random"), button("🔁 Again", "gen:again"))
    markup.row(button("📐 Size", "menu:size"), button("🏷 Tags", "menu:tags"))
    markup.row(button("⚙️ Settings", "menu:main"), button("🕘 History", "panel:history"))
    if is_admin:
        markup.row(button("🌐 Proxy", "panel:proxy"), button("📊 Stats", "panel:stats"))
        markup.row(button("🛠 Admin panel", "admin:open"))
    else:
        markup.row(button("📊 Stats", "panel:stats"))
    markup.row(button("🛑 Cancel all", "panel:cancel"))
    return markup


def admin_keyboard():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.row(button("🔗 Create invite link", "admin:invite"))
    markup.row(button("👥 Users", "admin:users"), button("📊 Bot stats", "admin:stats"))
    markup.row(button("🚫 Revoke latest link", "admin:revoke"))
    markup.row(button("⬅️ User panel", "panel:open"))
    return markup


def proxy_keyboard():
    markup = types.InlineKeyboardMarkup()
    markup.row(button("🔀 Switch IP", "proxy:switch"), button("🧪 Test IPs", "proxy:test"))
    markup.row(button("♻️ Reset cooldowns", "proxy:reset"), button("📥 Reload file", "proxy:reload"))
    markup.row(button("🔃 Refresh", "proxy:refresh"), button("⬅️ Panel", "panel:open"))
    return markup


def history_keyboard(count):
    markup = types.InlineKeyboardMarkup(row_width=5)
    markup.add(*[button(f"♻️ {index}", f"hist:{index}") for index in range(1, count + 1)])
    return markup


def size_keyboard():
    current = (state.settings.width, state.settings.height)
    markup = types.InlineKeyboardMarkup(row_width=2)
    buttons = []
    for name, (width, height) in SIZE_PRESETS.items():
        mark = "✅ " if (width, height) == current else ""
        buttons.append(button(f"{mark}{name} {width}×{height}", f"size:{name}"))
    markup.add(*buttons)
    markup.row(button(f"🔄 Swap  ({current[0]}×{current[1]})", "size:swap"))
    markup.row(button("⬅️ Back", "menu:main"))
    return markup


def tags_keyboard():
    active = state.settings.tags
    markup = types.InlineKeyboardMarkup(row_width=2)
    buttons = []
    for index, tag in enumerate(STYLE_TAGS):
        mark = "✅" if tag in active else "▫️"
        buttons.append(button(f"{mark} {tag}", f"tag:{index}"))
    markup.add(*buttons)
    markup.row(button("🧹 Clear", "tag:clear"), button("♻️ Reset", "tag:reset"))
    markup.row(button("⬅️ Back", "menu:main"))
    return markup


# ----------- < Access Control > ---------


def db_connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=20)
    connection.row_factory = sqlite3.Row
    return connection


@contextmanager
def db_session():
    conn = db_connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_access_db():
    with db_session() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
            joined_at REAL NOT NULL, invited_by INTEGER
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS invites (
            token TEXT PRIMARY KEY, created_at REAL NOT NULL, created_by INTEGER NOT NULL,
            max_uses INTEGER NOT NULL, used_count INTEGER NOT NULL DEFAULT 0,
            expires_at REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0
        )""")


def user_is_allowed(user_id):
    if user_id == ADMIN_ID:
        return True
    with db_session() as conn:
        return conn.execute("SELECT 1 FROM users WHERE user_id=?", (user_id,)).fetchone() is not None


def redeem_invite(token, user):
    if not token or len(token) > 80:
        return False
    now = time.time()
    with db_session() as conn:
        invite = conn.execute(
            "SELECT * FROM invites WHERE token=? AND revoked=0 AND expires_at>? AND used_count<max_uses",
            (token, now),
        ).fetchone()
        if invite is None:
            return False
        conn.execute(
            "INSERT OR IGNORE INTO users(user_id, username, first_name, joined_at, invited_by) VALUES(?,?,?,?,?)",
            (user.id, user.username or "", user.first_name or "", now, invite["created_by"]),
        )
        # Count each Telegram account only once; repeated /start does not consume another use.
        exists_before = conn.execute("SELECT 1 FROM users WHERE user_id=?", (user.id,)).fetchone()
        # INSERT OR IGNORE has already happened, so check whether this account was newly recorded
        # using its joined_at value from this exact redemption.
        row = conn.execute("SELECT joined_at FROM users WHERE user_id=?", (user.id,)).fetchone()
        if row and abs(row["joined_at"] - now) < 0.01:
            conn.execute("UPDATE invites SET used_count=used_count+1 WHERE token=?", (token,))
        return True


def create_invite():
    token = secrets.token_urlsafe(9)
    now = time.time()
    with db_session() as conn:
        conn.execute(
            "INSERT INTO invites(token,created_at,created_by,max_uses,used_count,expires_at,revoked) VALUES(?,?,?,?,?,?,0)",
            (token, now, ADMIN_ID, INVITE_MAX_USES, 0, now + INVITE_VALID_DAYS * 86400),
        )
    return token


def revoke_latest_invite():
    with db_session() as conn:
        row = conn.execute("SELECT token FROM invites WHERE revoked=0 ORDER BY created_at DESC LIMIT 1").fetchone()
        if not row:
            return False
        conn.execute("UPDATE invites SET revoked=1 WHERE token=?", (row["token"],))
        return True


def admin_users_text():
    with db_session() as conn:
        total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        rows = conn.execute("SELECT user_id,username,first_name,joined_at FROM users ORDER BY joined_at DESC LIMIT 20").fetchall()
    lines = [f"<b>👥 Authorized users: {total}</b>", ""]
    for row in rows:
        label = ("@" + row["username"]) if row["username"] else row["first_name"] or "Telegram user"
        lines.append(f"• <code>{row['user_id']}</code> — {esc(label)}")
    if not rows:
        lines.append("No users have joined through an invite yet.")
    return "\n".join(lines)


def admin_stats_text():
    with db_session() as conn:
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        active_invites = conn.execute("SELECT COUNT(*) FROM invites WHERE revoked=0 AND expires_at>? AND used_count<max_uses", (time.time(),)).fetchone()[0]
        total_invites = conn.execute("SELECT COUNT(*) FROM invites").fetchone()[0]
    return ("<b>🛠 IMGY Admin Statistics</b>\n"
            f"👥 Authorized users: <code>{users}</code>\n"
            f"🔗 Active invite links: <code>{active_invites}</code>\n"
            f"🧾 Total links created: <code>{total_invites}</code>\n"
            f"🖼 Images in this process: <code>{state.images_made}</code>")


class UserStateMiddleware(BaseMiddleware):
    """Give every Telegram user their own settings, history and active-job list."""

    def __init__(self):
        self.update_types = ["message", "callback_query"]

    async def pre_process(self, message, data):
        user = getattr(message, "from_user", None)
        if user is None:
            return
        is_message = hasattr(message, "text") or hasattr(message, "content_type")
        if not user_is_allowed(user.id):
            # Let /start reach the invite validator; all other messages/callbacks are blocked.
            if is_message and (getattr(message, "text", "") or "").split(maxsplit=1)[0].split("@")[0] == "/start":
                return
            if hasattr(message, "data"):
                try:
                    await bot.answer_callback_query(message.id, "Access requires an invite link.", show_alert=True)
                except Exception:
                    pass
            else:
                try:
                    await bot.send_message(message.chat.id, "🔒 <b>Private access</b>\nThis bot is invite-only. Ask the administrator for a valid invitation link.")
                except Exception:
                    pass
            return CancelUpdate()
        user_state = _user_states.setdefault(user.id, State())
        data["_imgy_state_token"] = _current_user_state.set(user_state)

    async def post_process(self, message, data, exception):
        token = data.pop("_imgy_state_token", None)
        if token is not None:
            _current_user_state.reset(token)


# ----------- < Progress View > ---------


class ProgressView:
    def __init__(self, chat_id, job_id):
        self.chat_id = chat_id
        self.job_id = job_id
        self.message_id = None
        self.last_text = ""
        self.started = time.monotonic()

    async def open(self, text):
        sent = await bot.send_message(self.chat_id, text, reply_markup=cancel_keyboard(self.job_id))
        self.message_id = sent.message_id
        self.last_text = text

    async def show(self, text):
        if self.message_id is None or text == self.last_text:
            return
        try:
            await bot.edit_message_text(
                text, self.chat_id, self.message_id, reply_markup=cancel_keyboard(self.job_id)
            )
            self.last_text = text
        except Exception:
            pass

    async def finish(self, text):
        if self.message_id is None:
            return
        try:
            await bot.edit_message_text(text, self.chat_id, self.message_id)
        except Exception:
            pass

    async def remove(self):
        if self.message_id is None:
            return
        try:
            await bot.delete_message(self.chat_id, self.message_id)
        except Exception:
            pass


def make_reporter(view, index, count, number, total):
    async def report(fraction, detail):
        overall = (index + fraction) / count
        headline = "🎨 Creating your image" if count == 1 else f"🎨 Creating image {index + 1} of {count}"
        await view.show(progress_text(headline, overall, detail, view.started, number, total))

    return report


# ----------- < Backend > ---------


async def get_client():
    route = state.pool.current
    async with state.client_lock:
        client = state.clients.get(route.url or route.label)
        if client is None:
            options = {"verbose": False, "download_files": False}
            if route.url:
                options["httpx_kwargs"] = {PROXY_KWARG: route.url}
            client = await asyncio.to_thread(lambda: Client(MODEL_NAME, **options))
            state.clients[route.url or route.label] = client
        return client


async def race(future, cancel):
    future.add_done_callback(swallow)
    waiter = asyncio.ensure_future(cancel.wait())
    done, _ = await asyncio.wait({future, waiter}, return_when=asyncio.FIRST_COMPLETED)
    if future in done:
        waiter.cancel()
        return future.result()
    raise GenerationCancelled()


def read_job_progress(job, started, steps):
    elapsed = time.monotonic() - started
    try:
        status = job.status()
    except Exception:
        status = None
    code = getattr(getattr(status, "code", None), "name", "")
    if code in QUEUE_CODES:
        rank = getattr(status, "rank", None)
        size = getattr(status, "queue_size", None)
        if rank is not None and size:
            return 0.03, f"🕒 Queue position {rank + 1} of {size}"
        return 0.03, "🕒 Waiting for a free slot"
    units = getattr(status, "progress_data", None) or []
    for unit in reversed(units):
        index = getattr(unit, "index", None)
        length = getattr(unit, "length", None)
        if index is not None and length:
            return 0.08 + 0.84 * min(index / length, 1.0), f"🎨 Step {index}/{length}"
    tau = max(steps * 0.45, 4.0)
    return 0.08 + 0.84 * (1 - math.exp(-elapsed / tau)), "🎨 Generating"


async def run_inference(client, params, cancel, report):
    job = await asyncio.to_thread(lambda: client.submit(**params, api_name="/infer"))
    result_task = asyncio.ensure_future(asyncio.to_thread(job.result))
    result_task.add_done_callback(swallow)
    waiter = asyncio.ensure_future(cancel.wait())
    started = time.monotonic()
    try:
        while not result_task.done():
            if cancel.is_set():
                try:
                    job.cancel()
                except Exception:
                    pass
                raise GenerationCancelled()
            fraction, detail = read_job_progress(job, started, params["num_inference_steps"])
            await report(fraction, detail)
            await asyncio.wait(
                {result_task, waiter},
                timeout=PROGRESS_INTERVAL,
                return_when=asyncio.FIRST_COMPLETED,
            )
    finally:
        waiter.cancel()
    return result_task.result()


def collect_sources(result):
    found = []

    def walk(item):
        if isinstance(item, dict):
            for value in item.values():
                walk(value)
        elif isinstance(item, (list, tuple)):
            for value in item:
                walk(value)
        elif isinstance(item, str):
            if item.startswith(("http://", "https://")):
                found.append(item)
                return
            try:
                path = Path(item)
                if path.suffix.lower() in IMAGE_SUFFIXES and path.is_file():
                    found.append(str(path))
            except (OSError, ValueError):
                pass

    walk(result)
    return list(dict.fromkeys(found))


async def fetch_images(sources):
    blobs = []
    for source in sources:
        if source.startswith(("http://", "https://")):
            async with state.session.get(source) as response:
                response.raise_for_status()
                blobs.append(await response.read())
        else:
            path = Path(source)
            blobs.append(path.read_bytes())
            path.unlink(missing_ok=True)
    return blobs


async def probe_route(route):
    timeout = aiohttp.ClientTimeout(total=PROBE_TIMEOUT)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(PROBE_URL, proxy=route.url) as response:
                text = (await response.text()).strip()
    except Exception:
        return False
    if not re.fullmatch(r"[0-9a-fA-F:.]{7,45}", text):
        return False
    route.exit_ip = text
    return True


async def probe_all():
    gate = asyncio.Semaphore(PROBE_CONCURRENCY)

    async def check(route):
        async with gate:
            return route, await probe_route(route)

    outcomes = await asyncio.gather(*(check(route) for route in state.pool.proxies()))
    failed = 0
    for route, reachable in outcomes:
        if not reachable:
            failed += 1
            state.pool.block(route, PROXY_COOLDOWN, "unreachable")
    return len(outcomes) - failed, failed


def classify_failure(exc):
    text = str(exc).lower()
    if any(marker in text for marker in QUOTA_MARKERS):
        match = RESET_PATTERN.search(text)
        if match:
            hours, minutes, seconds = (int(value) for value in match.groups())
            return "quota", hours * 3600 + minutes * 60 + seconds + QUOTA_MARGIN
        return "quota", QUOTA_COOLDOWN
    network_errors = (
        httpx.ProxyError, httpx.ConnectError, httpx.ConnectTimeout,
        httpx.ReadTimeout, httpx.RemoteProtocolError,
    )
    if isinstance(exc, network_errors) or "proxy" in text:
        return "proxy", PROXY_COOLDOWN
    return None


def exhausted_error():
    wait = format_duration(state.pool.earliest_reset())
    return GenerationError(f"Every route is out of quota. The earliest one resets in about {wait}.")


async def rotate_route(exc, view):
    failure = classify_failure(exc)
    if failure is None:
        return False
    kind, seconds = failure
    pool = state.pool
    failed = pool.current
    pool.block(failed, seconds, kind)
    state.clients.pop(failed.url or failed.label, None)
    state.rotations += 1
    route = pool.advance()
    if route is None:
        raise exhausted_error()
    title = "GPU quota reached" if kind == "quota" else "Proxy failed"
    await bot.send_message(
        view.chat_id,
        f"🔀 <b>{title}</b> on <code>{esc(failed.label)}</code>\n"
        f"Switching to <code>{esc(route.label)}</code> and continuing…",
    )
    return True


async def acquire_client(view, cancel):
    while True:
        try:
            return await race(asyncio.ensure_future(get_client()), cancel)
        except GenerationCancelled:
            raise
        except Exception as exc:
            if not await rotate_route(exc, view):
                raise


def extract_seed(result, fallback):
    if isinstance(result, (list, tuple)):
        for item in reversed(result):
            if isinstance(item, (int, float)) and not isinstance(item, bool):
                return int(item)
    return int(fallback)


# ----------- < Delivery > ---------


async def send_chunk(chat_id, chunk, caption, offset):
    spoiler = state.settings.spoiler
    if len(chunk) == 1:
        await bot.send_photo(
            chat_id,
            blob_file(chunk[0], offset),
            caption=caption,
            has_spoiler=spoiler,
        )
        return
    media = []
    for index, blob in enumerate(chunk):
        media.append(
            types.InputMediaPhoto(
                blob_file(blob, offset + index),
                caption=caption if index == 0 else None,
                parse_mode="HTML",
                has_spoiler=spoiler,
            )
        )
    await bot.send_media_group(chat_id, media)


async def send_results(chat_id, blobs, caption, keyboard):
    await bot.send_chat_action(chat_id, "upload_photo")
    if len(blobs) == 1 and keyboard is not None:
        await bot.send_photo(
            chat_id,
            blob_file(blobs[0], 0),
            caption=caption,
            has_spoiler=state.settings.spoiler,
            reply_markup=keyboard,
        )
        return
    for start in range(0, len(blobs), 10):
        chunk = blobs[start:start + 10]
        await send_chunk(chat_id, chunk, caption if start == 0 else None, start)
    if keyboard is not None:
        await bot.send_message(chat_id, f"✅ <b>{len(blobs)} images ready</b>", reply_markup=keyboard)


# ----------- < Generation Flow > ---------


async def generate_prompt(chat_id, view, cancel, text, number, total):
    settings = state.settings
    count = settings.batch
    base = build_params(settings, compose_prompt(text, settings.tags))

    if state.pool.ensure_current() is None:
        raise exhausted_error()

    await view.show(
        progress_text("🔌 Connecting to the model", 0.0, "Warming up the Space", view.started, number, total)
    )
    client = await acquire_client(view, cancel)

    blobs = []
    seeds = []
    started = time.monotonic()

    for index in range(count):
        step = dict(base)
        if not step["randomize_seed"]:
            step["seed"] = min(step["seed"] + index, MAX_SEED)

        report = make_reporter(view, index, count, number, total)
        while True:
            try:
                result = await run_inference(client, step, cancel, report)
                break
            except GenerationCancelled:
                raise
            except Exception as exc:
                if not await rotate_route(exc, view):
                    raise
                client = await acquire_client(view, cancel)
        sources = collect_sources(result)
        if not sources:
            raise GenerationError("The model returned no image.")
        blobs.extend(await fetch_images(sources))
        seeds.append(extract_seed(result, step["seed"]))

    await view.show(progress_text("📤 Uploading", 0.97, "Sending to Telegram", view.started, number, total))

    elapsed = time.monotonic() - started
    record = Record(
        raw=text,
        prompt=base["prompt"],
        negative_prompt=base["negative_prompt"],
        seed=seeds[0],
        width=base["width"],
        height=base["height"],
        guidance_scale=base["guidance_scale"],
        num_inference_steps=base["num_inference_steps"],
        lora_name=base["lora_name"],
        lora_weight=base["lora_weight"],
        lora_name2=base["lora_name2"],
        lora_weight2=base["lora_weight2"],
        elapsed=elapsed,
        count=len(blobs),
    )
    state.last = record
    state.history.appendleft(record)
    state.images_made += len(blobs)
    state.busy_seconds += elapsed

    keyboard = result_keyboard() if number == total else None
    await send_results(chat_id, blobs, build_caption(record, seeds), keyboard)


async def process_prompts(chat_id, texts):
    state.job_counter += 1
    job_id = state.job_counter
    cancel = asyncio.Event()
    state.jobs[job_id] = cancel
    view = ProgressView(chat_id, job_id)
    try:
        await view.open(QUEUED_TEXT if state.lock.locked() else STARTING_TEXT)
        async with state.lock:
            if cancel.is_set():
                raise GenerationCancelled()
            for number, text in enumerate(texts, start=1):
                await generate_prompt(chat_id, view, cancel, text, number, len(texts))
        await view.remove()
    except GenerationCancelled:
        await view.finish("🛑 <b>Cancelled</b>")
    except Exception as exc:
        reason = state.pool.scrub(str(exc) or exc.__class__.__name__)
        await view.finish(f"❌ <b>Generation failed</b>\n<code>{esc(reason[:600])}</code>")
    finally:
        state.jobs.pop(job_id, None)


def cancel_jobs(job_id=None):
    if job_id is None:
        targets = list(state.jobs.values())
    else:
        targets = [state.jobs[job_id]] if job_id in state.jobs else []
    for event in targets:
        event.set()
    return len(targets)


# ----------- < General Commands > ---------


@bot.message_handler(commands=["start"])
async def cmd_start(message):
    user = message.from_user
    if user is None:
        return
    if user.id != ADMIN_ID and not user_is_allowed(user.id):
        parts = (message.text or "").split(maxsplit=1)
        invite_token = parts[1].strip() if len(parts) > 1 else ""
        if not redeem_invite(invite_token, user):
            await reply(message, "🔒 <b>Private access</b>\nYou need a valid invitation link from the bot administrator to use IMGY.")
            return
        await reply(message, "✅ Your invitation was accepted. Welcome to IMGY!")
    await reply(message, panel_text(), panel_keyboard(is_admin=(user.id == ADMIN_ID)))


@bot.message_handler(commands=["panel", "menu"])
async def cmd_panel(message):
    is_admin = bool(message.from_user and message.from_user.id == ADMIN_ID)
    await reply(message, panel_text(), panel_keyboard(is_admin=is_admin))


@bot.message_handler(commands=["admin"])
async def cmd_admin(message):
    if not message.from_user or message.from_user.id != ADMIN_ID:
        await reply(message, "🔒 Admin only.")
        return
    await reply(message, "<b>🛠 IMGY Admin Panel</b>\nManage invitations and authorized users.", admin_keyboard())


@bot.message_handler(commands=["help"])
async def cmd_help(message):
    await reply(message, HELP_TEXT)


@bot.message_handler(commands=["proxy", "proxies"])
async def cmd_proxy(message):
    if not message.from_user or message.from_user.id != ADMIN_ID:
        await reply(message, "🔒 This control panel is available only to the bot admin.")
        return
    await reply(message, proxy_text(), proxy_keyboard())


@bot.message_handler(commands=["again", "a"])
async def cmd_again(message):
    if state.last is None:
        await reply(message, "Nothing to repeat yet. Send a prompt first.")
        return
    launch(process_prompts(message.chat.id, [state.last.raw]))


@bot.message_handler(commands=["random", "r"])
async def cmd_random(message):
    prompt = random_prompt()
    await reply(message, f"🎲 <code>{esc(prompt)}</code>")
    launch(process_prompts(message.chat.id, [prompt]))


@bot.message_handler(commands=["cancel"])
async def cmd_cancel(message):
    count = cancel_jobs()
    await reply(message, f"🛑 Cancelling {count} job(s)…" if count else "No running jobs.")


@bot.message_handler(commands=["show", "settings"])
async def cmd_show(message):
    await reply(message, settings_text(), settings_keyboard())


@bot.message_handler(commands=["stats"])
async def cmd_stats(message):
    await reply(message, stats_text())


@bot.message_handler(commands=["reset"])
async def cmd_reset(message):
    state.settings = Settings()
    await reply(message, "♻️ Settings restored to defaults.")


# ----------- < Parameter Commands > ---------


async def set_number(message, attr, cast, low, high, label):
    argument = command_args(message)
    if not argument:
        await reply(message, f"{label} = <code>{getattr(state.settings, attr)}</code>")
        return
    try:
        value = cast(argument.split()[0])
    except ValueError:
        await reply(message, f"❌ {label} must be a number.")
        return
    setattr(state.settings, attr, clamp(value, low, high))
    state.settings.normalize()
    await reply(message, f"✅ {label} = <code>{getattr(state.settings, attr)}</code>")


async def set_lora(message, name_attr, weight_attr, label):
    parts = command_args(message).split()
    settings = state.settings
    if not parts:
        await reply(
            message,
            f"{label} = <code>{esc(getattr(settings, name_attr))}</code> ({getattr(settings, weight_attr):.2f})",
        )
        return
    if parts[0].lower() in ("off", "none", "clear"):
        setattr(settings, name_attr, "none")
        settings.normalize()
        await reply(message, f"✅ {label} disabled.")
        return
    weight = None
    if len(parts) > 1:
        try:
            weight = float(parts[-1])
            parts = parts[:-1]
        except ValueError:
            weight = None
    setattr(settings, name_attr, " ".join(parts))
    if weight is not None:
        setattr(settings, weight_attr, weight)
    settings.normalize()
    await reply(
        message,
        f"✅ {label} = <code>{esc(getattr(settings, name_attr))}</code> ({getattr(settings, weight_attr):.2f})",
    )


@bot.message_handler(commands=["size"])
async def cmd_size(message):
    argument = command_args(message)
    if not argument:
        await reply(message, "📐 <b>Choose a size</b>", size_keyboard())
        return
    size = parse_size(argument)
    if size is None:
        await reply(message, "❌ Usage: <code>/size portrait</code> or <code>/size 1024x1216</code>")
        return
    state.settings.width, state.settings.height = size
    state.settings.normalize()
    await reply(message, f"✅ Size = <code>{state.settings.width}×{state.settings.height}</code>")


@bot.message_handler(commands=["swap"])
async def cmd_swap(message):
    state.settings.width, state.settings.height = state.settings.height, state.settings.width
    state.settings.normalize()
    await reply(message, f"✅ Size = <code>{state.settings.width}×{state.settings.height}</code>")


@bot.message_handler(commands=["batch", "n"])
async def cmd_batch(message):
    await set_number(message, "batch", int, 1, MAX_BATCH, "Batch")


@bot.message_handler(commands=["steps"])
async def cmd_steps(message):
    await set_number(message, "num_inference_steps", int, 1, 60, "Steps")


@bot.message_handler(commands=["cfg"])
async def cmd_cfg(message):
    await set_number(message, "guidance_scale", float, 1.0, 20.0, "Guidance")


@bot.message_handler(commands=["seed"])
async def cmd_seed(message):
    settings = state.settings
    argument = command_args(message)
    if not argument:
        mode = "random" if settings.randomize_seed else "locked"
        await reply(message, f"🌱 Seed = <code>{settings.seed}</code> ({mode})")
        return
    if argument.split()[0].lower() in ("random", "r", "off"):
        settings.randomize_seed = True
        await reply(message, "✅ Seed = random")
        return
    try:
        value = int(argument.split()[0])
    except ValueError:
        await reply(message, "❌ Usage: <code>/seed 12345</code> or <code>/seed random</code>")
        return
    settings.seed = clamp(value, 0, MAX_SEED)
    settings.randomize_seed = False
    await reply(message, f"🔒 Seed locked = <code>{settings.seed}</code>")


@bot.message_handler(commands=["neg"])
async def cmd_neg(message):
    argument = command_args(message)
    settings = state.settings
    if not argument:
        await reply(message, f"🚫 <code>{esc(settings.negative_prompt or '(empty)')}</code>")
        return
    if argument.lower() == "reset":
        settings.negative_prompt = DEFAULT_NEGATIVE
    elif argument.lower() == "clear":
        settings.negative_prompt = ""
    else:
        settings.negative_prompt = argument
    await reply(message, "✅ Negative prompt updated.")


@bot.message_handler(commands=["tags"])
async def cmd_tags(message):
    await reply(message, "🏷 <b>Style tags</b>\nTap to toggle.", tags_keyboard())


@bot.message_handler(commands=["tag"])
async def cmd_tag(message):
    argument = command_args(message)
    settings = state.settings
    if not argument:
        await reply(message, "🏷 <b>Style tags</b>\nTap to toggle.", tags_keyboard())
        return
    if argument.lower() == "clear":
        settings.tags = []
    elif argument.lower() == "reset":
        settings.tags = list(DEFAULT_TAGS)
    else:
        for item in [part.strip() for part in argument.split(",") if part.strip()]:
            if item.isdigit() and 1 <= int(item) <= len(STYLE_TAGS):
                item = STYLE_TAGS[int(item) - 1]
            if item in settings.tags:
                settings.tags.remove(item)
            else:
                settings.tags.append(item)
    await reply(message, f"✅ Tags = {esc(', '.join(settings.tags) or '(none)')}")


@bot.message_handler(commands=["lora1"])
async def cmd_lora1(message):
    await set_lora(message, "lora_name", "lora_weight", "LoRA 1")


@bot.message_handler(commands=["lora2"])
async def cmd_lora2(message):
    await set_lora(message, "lora_name2", "lora_weight2", "LoRA 2")


@bot.message_handler(commands=["spoiler"])
async def cmd_spoiler(message):
    argument = command_args(message).lower()
    if argument in ("on", "true", "yes", "1"):
        state.settings.spoiler = True
    elif argument in ("off", "false", "no", "0"):
        state.settings.spoiler = False
    elif argument:
        await reply(message, "❌ Use <code>/spoiler on</code> or <code>/spoiler off</code>")
        return
    await reply(message, f"🙈 Spoiler = <code>{'on' if state.settings.spoiler else 'off'}</code>")


# ----------- < History Commands > ---------


async def restore_record(chat_id, index):
    if not 1 <= index <= len(state.history):
        return False
    record = list(state.history)[index - 1]
    settings = state.settings
    settings.negative_prompt = record.negative_prompt
    settings.width = record.width
    settings.height = record.height
    settings.guidance_scale = record.guidance_scale
    settings.num_inference_steps = record.num_inference_steps
    settings.seed = record.seed
    settings.randomize_seed = False
    settings.lora_name = record.lora_name
    settings.lora_weight = record.lora_weight
    settings.lora_name2 = record.lora_name2
    settings.lora_weight2 = record.lora_weight2
    settings.tags = []
    settings.normalize()
    state.last = replace(record, raw=record.prompt)
    await bot.send_message(
        chat_id,
        f"✅ Settings restored, seed <code>{record.seed}</code> locked.\n"
        f"<code>{esc(shorten(record.prompt, 300))}</code>",
        reply_markup=result_keyboard(),
    )
    return True


@bot.message_handler(commands=["history"])
async def cmd_history(message):
    view = history_view()
    if view is None:
        await reply(message, "No images yet.")
        return
    await reply(message, view[0], view[1])


@bot.message_handler(commands=["reuse"])
async def cmd_reuse(message):
    argument = command_args(message)
    index = int(argument) if argument.isdigit() else 1
    if not await restore_record(message.chat.id, index):
        await reply(message, "❌ No entry at that index. Use /history.")


# ----------- < Callbacks > ---------


async def refresh_markup(call, markup):
    try:
        await bot.edit_message_reply_markup(
            call.message.chat.id, call.message.message_id, reply_markup=markup
        )
    except Exception:
        pass


async def refresh_text(call, text, markup):
    try:
        await bot.edit_message_text(
            text, call.message.chat.id, call.message.message_id, reply_markup=markup
        )
    except Exception:
        pass


async def handle_generation_callback(call, value):
    if value == "again":
        if state.last is None:
            await bot.answer_callback_query(call.id, "Nothing to repeat yet.")
            return
        await bot.answer_callback_query(call.id, "Generating…")
        launch(process_prompts(call.message.chat.id, [state.last.raw]))
    elif value == "lock":
        settings = state.settings
        if settings.randomize_seed and state.last is not None:
            settings.seed = state.last.seed
            settings.randomize_seed = False
            await bot.answer_callback_query(call.id, f"Seed locked: {settings.seed}")
        else:
            settings.randomize_seed = True
            await bot.answer_callback_query(call.id, "Seed unlocked")
        await refresh_markup(call, result_keyboard())
    elif value.startswith("cancel"):
        _, _, raw_id = value.partition(":")
        job_id = int(raw_id) if raw_id.isdigit() else None
        count = cancel_jobs(job_id)
        await bot.answer_callback_query(call.id, "Cancelling…" if count else "Already finished")


async def handle_menu_callback(call, value):
    await bot.answer_callback_query(call.id)
    if value == "open":
        await bot.send_message(call.message.chat.id, settings_text(), reply_markup=settings_keyboard())
    elif value == "main":
        await refresh_text(call, settings_text(), settings_keyboard())
    elif value == "size":
        await refresh_text(call, "📐 <b>Choose a size</b>", size_keyboard())
    elif value == "tags":
        await refresh_text(call, "🏷 <b>Style tags</b>\nTap to toggle.", tags_keyboard())


async def handle_setting_callback(call, value):
    settings = state.settings
    if value == "spoiler":
        settings.spoiler = not settings.spoiler
    elif value == "batch+":
        settings.batch += 1
    elif value == "batch-":
        settings.batch -= 1
    elif value == "noop":
        await bot.answer_callback_query(call.id, f"Current batch: {settings.batch}")
        return
    settings.normalize()
    await bot.answer_callback_query(call.id)
    await refresh_text(call, settings_text(), settings_keyboard())


async def handle_size_callback(call, value):
    settings = state.settings
    if value == "swap":
        settings.width, settings.height = settings.height, settings.width
    elif value in SIZE_PRESETS:
        settings.width, settings.height = SIZE_PRESETS[value]
    settings.normalize()
    await bot.answer_callback_query(call.id, f"{settings.width}×{settings.height}")
    await refresh_markup(call, size_keyboard())


async def handle_tag_callback(call, value):
    settings = state.settings
    if value == "clear":
        settings.tags = []
    elif value == "reset":
        settings.tags = list(DEFAULT_TAGS)
    elif value.isdigit() and int(value) < len(STYLE_TAGS):
        tag = STYLE_TAGS[int(value)]
        if tag in settings.tags:
            settings.tags.remove(tag)
        else:
            settings.tags.append(tag)
    await bot.answer_callback_query(call.id)
    await refresh_markup(call, tags_keyboard())


async def handle_panel_callback(call, value):
    chat_id = call.message.chat.id
    if value == "open":
        await bot.answer_callback_query(call.id)
        await refresh_text(call, panel_text(), panel_keyboard(is_admin=bool(call.from_user and call.from_user.id == ADMIN_ID)))
    elif value == "random":
        prompt = random_prompt()
        await bot.answer_callback_query(call.id, "Rolling the dice…")
        await bot.send_message(chat_id, f"🎲 <code>{esc(prompt)}</code>")
        launch(process_prompts(chat_id, [prompt]))
    elif value == "cancel":
        count = cancel_jobs()
        await bot.answer_callback_query(call.id, f"Cancelling {count} job(s)…" if count else "No running jobs")
    elif value == "stats":
        await bot.answer_callback_query(call.id)
        await bot.send_message(chat_id, stats_text())
    elif value == "history":
        view = history_view()
        if view is None:
            await bot.answer_callback_query(call.id, "No images yet")
            return
        await bot.answer_callback_query(call.id)
        await bot.send_message(chat_id, view[0], reply_markup=view[1])
    elif value == "proxy":
        if not call.from_user or call.from_user.id != ADMIN_ID:
            await bot.answer_callback_query(call.id, "Admin only", show_alert=True)
            return
        await bot.answer_callback_query(call.id)
        await refresh_text(call, proxy_text(), proxy_keyboard())


async def handle_admin_callback(call, value):
    if not call.from_user or call.from_user.id != ADMIN_ID:
        await bot.answer_callback_query(call.id, "Admin only", show_alert=True)
        return
    if value == "open":
        await bot.answer_callback_query(call.id)
        await refresh_text(call, "<b>🛠 IMGY Admin Panel</b>\nManage invitations and authorized users.", admin_keyboard())
    elif value == "invite":
        token = create_invite()
        link = f"https://t.me/{BOT_USERNAME}?start={token}" if BOT_USERNAME else "Bot username is unavailable; try again shortly."
        await bot.answer_callback_query(call.id, "Invite link created")
        await bot.send_message(
            call.message.chat.id,
            "<b>🔗 New invitation link</b>\n"
            f"<a href=\"{esc(link)}\">Open invitation link</a>\n"
            f"<code>{esc(link)}</code>\n\n"
            f"• Uses: {INVITE_MAX_USES} accounts\n• Expires in: {INVITE_VALID_DAYS} days\n"
            "Share this link with the people you want to authorize.",
            disable_web_page_preview=True,
        )
    elif value == "users":
        await bot.answer_callback_query(call.id)
        await bot.send_message(call.message.chat.id, admin_users_text(), reply_markup=admin_keyboard())
    elif value == "stats":
        await bot.answer_callback_query(call.id)
        await bot.send_message(call.message.chat.id, admin_stats_text(), reply_markup=admin_keyboard())
    elif value == "revoke":
        revoked = revoke_latest_invite()
        await bot.answer_callback_query(call.id, "Latest link revoked" if revoked else "No active link found", show_alert=not revoked)
    else:
        await bot.answer_callback_query(call.id, "Unknown admin action")


async def handle_proxy_callback(call, value):
    pool = state.pool
    if value == "switch":
        before = pool.current
        route = pool.advance()
        if route is None or route is before:
            await bot.answer_callback_query(call.id, "No other route is available")
            return
        await bot.answer_callback_query(call.id, f"Now using {route.label}")
    elif value == "test":
        if state.probing:
            await bot.answer_callback_query(call.id, "A test is already running")
            return
        await bot.answer_callback_query(call.id, "Testing routes…")
        await refresh_text(
            call, f"🧪 <b>Testing {len(pool.proxies())} proxies…</b>\nThis can take up to a minute.", None
        )
        state.probing = True
        try:
            await probe_all()
        finally:
            state.probing = False
    elif value == "reset":
        pool.reset()
        await bot.answer_callback_query(call.id, "Cooldowns cleared")
    elif value == "reload":
        routes = load_routes()
        labels = [route.label for route in routes]
        current = pool.current.label
        state.pool = ProxyPool(routes)
        state.pool.index = labels.index(current) if current in labels else 0
        state.clients = {}
        await bot.answer_callback_query(call.id, f"Loaded {len(routes) - 1} proxies")
    else:
        await bot.answer_callback_query(call.id)
    await refresh_text(call, proxy_text(), proxy_keyboard())


async def handle_history_callback(call, value):
    if not value.isdigit() or not await restore_record(call.message.chat.id, int(value)):
        await bot.answer_callback_query(call.id, "Entry not found")
        return
    await bot.answer_callback_query(call.id, "Restored")


@bot.callback_query_handler(func=lambda call: True)
async def on_callback(call):
    action, _, value = (call.data or "").partition(":")
    if action == "gen":
        await handle_generation_callback(call, value)
    elif action == "menu":
        await handle_menu_callback(call, value)
    elif action == "set":
        await handle_setting_callback(call, value)
    elif action == "size":
        await handle_size_callback(call, value)
    elif action == "tag":
        await handle_tag_callback(call, value)
    elif action == "panel":
        await handle_panel_callback(call, value)
    elif action == "proxy":
        if not call.from_user or call.from_user.id != ADMIN_ID:
            await bot.answer_callback_query(call.id, "Admin only", show_alert=True)
            return
        await handle_proxy_callback(call, value)
    elif action == "hist":
        await handle_history_callback(call, value)
    elif action == "admin":
        await handle_admin_callback(call, value)
    else:
        await bot.answer_callback_query(call.id)


# ----------- < Prompt Intake > ---------


@bot.message_handler(content_types=["document"])
async def on_document(message):
    document = message.document
    suffix = Path(document.file_name or "").suffix.lower()
    if suffix != ".txt" and document.mime_type != "text/plain":
        await reply(message, "📄 Please send a plain <code>.txt</code> file.")
        return
    if document.file_size and document.file_size > MAX_FILE_BYTES:
        await reply(message, f"📄 File is too large (limit {MAX_FILE_BYTES // 1000} KB).")
        return
    try:
        file_info = await bot.get_file(document.file_id)
        raw = await bot.download_file(file_info.file_path)
    except Exception:
        await reply(message, "❌ Could not download that file.")
        return
    prompts = split_prompts(decode_text(raw))
    if not prompts:
        await reply(message, "📄 The file is empty.")
        return
    if len(prompts) > MAX_FILE_PROMPTS:
        await reply(message, f"✂️ Using the first {MAX_FILE_PROMPTS} of {len(prompts)} prompts.")
        prompts = prompts[:MAX_FILE_PROMPTS]
    elif len(prompts) > 1:
        await reply(message, f"📄 Loaded {len(prompts)} prompts from the file.")
    launch(process_prompts(message.chat.id, prompts))


@bot.message_handler(content_types=["text"], func=lambda message: not message.text.startswith("/"))
async def on_text(message):
    text = message.text.strip()
    if text:
        launch(process_prompts(message.chat.id, [text]))


@bot.message_handler(content_types=["text"], func=lambda message: message.text.startswith("/"))
async def on_unknown_command(message):
    await reply(message, "Unknown command. Try /help")


# ----------- < Render Health Server > ---------


async def health_check(request):
    return web.json_response({"status": "ok", "service": "imgy-bot"})


async def start_health_server():
    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_get("/health", health_check)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "10000")))
    await site.start()
    return runner


# ----------- < Entry Point > ---------


async def main():
    global BOT_USERNAME
    state.setup()
    init_access_db()
    state.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120))
    bot.setup_middleware(UserStateMiddleware())
    health_runner = await start_health_server()

    try:
        me = await bot.get_me()
        BOT_USERNAME = me.username or ""
        commands = [types.BotCommand(name, description) for name, description in COMMAND_MENU]
        admin_commands = commands + [
            types.BotCommand("admin", "Open administrator panel"),
            types.BotCommand("proxy", "IP rotation panel"),
        ]
        await bot.set_my_commands(commands)
        await bot.set_my_commands(admin_commands, scope=types.BotCommandScopeChat(ADMIN_ID))
        proxies = len(state.pool.proxies())
        await bot.send_message(
            ADMIN_ID,
            f"🟢 <b>IMGY Bot is online.</b>\n🌐 {proxies} proxies loaded\n\n{panel_text()}",
            reply_markup=panel_keyboard(is_admin=True),
        )
    except Exception:
        pass

    warm_up = asyncio.ensure_future(get_client())
    warm_up.add_done_callback(swallow)

    try:
        await bot.infinity_polling(allowed_updates=["message", "callback_query"])
    finally:
        await state.session.close()
        await health_runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
