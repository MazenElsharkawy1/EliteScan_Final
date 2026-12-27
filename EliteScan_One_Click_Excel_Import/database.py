import os
import sys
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

def get_db() -> Client:
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise ConnectionError("Supabase credentials missing in .env file")
    return create_client(SUPABASE_URL, SUPABASE_KEY)

def is_online() -> bool:
    return True