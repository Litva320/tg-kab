from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Tuple


DEFAULT_CHANNELS: Tuple[str, ...] = (
    "@sumyliketop",
    "@sumygo",
    "@sumyregion",
    "@kpszsu",
    "@suspilnesumy",
    "@eRadarrua",
    "@Ukrainian_Intelligence",
)


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Settings:
    api_id: int
    api_hash: str
    bot_token: str
    allowed_chat_ids: Tuple[int, ...]
    reader_phone: str
    db_path: Path
    session_path: Path
    channels: Tuple[str, ...] = DEFAULT_CHANNELS
    admin_chat_id: int = 0

    @classmethod
    def from_env(cls, env_path: Path = Path(".env")) -> "Settings":
        _load_dotenv(env_path)
        required = ("TG_API_ID", "TG_API_HASH", "TG_BOT_TOKEN", "TG_ALLOWED_CHAT_IDS")
        missing = [name for name in required if not os.getenv(name)]
        if missing:
            raise ValueError("Не заповнені змінні: %s" % ", ".join(missing))
        chat_ids = tuple(dict.fromkeys(int(value.strip()) for value in os.environ["TG_ALLOWED_CHAT_IDS"].split(",") if value.strip()))
        if not chat_ids:
            raise ValueError("TG_ALLOWED_CHAT_IDS не може бути порожнім")
        admin_chat_id = int(os.getenv("TG_ADMIN_CHAT_ID", "0"))
        if admin_chat_id and admin_chat_id not in chat_ids:
            raise ValueError("TG_ADMIN_CHAT_ID має входити до TG_ALLOWED_CHAT_IDS")
        channels = tuple(dict.fromkeys(x.strip() for x in os.getenv("TG_CHANNELS", ",".join(DEFAULT_CHANNELS)).split(",") if x.strip()))
        if not channels:
            raise ValueError("TG_CHANNELS не може бути порожнім")
        return cls(
            api_id=int(os.environ["TG_API_ID"]),
            api_hash=os.environ["TG_API_HASH"],
            bot_token=os.environ["TG_BOT_TOKEN"],
            allowed_chat_ids=chat_ids,
            reader_phone=os.getenv("TG_READER_PHONE", ""),
            db_path=Path(os.getenv("TG_DB_PATH", "data/tg_kab.sqlite3")),
            session_path=Path(os.getenv("TG_SESSION_PATH", "data/tg_kab_reader")),
            channels=channels,
            admin_chat_id=admin_chat_id,
        )
