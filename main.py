from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import os
import sys
import uvicorn

import local_db
# قاعدة البيانات المحلية (SQLite) بتُفتح فورًا - سريعة جداً ومش محتاجة إنترنت،
# وهي دلوقتي مصدر التشغيل الأساسي للبرنامج (Supabase بيتزامن معاها في الخلفية).
local_db.init_db()

from routes import router

# حل مشكلة الحروف العربية/الإيموجي في كونسول ويندوز.
# ملحوظ بـ try/except عشان في نسخة الـ exe اللي من غير كونسول (console=False)
# ممكن sys.stdout يكون None، وهنا كان بيحصل كراش عند تشغيل البرنامج أصلاً.
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


def get_app_dir():
    """مجلد الـ exe نفسه - يُستخدم لملف .env عشان يفضل قابل للتعديل بدون إعادة بناء البرنامج"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def get_resource_dir():
    """مجلد الملفات المدمجة جوه البرنامج (الواجهة static).
    EliteScan.spec بيحزم static/ جوه الـ exe نفسه (datas), وده بيتفكك وقت التشغيل
    في مجلد مؤقت اسمه _MEIPASS - لازم نقرا static من هناك، مش من جنب الـ exe."""
    if getattr(sys, "_MEIPASS", None):
        return sys._MEIPASS
    return get_app_dir()


APP_DIR = get_app_dir()
STATIC_DIR = os.path.join(get_resource_dir(), "static")


app = FastAPI(
    title="Elite Scan Center",
    version="4.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)


if os.path.exists(STATIC_DIR):
    app.mount(
        "/static",
        StaticFiles(directory=STATIC_DIR),
        name="static"
    )


@app.get("/")
def read_root():
    html_path = os.path.join(STATIC_DIR, "index.html")

    if os.path.exists(html_path):
        return FileResponse(html_path)

    return {
        "error": "index.html not found",
        "path": html_path
    }


@app.get("/api/health")
def health_check():
    from database import is_online
    return {
        "status": "ok",
        "online": is_online()
    }


@app.on_event("startup")
def _start_background_sync():
    """المزامنة مع Supabase تحصل هنا في الخلفية - مش قبل فتح البرنامج. لو مفيش إنترنت،
    البرنامج يفضل شغال بقاعدة SQLite المحلية عادي."""
    import sync_manager
    sync_manager.start_background_sync_loop()


if __name__ == "__main__":
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=8002,
        log_config=None,
        access_log=False
    )