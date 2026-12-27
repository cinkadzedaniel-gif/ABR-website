# ABR + ELL Telegram reminders

The standalone Telegram bot supports both school sites. It stores scheduled reminders in a local SQLite database and sends a Telegram message with an **Open site** button when each reminder is due.

## Start the bot

1. Keep the existing `.env` file private. It should contain `BOT_TOKEN=...` from BotFather. `.env` is ignored by Git.
2. Install Python 3.10 or later. There are no third-party Python packages to install.
3. In this folder, run:

   ```sh
   python3 bot.py
   ```

4. In Telegram, open `@ELLStudyReminderBot` and press **Start**.

The bot must stay running to send reminders. Its SQLite data file is local to this folder and is ignored by Git. Stop it with Ctrl+C.

## Use it

- `/start` or `/menu` — open the menu.
- `/new` — select ABR or ELL, enter a date, time, and reminder title.
- `/list` — see or cancel upcoming reminders.
- `/pause` and `/resume` — pause or resume sending.
- `/cancel` — stop the current reminder setup.
- `/help` — open the menu.

On a lesson page in ABR or ELL, choose **Нагадати в Telegram**. Telegram opens a reminder setup for that site's lesson date. Pick the time and enter the lesson name. The eventual notification includes a direct button to the matching site.

Reminder time zone defaults to `Europe/Kyiv`. You can override it with `BOT_TIMEZONE` in `.env`. To change the bot username, set `BOT_USERNAME` in `.env` and update the Telegram links in both site files.

## Hosting note

This version uses Telegram long polling and SQLite. It works while the Python process is running on your Mac or another always-on machine. The static websites cannot run a Python process themselves. A hosted always-on worker and persistent database would be needed for reminders to continue if the computer is off.
