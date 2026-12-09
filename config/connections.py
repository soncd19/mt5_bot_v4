# -*- coding: utf-8 -*-
"""
mt5_bot_v4/config/connections.py

Quản lý nạp thông tin kết nối MT5 và Telegram từ file môi trường (.env.demo / .env.real).
Mặc định an toàn: nếu không truyền --env thì chạy môi trường 'demo'.
"""

import os
import sys
from dataclasses import dataclass
from typing import Optional, Tuple

from dotenv import load_dotenv


@dataclass(frozen=True)
class MT5Credentials:
    account: int
    password: str
    server: str
    path: str


@dataclass(frozen=True)
class TelegramCredentials:
    bot_token: str
    chat_id: str
    enabled: bool


def detect_environment() -> str:
    """Xác định môi trường đang chạy ('real' hoặc 'demo') từ CLI args hoặc biến môi trường."""
    for i, arg in enumerate(sys.argv):
        if arg in ("--env", "-e") and i + 1 < len(sys.argv):
            val = sys.argv[i + 1].strip().lower()
            if val in ("real", "demo"):
                return val
        elif arg.startswith("--env="):
            val = arg.split("=", 1)[1].strip().lower()
            if val in ("real", "demo"):
                return val

    env_var = os.environ.get("BOT_ENV") or os.environ.get("APP_ENV")
    if env_var and env_var.strip().lower() in ("real", "demo"):
        return env_var.strip().lower()

    return "demo"


def load_credentials(env_name: Optional[str] = None) -> Tuple[MT5Credentials, TelegramCredentials]:
    """Nạp thông tin kết nối theo môi trường (.env.<env> tại mt5_bot_v4, fallback .env hoặc mt5_bot_v2)."""
    if not env_name:
        env_name = detect_environment()

    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = [
        os.path.join(root_dir, f".env.{env_name}"),
        os.path.join(root_dir, ".env"),
        os.path.join(os.path.dirname(root_dir), "mt5_bot_v2", f".env.{env_name}"),
    ]
    env_path = next((p for p in candidates if os.path.exists(p)), candidates[0])
    if os.path.exists(env_path):
        load_dotenv(dotenv_path=env_path, override=True)

    mt5_creds = MT5Credentials(
        account=int(os.getenv("MT5_ACCOUNT", 0) or 0),
        password=os.getenv("MT5_PASSWORD", ""),
        server=os.getenv("MT5_SERVER", ""),
        path=os.getenv("MT5_PATH", r"C:\Program Files\MetaTrader 5\terminal64.exe"),
    )

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
    tg_creds = TelegramCredentials(
        bot_token=bot_token,
        chat_id=chat_id,
        enabled=bool(bot_token and chat_id),
    )
    return mt5_creds, tg_creds
