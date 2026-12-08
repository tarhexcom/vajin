# استقرار خصوصی Vajin در Hugging Face Spaces (CPU Basic)

## هزینه و محدودیت حساب

- این Space از نوع Docker است. طبق سیاست فعلی Hugging Face، ساخت یا اجرای Docker/Gradio Space روی CPU Basic برای حساب شخصی به اشتراک PRO نیاز دارد. خود CPU Basic (۲ vCPU و ۱۶GB RAM) هزینهٔ ساعتی ندارد؛ بنابراین هزینهٔ سخت‌افزار به‌صورت ساعتی صفر است، اما اشتراک PRO همچنان لازم است.
- CPU Basic پس از ۴۸ ساعت عدم فعالیت به خواب می‌رود و با بازدید بعدی بیدار می‌شود.
- برای حساب رایگان بدون PRO، Docker Space قابل ایجاد نیست. استثنای رایگان ZeroGPU فقط برای Gradio Space است و نسخهٔ فعلی Vajin مستقیماً از Docker/FastAPI/React استفاده می‌کند؛ تبدیل آن به Gradio یک بازطراحی جداگانه است.
- دیسک پیش‌فرض ۵۰GB داخل کانتینر موقت است. برای حفظ مدل‌ها، دیتابیس، صداهای مرجع و خروجی‌ها بعد از Sleep/Restart، یک Storage Bucket خصوصی را به /data متصل کنید. سهمیهٔ خصوصی رایگان Hugging Face تا ۱۰۰GB است؛ استفاده از Bucket نیز در سهمیهٔ ذخیره‌سازی حساب محاسبه می‌شود. مصرف بیش از سهمیه هزینه دارد.

## مشخصات این Build

- Docker Space روی پورت 7860
- Python 3.12 و رابط React از پیش ساخته‌شده
- Chatterbox با PyTorch CPU
- OmniVoice ONNX روی CPU
- محیط‌های اجرایی مدل داخل Image قرار می‌گیرند تا بعد از Sleep نیاز به نصب مجدد وابستگی‌های سنگین نباشد
- وزن‌های مدل، SQLite، صداهای مرجع و خروجی‌ها در /data/vajin قرار می‌گیرند
- فقط دامنهٔ دقیق Space از متغیر رسمی HF_SPACE_HOST پذیرفته می‌شود
- Space باید Private باشد؛ احراز هویت لایهٔ بیرونی Hugging Face را حفظ کنید

## ساخت Space

1. در Hugging Face وارد Create new Space شوید.
2. نام دلخواه، SDK از نوع Docker و Visibility برابر Private را انتخاب کنید.
3. Hardware را روی CPU Basic قرار دهید.
4. در Storage Buckets یک Bucket خصوصی بسازید و آن را با حالت Read/Write به مسیر /data در Space متصل کنید.
5. کد شاخه deploy/huggingface-private-cpu را به مخزن Space منتقل کنید. فایل README.md همین شاخه metadata لازم sdk: docker و app_port: 7860 را دارد.

## انتقال از GitHub به مخزن Space

از یک Clone محلی از مخزن GitHub:
~~~bash
git checkout deploy/huggingface-private-cpu
git remote add hf https://huggingface.co/spaces/YOUR_HF_USERNAME/vajin
git push hf HEAD:main
~~~
هنگام درخواست رمز، به‌جای رمز حساب از Hugging Face User Access Token با دسترسی Write استفاده کنید. Token را در GitHub یا فایل‌های پروژه Commit نکنید.

## متغیرها

پلتفرم متغیرهای HF_SPACE_HOST و HF_SPACE_ID را خودش تزریق می‌کند؛ برای دامنه پیش‌فرض نیاز به افزودن Host دستی نیست.

در صورت اتصال Bucket به /data، مقدار پیش‌فرض PVS_REQUIRE_PERSISTENT_DATA=1 باقی بماند. اگر فقط تست موقت می‌خواهید و پذیرفته‌اید که فایل‌ها پس از Restart/Sleep از بین بروند، مقدار آن را روی 0 قرار دهید.

مسیرهای مهم:
- /data/vajin: مدل‌ها، SQLite، صداهای مرجع و خروجی‌ها (پایدار با Bucket)
- /opt/vajin-engines: محیط‌های CPU از پیش نصب‌شده در Image
- /tmp: فایل‌های موقت

## عملکرد

CPU Basic تنها ۲ هسته دارد. رابط وب، Setup و تولید گفتار CPU قابل اجرا هستند، اما تولید صدا به‌خصوص با Chatterbox ممکن است کند باشد. ابتدا OmniVoice ONNX INT4 را آزمایش کنید؛ سپس Chatterbox را با یک جملهٔ کوتاه ارزیابی کنید. این Build تا اجرای واقعی در Space، آزمایش‌شده روی Hugging Face محسوب نمی‌شود.
