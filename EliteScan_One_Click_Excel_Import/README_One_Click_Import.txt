ضع الملفات التالية في C:\elitescan:
1) import_9september_to_supabase.py
2) 9سبتمبر.xlsx
3) database.py

وتأكد أن database.py يستخدم نفس إعدادات Supabase الموجودة عندك.

ثبّت المكتبات مرة واحدة:
python -m pip install pandas openpyxl

بعد ذلك شغّل:
python import_9september_to_supabase.py

أو اعمل Shortcut للملف واضغط عليه مرتين.

البرنامج لا يحذف أي بيانات من Supabase، ويعمل INSERT فقط ويتخطى التكرار.
قبل الاستيراد اعمل Backup.
