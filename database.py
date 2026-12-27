import os
import sys
import socket
import time
from urllib.parse import urlparse
from supabase import create_client, Client
from dotenv import load_dotenv

possible_paths = [
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'),
    os.path.join(os.getcwd(), '.env'),
]
if getattr(sys, '_MEIPASS', None):
    possible_paths.append(os.path.join(sys._MEIPASS, '.env'))
if getattr(sys, 'frozen', False):
    possible_paths.append(os.path.join(os.path.dirname(sys.executable), '.env'))

env_loaded = False
for path in possible_paths:
    if os.path.exists(path):
        load_dotenv(path, override=True)
        env_loaded = True
        break

SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip()
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "").strip()

_SUPABASE_HOST = urlparse(SUPABASE_URL).hostname if SUPABASE_URL else None

_client_cache = {"client": None}


def get_db() -> Client:
    """عميل Supabase - بيتخزن بعد أول استدعاء بدل ما يتعاد إنشاؤه كل ريكوست (أسرع)."""
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise ConnectionError("Supabase credentials missing in .env file")
    if _client_cache["client"] is None:
        _client_cache["client"] = create_client(SUPABASE_URL, SUPABASE_KEY)
    return _client_cache["client"]


# ============================================
# فحص الاتصال بالإنترنت/Supabase
# ============================================
_ONLINE_TTL_SECONDS = 5
_online_state = {"value": True, "checked_at": 0.0}


def check_online(timeout: float = 1.2, force: bool = False) -> bool:
    """فحص اتصال سريع وخفيف: TCP connection قصيرة لسيرفر Supabase، النتيجة بتتخزن
    لمدة قصيرة عشان الفحص ميتكررش كل ريكوست (وده اللي بيحافظ على سرعة الداشبورد)."""
    now = time.time()
    if not force and (now - _online_state["checked_at"]) < _ONLINE_TTL_SECONDS:
        return _online_state["value"]

    online = False
    if _SUPABASE_HOST:
        try:
            with socket.create_connection((_SUPABASE_HOST, 443), timeout=timeout):
                online = True
        except OSError:
            online = False

    _online_state["value"] = online
    _online_state["checked_at"] = now
    return online


def is_online() -> bool:
    return check_online()