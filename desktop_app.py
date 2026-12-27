"""
نقطة تشغيل نسخة سطح المكتب
بيشغل سيرفر FastAPI في الخلفية، وبيفتح واجهة البرنامج في نافذة ديسكتوب حقيقية
(من غير متصفح) باستخدام pywebview.
"""
import os
import sys
import socket
import threading
import time

import webview
import uvicorn

# لازم الاستيراد ده يحصل قبل ما نشغل السيرفر عشان لو .env ناقص نوقف بإيضاح للمستخدم
from database import SUPABASE_URL, SUPABASE_KEY
from main import app

HOST = "127.0.0.1"
PORT = 8000
WINDOW_TITLE = "مركز النخبة الحديث للأشعة"


def get_app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def show_fatal_error(message: str):
    """يورّي رسالة خطأ في نافذة حتى لو السيرفر لسه ملحقش يفتح"""
    try:
        window = webview.create_window(
            WINDOW_TITLE,
            html=f"""
            <html dir="rtl" lang="ar">
            <body style="font-family:Tahoma,Arial,sans-serif; background:#0f172a; color:#f1f5f9;
                         display:flex; align-items:center; justify-content:center; height:100vh; margin:0;">
              <div style="max-width:520px; text-align:center; padding:32px;
                          background:#1e293b; border-radius:12px; border:1px solid #ef4444;">
                <div style="font-size:40px; margin-bottom:12px;"></div>
                <h2 style="color:#ef4444; margin:0 0 12px;">مشكلة في بدء تشغيل البرنامج</h2>
                <p style="line-height:1.8; font-size:15px;">{message}</p>
              </div>
            </body>
            </html>
            """,
            width=620,
            height=420,
        )
        webview.start()
    finally:
        sys.exit(1)


def wait_for_server(host, port, timeout_seconds=15):
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.3):
                return True
        except OSError:
            time.sleep(0.15)
    return False


def run_server():
    uvicorn.run(app, host=HOST, port=PORT, log_config=None, access_log=False)


def main():
    # تأكيد وجود بيانات الاتصال بقاعدة البيانات قبل ما نفتح البرنامج أصلاً
    if not SUPABASE_URL or not SUPABASE_KEY:
        env_hint = os.path.join(get_app_dir(), ".env")
        show_fatal_error(
            "بيانات الاتصال بقاعدة البيانات (SUPABASE_URL / SUPABASE_KEY) غير موجودة.<br><br>"
            f"لازم يكون فيه ملف باسم <b>.env</b> في نفس مجلد البرنامج:<br>"
            f"<code style='direction:ltr; display:inline-block; background:#0f172a; padding:6px 10px; "
            f"border-radius:6px; margin-top:8px;'>{env_hint}</code><br><br>"
            "وفيه السطرين دول:<br>"
            "<code style='direction:ltr; display:block; text-align:left; background:#0f172a; padding:10px; "
            "border-radius:6px; margin-top:8px;'>SUPABASE_URL=https://xxxx.supabase.co<br>"
            "SUPABASE_KEY=xxxxxxxxxxxx</code>"
        )
        return

    server_thread = threading.Thread(target=run_server, daemon=True)
    server_thread.start()

    if not wait_for_server(HOST, PORT):
        show_fatal_error("السيرفر الداخلي للبرنامج لم يبدأ. جرب تشغيل البرنامج تاني، ولو المشكلة استمرت راجع الدعم الفني.")
        return

    webview.create_window(
        WINDOW_TITLE,
        f"http://{HOST}:{PORT}",
        width=1360,
        height=860,
        min_size=(1050, 680),
        text_select=True,
        confirm_close=False,
    )
    webview.start()


if __name__ == "__main__":
    main()
