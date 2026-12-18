# RoomRent Telegram bot

The RoomRent app runs the bot. Don't launch another poller for the same token. Local Docker uses polling; the Cloud Run webhook feeds the same update handler.

| Source | Responsibility |
| --- | --- |
| [telegram_accounts.py](roomrent/telegram_accounts.py) | Private Developer menu, create, list, count and confirm deletion |
| [telegram_recovery.py](roomrent/telegram_recovery.py) | Route updates, link accounts, setup, recovery and local polling |
| [telegram_group.py](roomrent/telegram_group.py) | Khmer group prompts, review, edits, PDF delivery and test mode |
| [telegram_batch.py](roomrent/telegram_batch.py) | Multi-room albums, corrections and confirmation |
| [telegram_meters.py](roomrent/telegram_meters.py) | Temporary photo download and meter recognition |
| [telegram_records.py](roomrent/telegram_records.py) | Private room records and reading validation |
| [tasks.py](roomrent/tasks.py) | Group reminders, Telegram transport and test commands |
| [webhook.py](roomrent/webhook.py) | Register the Cloud Run webhook |

## Configure local Docker

Keep secrets in the project’s existing `.env` (not `.ev`). Keep the bot token private. If the token was exposed, rotate it in BotFather, update `ROOMRENT_TELEGRAM_TOKEN` and re-link accounts. To receive group prompts set `ROOMRENT_TELEGRAM_TASK_ALERTS=1` and set `ROOMRENT_TELEGRAM_CHAT_ID` to the negative ID of the intended private staff group. Private account controls work without group alerts.

```sh
docker compose -p roomrent-test up -d --build
docker compose -p roomrent-test exec app python -m roomrent.tasks --check
```

## Separate staff and invoice groups

Add the same bot to **two private groups**. Allow messages and documents in the staff group, and documents in the invoice group. Everyone in the invoice group can see the PDFs, including any tenant details and payment QR. Restrict membership accordingly. Set these in your local `.env` using your actual IDs (the numbers below are examples):

```dotenv
ROOMRENT_TELEGRAM_TASK_ALERTS=1
ROOMRENT_TELEGRAM_CHAT_ID=-9000001
ROOMRENT_TELEGRAM_INVOICE_CHAT_ID=-9000002
```

Rebuild and run `--check` as above. Verify both group names and IDs **before live billing**. This read-only command does not send messages or test document permissions. A blank invoice ID retains legacy single-group delivery. An invalid or identical nonblank ID blocks issuance. Changing the destination after issuance blocks retries to the new destination.

- Staff group: reminders, albums, corrections, test PDFs, progress, completion and retry buttons.
- Invoice group: only finalized monthly PDFs from the group workflow, one per room. If sending fails there is no fallback to staff. Private chats and web printing are independent.

## Record multiple rooms

**Rehearse first** (replace the final ID with the staff ID):

```sh
docker compose -p roomrent-test exec app python -m roomrent.tasks --test-batch 002 006 009 012 --expect-chat=-9000001
```

1. Tap **🧪 ▶️ សាកល្បងទាំងអស់** in the staff group. This uses sample move-in PDFs, no payments or real billing. For a **live** round, instead use **▶️ ចាប់ផ្ដើមកត់ត្រាទាំងអស់** on today's monthly reminder or `/record` list with two or more rooms.
2. The person who starts sends **one three-photo album per room**: the room sign, water and electricity in any order. Do not combine rooms. Use Reply on the batch message if group privacy hides ordinary messages. Send the next room without waiting for OCR. A wrong, unreadable or missing sign requires a new album. A resend fills gaps, never overwrites existing readings.
3. Review the Khmer list. If only electricity is missing for Room 009, reply `009 1396`. To replace both readings, use `009 54 1396` (room, water, electricity). Khmer digits also work. **✏️ កែប្រែ** opens a reply prompt. Corrections in batch mode never issue a bill by themselves.
4. Check each reading against its photo. **✅ បញ្ជាក់ទាំងអស់** issues all the live monthly bills together only if all rooms pass validation. **❌ បោះបង់** discards the pending batch. The collecting linked worker or a linked Owner can approve a live batch; only the starter controls a rehearsal.
5. Check the staff delivery count. Use **🔄 ផ្ញើម្ដងទៀត** only for failed deliveries. For undelivered live PDFs, `/record` also lists eligible retries. Retrying does not issue another bill. If the connection dropped during sending, check the invoice group first: Telegram may have accepted the original file.

One batch runs at a time in the staff group. Finish or cancel any overlapping single-room prompts first. The upload window lasts 30 minutes. Tap the original start button to reopen it the same Cambodian day; completed suggestions remain but incomplete albums must be resent. Only numeric suggestions and temporary routing metadata are kept by RoomRent, not meter images. Telegram retains messages in the group.

## Manage accounts privately

Sign in as Developer and link Telegram from **My account**. If the Developer has never been created, follow [first-time setup](README.md#developer-owner-and-staff-accounts). Send `/start` in the linked **private bot chat**, never in the group.

1. **Create**: send `/create staff` or `/create owner`. Send a username and name, for example `trial006 Trial Staff`. Tap **Confirm account**. Share the 24-hour invite privately with the intended user. They open it and set their own password. Never type a password into Telegram.
2. **Check**: use `/users` to check usernames and status or `/count` to see totals.
3. **Delete**: tap **🗑 លុបគណនី** for instructions, or send `/delete trial006` only for an account you intend to remove. Check the username and role. **❌ បោះបង់** cancels; **🗑 បញ្ជាក់ការលុប** permanently removes that login and revokes sessions, codes and the Telegram link. Property and invoice history remain. Confirmation is single-use, expires in 10 minutes and cannot target Developer accounts. Use the web app's Disable option for temporary suspension.

## Test one room without billing

Any member of the configured group can start a 🧪 test, including a Developer or someone without a RoomRent login. The first person to tap controls the test. Only that same Telegram user can reply, edit, cancel, confirm or retry the sample PDF. To hand it to someone else, run the command again to create a fresh invite. Replace the example ID below with your configured group ID. The command refuses a mismatch.

```sh
docker compose -p roomrent-test exec app python -m roomrent.tasks --test-room 006 --expect-chat=-9000001
```

1. In the group, tap **🧪 សាកល្បងបន្ទប់ ០០៦**. No cutoff, registration change or room-sign photo is required.
2. Send or forward [one album of three photos](#three-photo-albums) with the matching room sign and both meters. Alternatively, **Reply** to the water prompt with one water photo and then **Reply** to the next prompt with the electricity photo. You can also type Khmer or Western digits.
3. If just electricity is missing, check water first. Tap **✏️ កែប្រែ → ⚡ ភ្លើង**. The bot asks Telegram to open **Reply** for the person who tapped. Type the number (e.g. `1396` or `១៣៩៦`) and send. The bot sends `TEST-move-in-006.pdf` immediately. This also works for missing water via **💧 ទឹក**. The sample has a non-payment QR and zero charges. It does not change the tenant, opening readings, invoices or accounting.
4. Otherwise review both values, use **✏️ កែប្រែ** to correct one, **❌ បោះបង់** to discard, or **✅ បញ្ជាក់** to receive the PDF.

Only the latest test invite for that room works, until the end of the Cambodian day. RoomRent keeps the temporary numeric draft, not meter images. Telegram messages and photos remain in the group. The ordinary monthly workflow is **live** and can issue real bills; use only the 🧪 prompt for testing.

## Three-photo albums

1. Tap the room in the group. Use the 🧪 message for a test or the monthly reminder for a real reading. The same person must send the album within 10 minutes of the initial prompt, while both meter values are empty.
2. Select exactly three clear photos: **room sign, water meter, electricity meter**. Send or forward them together as one Telegram album in any order. Keep the meter digits readable and the entire sign in frame. Do not send a screenshot of the album, three separate messages or documents.
3. If only one room is awaiting your album, a direct post works when Telegram delivers group messages to the bot. With multiple rooms open, use **Reply** on the intended prompt for the whole album. Telegram [privacy mode](https://core.telegram.org/bots/features#privacy-mode) can hide ordinary group posts. Try one Reply with all three photos or use separate prompted replies if Telegram does not deliver the full album. Do not broaden access to unrelated chats.
4. The bot checks that the sign matches the selected room. A mismatch or unreadable sign leaves both values blank. Cancel the wrong room and start the matching one. If a meter cannot be classified, reply to the new prompt with a close-up or type the missing number. If the album was incomplete, tap the original room button again before resending.
5. After the room matches, even a partial result shows **✅ បញ្ជាក់** (Confirm), **✏️ កែប្រែ** (Edit) and **❌ បោះបង់** (Cancel). Confirm names any missing reading without issuing a bill.
6. **Live billing:** check the existing reading before choosing **Edit → the last missing meter**. If the prompt warns of immediate issuance, replying with a typed number issues the invoice and sends it to the group automatically. Replies with a photo, forwarded readings, ordinary replies outside Edit and changes to an already complete pair still require **✅ បញ្ជាក់**. If sending fails after issuance, use **🔄 ផ្ញើម្ដងទៀត** to resend the same PDF without issuing another bill.

The draft stores a temporary album fingerprint, message numbers and numeric suggestions across webhook deliveries, not photos or download links. Telegram retains the original messages. While your album prompt is active, avoid sending unrelated albums.

## If the input box does not open

Swipe left on the **latest meter question** or select **Reply** on that message. Check the room and meter in the reply preview before sending. The **Back / Cancel** buttons are on the message above it. Standalone numbers, replies to the buttons and replies from another member are ignored to prevent billing the wrong room.

## If a group button keeps spinning in local Docker

A successful invite only tests sending. Check the receiver separately:

```sh
docker compose -p roomrent-test exec app python -m roomrent.tasks --check
docker compose -p roomrent-test logs --tail=30 -f app
```

The check reports local account links first. A count of zero does not block a 🧪 test. A nonzero count does not prove that the person tapping is linked. If `Connected as` is followed by `getWebhookInfo: SSLEOFError`, bot identification succeeded but the secure connection closed before the webhook check completed. Webhook status is **unknown**, not necessarily active. The check retries temporary disconnects twice without sending messages or changing settings. If they persist, compare with another trusted network such as a phone hotspot. Keep TLS verification enabled.

Tap the latest 🧪 button once and look for these messages. Press Ctrl+C to exit the log view without stopping the app.

| Result | What to do |
| --- | --- |
| Webhook active or HTTP 409 | Check whether another local instance or a Cloud Run webhook uses the token. Keep just one receiver; use a separate test bot if the webhook must stay live. The check does not change the webhook or read updates. |
| Linked Owner/Staff accounts: 0 or `start: denied` | For a 🧪 test, use the original group and latest invite. For live readings only, link the person tapping to an active Owner or Staff login. Developer access alone does not grant live meter access. |
| `Telegram polling failed` | Check the error type and wait for `Telegram polling connected`. Local polling retries network errors starting at one second, without skipping queued updates. If failures repeat, check Docker's outgoing network connection. |
| `start: expired` | Use the most recent test invite for that room and day. |
| `start: water` | The tap reached RoomRent. Reply to the water prompt. If no prompt arrives, check for a group prompt delivery failure. |
