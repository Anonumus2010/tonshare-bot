TONShareBot — бот для отправки TON/USDT адресов и счетов.

1) Заполнить .env: BOT_TOKEN (обязательно), TONAPI_KEY (для проверки платежей).
2) На Render: Build Command = pip install -r requirements.txt
   Start Command = python bot.py
3) В @BotFather включить /setinline и /setinlinefeedback 100%.
4) Админ ID: 803193818 (команда /admin).
5) Картинки avatar.png, menu.png, icon.jpg создаются автоматически при запуске.
6) База: bot.db (SQLite). На бесплатном Render файл БД может сбрасываться при перезапуске — для продакшена нужен платный диск или внешняя БД.
