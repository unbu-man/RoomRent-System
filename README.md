# RoomRent-System

RoomRent-System manages rooms, tenants, meter readings, Khmer invoices, payments, and deposit refunds for a 21-room property in Cambodia.

For [Cloud Run deployment](deploy/README.md), Telegram uses immediate webhooks. One
Cloud Scheduler job checks billing, pending notifications and retries every five
minutes. The local Docker setup below still uses polling.

## Run the app

### With Docker

1. Copy `.env.example` to `.env`. Set `ROOMRENT_OWNER_PASSWORD` to a password of at least 12 characters for the first sign-in.
2. Run `docker compose up --build`.
3. Open [http://127.0.0.1:8000](http://127.0.0.1:8000) and sign in with the username `owner`.

Choose **English** or **ខ្មែរ** on the sign-in screen or in the sidebar. RoomRent remembers the selection in that browser. Invoices, move-in bills, and refund receipts are printed in Khmer.

The Docker volume named `records` keeps the SQLite database and photos across restarts. Use **Settings → Backups → Download backup** before upgrades or bulk imports.

### Test on a phone

Connect your phone and computer to the same trusted network. From the existing RoomRent folder, stop any separate port-8001 test container, then run the main app with access from your phone.

```sh
ROOMRENT_BIND_IP=0.0.0.0 docker compose up -d --build app
```

On your computer, open `http://127.0.0.1:8000`. On your phone, open your computer's local IP address on port 8000, such as `http://172.20.10.2:8000`. Both addresses use the same app, records volume, and accounts. Run `docker compose up -d app` again to return to computer-only access.

### With Python

Use Python 3.12 and Tesseract with `eng` and `khm` language data. On macOS, Homebrew provides Tesseract and its language data through `tesseract` and `tesseract-lang`. For invoices, install Khmer OS Siemreap and set `ROOMRENT_SIEMREAP_FONT` to the path of its TTF file to embed the font in the print view. Docker provides the font automatically. Set `ROOMRENT_CHROMIUM` to the path of an installed Chromium-compatible browser if you use a system browser for PDF downloads.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium --only-shell
export ROOMRENT_OWNER_PASSWORD='replace-with-your-own-password'
python -m uvicorn roomrent.app:app --host 127.0.0.1 --port 8000
```

The default database is `data/roomrent.sqlite3`. For staff access from phones, run the app behind an HTTPS reverse proxy and set `ROOMRENT_SECURE_COOKIE=1` in that deployment. Keep the app running to generate drafts automatically. The **Bills** screen can also catch up on any due drafts.

### Developer, Owner, and Staff accounts

See [TELEGRAM.md](TELEGRAM.md) for the bot source files, private Developer commands (including `/create staff`, `/create owner` and `/delete USERNAME`), and a no-charge group test.

- On the first startup with account support, RoomRent creates `owner` and, if `ROOMRENT_STAFF_PASSWORD` is set, `staff` using the passwords already in `.env`. Existing users sign in again with those usernames. Keep your existing `.env` for the upgrade. Account passwords are stored as hashes in the database. After the initial setup, edit passwords through **My account**.
- Create the first Developer account once from the server terminal after starting the updated app. Enter a separate password at the hidden prompts, then sign in as `developer`. If an existing account uses that username, pass a different username after `setup-developer`.

  ```sh
  docker compose --env-file .env exec app python -m roomrent.accounts setup-developer
  ```

- The Developer can list, create, disable, and issue recovery codes for Owner and Staff accounts. Owner and Staff have **My account** for their own sign-in settings, and continue to use their assigned property screens. To create a user, sign in as Developer, choose **Manage accounts → Add account**, and share the username and setup code privately. The new user sets a password on the sign-in screen within 24 hours.
- To permanently remove an Owner or Staff login, select **Delete account** next to the user, type their username, and confirm with the Developer password. This ends their sessions, removes their Telegram link, and cancels their setup and recovery codes. Their saved property records stay in RoomRent.
- To link Telegram, confirm your password on your account page, select **Open Telegram**, tap **Start** in the private bot chat, then select **Check connection** in RoomRent. Each Telegram chat can link to one RoomRent account. If your chat already belongs to an Owner, unlink it from the Owner account before linking it to the Developer account, or use a separate Telegram account.
- A linked Developer can send `/start`, tap **Create staff account** or **Create owner account**, send a username and full name such as `sokha Sokha Chan`, and tap **Confirm account**. Privately share the invite with the new user. It expires after 24 hours. They open it in Telegram and tap **Start** to link their chat and receive a password setup message. For an existing pending account, issue a fresh setup or recovery code and have the user send `/setup CODE` in their private bot chat.
- In the password setup message, the new user taps **Set RoomRent password**, checks the username already filled in, and chooses and confirms their first password. Returning Owner and Staff users send `/recover` or tap **Recover RoomRent password** in their linked chat to reset their own password. From a linked Developer chat, send `/recover owner` using the actual Owner or Staff username to issue a recovery code for that account. `/recover` in a Developer chat shows this syntax. Use **Forgot password?** in RoomRent with the account username and the single-use code within 10 minutes.
- Password buttons use `ROOMRENT_APP_URL` from `.env` by default. For phone testing on a trusted local network, the linked Developer can change the bot's links in the private chat with `/boturl http://192.168.1.20:8000`, using the Mac's actual local address. Send `/boturl` to check the current address or `/boturl default` to use `.env` again. Request a fresh code after changing the address. For local phone testing, keep the port binding from [Test on a phone](#test-on-a-phone). Tap **Copy setup code** or **Copy recovery code** to paste the code under **Set up new account** or **Forgot password?**. If the copy button is unavailable, type the displayed code. Keep one copy of RoomRent running with the bot token so it can receive updates.
- In the private Developer bot chat, tap **Account count** or send `/count` to see the current totals by role and setup status.
- Tap **Show users** or send `/users` for usernames, roles, and sign-in status. For the next page, send `/users 2`.
- Each account can save a personal recovery code and change its password. For the Developer account, use the saved code or ask the server terminal for a 30-minute code. A password change, reset, or account disable signs the affected user out on all devices.

  ```sh
  docker compose --env-file .env exec app python -m roomrent.accounts recovery-code developer
  ```

## First billing cycle

1. In **Rooms**, confirm which 11 room numbers are downstairs. The remaining 10 go upstairs.
2. In **Settings**, enter the property information, payment due days, partial-month rule, electricity and water unit rates, Wi-Fi and trash fees, and the optional owner payment QR. Rates use the schedule in effect at the opening of a billing period. Bills use Cambodia dates, and a billing day beyond the end of a short month uses that month's last day.
3. For a walk-in, go straight to step 4. For a bulk import, go to **Excel records** to download the import template. Keep room, phone, and ID cells as text. Import the **Meter Readings** tab with **Import meter history** first, then preview and apply the **Rooms** and **Tenants** tabs through **Import tenant records**. For current tenants whose historical move-in readings are unavailable, use `billing_start_on` and import both readings from that date.
4. In **Rooms**, open a vacant room and choose **Register tenant**. Enter a name and phone number or select a saved tenant. Check the move-in date and suggested floor rent, enter any deposit actually received, and confirm the opening water and electricity readings. Leave readings blank only if staff already recorded them for that room and date. Press **Register tenant** once: the room becomes occupied and the move-in bill is ready to print. No separate booking is needed. If validation fails, the form keeps your entries but no new tenant, payment or agreement is saved.
5. In **Meters**, open a meter to set its physical location and download its QR sticker. From **Home → Record reading**, choose the room and meter, or use **Scan meter QR sticker**. Type the meter number shown on the display. **Take photo** and **Upload photo** can temporarily scan an image and suggest a reading. Choose **Save & add another** to continue to the other meter when it still needs a reading.
6. In **Bills**, open the draft to see its opening meter readings. Use **Record electricity** and **Record water** in the draft to fill in missing cutoff readings for that room and billing date. Issue the bill after both readings are saved, then use **Print Khmer bill** for two copies on one A4 page. Open **Details** to download the PDF, check unit prices, or record payments in the currency received.
7. At move-out, record both closing readings and issue the final invoice. Settle the refundable deposit and download the Khmer refund receipt. Use **Register tenant** in the vacant room for the next move-in.

### Import the tenant register and run staff-assisted billing

- In **Tenants → Excel import**, download the editable workbook to add tenants or update existing contacts. You can also upload the tenant import workbook you already have. Keep each existing `tenant_id` and the column headers. Blank contact fields retain their saved values. For a tenant listed in multiple rooms, use the same contact details in each row. Review the preview, then select **Apply import**. The preview shows each room’s reported deposit. Both contact import modes retain `deposit`, `deposit_currency` (USD or KHR) and optional `deposit_date` per room. Blank amounts keep earlier values; enter 0 explicitly for no deposit. Imports never post receipts or change confirmed agreements.
- **Upgrading from an earlier contacts import:** back up the database, then preview and reapply the original workbook once to restore previously discarded deposits. Under **Rooms → Set up agreement**, check the tenant, original move-in date, floor rent and deposit. Enter the actual deposit receipt date for a positive amount. **Billing begins** defaults to today; choose the date of the opening readings, not necessarily the original move-in. Confirm both readings or use saved staff readings for that date. Completing the form creates one active agreement and move-in bill. For a future move-in, wait until the tenant arrives before confirming.
- To see tenants whose agreements still need confirmation, open **Excel records → Import tenant records**. Choose **Import room assignments and tenant details only**, preview the workbook, then apply it. The room card displays the tenant and offers **Set up agreement**. Confirm the agreement dates, rent, deposits and opening readings when setting up the rental.
- To collect readings in advance, create a meter task in **Tasks** or choose **Request opening readings** on an existing reservation. Staff open the task, take photos and save the two readings for the room and date. When the owner completes move-in, blank meter fields use the staff readings for that date. The move-in invoice appears immediately in **Bills**, with a print button.
- When a monthly draft is generated on its cutoff day, missing closing readings create a staff task. On older drafts, choose **Request cutoff readings**. After staff record both readings, the owner reviews and issues the monthly invoice, then prints it. Telegram alerts use the staff group configured below.
- Staff can see the tenant name and move-in date in **Rooms** and while recording meter readings. For rooms marked **Setup needed**, the date from the tenant register appears as **Reported move-in**. **Monthly readings** shows the tenant and confirmed move-in date for each cutoff, including past cutoffs. Open **Record electricity** or **Record water** to enter the reading and temporarily scan a photo if needed. Move-in readings appear under **Tasks** when requested.
- On the Owner dashboard, choose a **Reading month** to see how many room meters have a reading in that month. On the staff **Monthly readings** screen, **Print meter report** shows the latest electricity and water readings and their dates.
- Staff can open **Monthly readings → Quick reading**, choose the room and meter, then tap **Take photo** or **Upload photo**. RoomRent automatically crops the mechanical counter and fills a clear reading. Supported automatic scans use five whole-unit digits beside the red band for electricity and four whole-unit digits on framed water counters. Use **Zoom in** and **Zoom out** on the photo or the close-up. Tap **Enter manually** to type the value beside the image. If the crop misses the digits, take a closer photo or frame the row using the green box or its four corners. **Save reading** stores the confirmed value, date and staff member; the meter photo is not stored.
- **Bills** groups move-in and monthly invoices by month. Search by room, tenant, invoice number or date. Use **From date** and **To date** to filter by the issue date or the billing cutoff for drafts. Each room also has its own invoice history. Use **Edit invoice template** to change the headings and payment reminder on new invoices. **Test print** uses the saved property details and a demo QR. Use **កែព័ត៌មានផ្ទះជួល** in the preview to edit the property header in **Settings**. You can print the sample or download the PDF without saving an invoice.
- In **Tenants**, choose **Register tenant** for a move-in, or **Add contact only** to save a profile without occupying a room. Use **Show contact details** to reveal phone numbers, Telegram and gender. Use **Open** to view the complete record. RoomRent stores the rental details needed for billing, not new signed contract files. The owner can still view or download older documents, including from **Room history** after move-out. A signed file is not required for move-in.
- Open **Bills → Bill report**, then choose **Monthly** for individual invoices or **Yearly** for totals by month. Both views show regular and final invoices by issue date, current payments and credits applied to those invoices, and what is still due. The report shows USD and KHR separately and counts drafts by their cutoff date.

The app supports manual cash and confirmed bank-transfer records. The payment QR is for display, and refunds are marked in the app after staff return the money. Review OCR suggestions against the original ID or meter display before saving. Test with the actual meter and ID formats during the property pilot.

## Move-in bills and staff tasks

Register a walk-in from a vacant room. For an existing reservation, open the agreement and complete **Move in**. Select **Print move-in bill** right away or download the PDF. The Khmer form uses the same two-copy A4 layout as the monthly bill. It shows the room's agreed rent, move-in date, initial meter readings, any deposit received, and any rent actually paid. The received total counts the deposit and rent payments. Future utility charges appear on monthly bills.

Fill in **Rent paid at move-in** only when money has been received. The app applies it to rent on the following invoices and shows the deduction. Any unused rent credit stays available until applied or recorded as returned after move-out and final billing.

Owners can add tasks for cleaning, repairs, meter readings, inspections, or key handover. Assign a staff name and due date as needed. Turn on the handover task during move-in to add it automatically. Staff sign in with the existing **Meter staff** account and open **Tasks**. For a room-specific meter task, choose **Record meter readings** and save water and electricity for the task date. Both readings are required to complete it.

## Property expenses

Open **Accounting** as the owner and choose the reporting month. Select **Add expense** to record a property bill. Enter its total, currency, first month covered, and number of months. Enter the date paid when you pay the bill. To record a nine-month Wi-Fi bill, enter it once with nine months of coverage. The monthly cost reflects the portion covered, while the month of payment shows the full outgoing payment. USD and KHR totals are shown separately. Use **Edit** to correct an entry or record its payment date later.

Choose **Print profit and loss** for the selected month. Income comes from issued invoices, including unpaid issued bills. When a billing period crosses a calendar boundary, each line is spread across its service days. Monthly operating costs are based on the months each recorded expense covers. Deposit receipts and unapplied advance rent appear in the cash report. The profit and loss report shows USD and KHR separately. Enter a **KHR per USD** rate to show a combined result in USD.

The **Monthly cash report** uses actual receipt and payment dates. It includes cash and bank payments on invoices, rent received in advance, rent returned, deposits received and refunded, and paid expenses. Deposit deductions and credits from prepaid rent are internal transfers. Reversed payment records are omitted. **Bill report** still groups charges by invoice issue date.

### Owner follow-up and receipts

The **Owner action list** on Home links to overdue invoices, bills missing cutoff readings, deposits to settle, unused rent to return, and overdue staff tasks. Open an invoice's **Payment history** to print or download a Khmer receipt for an active cash or bank payment. Each partial payment gets its own receipt.

### Verify or restore a backup

**Settings → Backups → Download backup** exports property records, photos, and agreements. For backups that also preserve users and their Telegram links, use the server terminal and keep the file private.

```sh
docker compose --env-file .env exec app python -m roomrent.backup create /var/lib/roomrent/full-backup.sqlite3
```

To verify or restore a backup with a Python installation of RoomRent, run:

```sh
python -m roomrent.backup verify roomrent-2026-12-06.sqlite3
python -m roomrent.backup restore roomrent-2026-12-06.sqlite3 data/restored.sqlite3
```

For Docker, place the downloaded file in the project folder, substituting its actual name in the following command:

```sh
docker compose run --rm --no-deps -v "$PWD/roomrent-2026-12-06.sqlite3:/restore.sqlite3:ro" app \
  python -m roomrent.backup restore /restore.sqlite3 /var/lib/roomrent/restored.sqlite3
```

The restore command creates a new database and verifies its source before copying. To use the restored database with Docker, add `ROOMRENT_DB_FILENAME=restored.sqlite3` to `.env` and recreate the app. For a Python installation, set `ROOMRENT_DB=data/restored.sqlite3` before launching the app. Sign in again after switching. A property-only restore uses the configured Owner and Staff passwords from `.env` for initial sign-in. Run `setup-developer` and recreate any additional accounts after a property-only restore.

## Old meter readings and tenant service fees

- In **Excel records → Import meter history**, download the meter history template. Enter one row per room and reading date in **Meter Readings**. Enter the full water meter number in m³ and the full electricity meter number in kWh. For example, two water readings of 20 and 26 give a usage of 6 m³. Use the dates when the readings were taken, especially the dates on which billing periods start and end. Preview the readings, fix conflicting entries, then select **Import meter readings**.
- Open a room’s rental agreement, then **Services & fees**. Set each of Wi-Fi and trash to **Use property price**, **Custom monthly amount**, or **Exclude from bill**. The chosen rates apply to periods starting on or after the effective date. Use **Settings → Utility and fixed fees** to change the property prices for agreements that use them.
- To print Room 001, open **Bills**, search for `001`, and choose the period. Review and issue a draft to make **Print Khmer bill** available. The two-copy A4 bill lists rent, water, electricity, and the fixed services selected for that agreement.

## Khmer monthly readings in the staff group

New move-in or no room due today? [Run a one-room test](TELEGRAM.md#test-one-room-without-billing) instead of changing dates or confirming a real bill.

Use a **private staff group** for `ROOMRENT_TELEGRAM_CHAT_ID`. Set `ROOMRENT_TELEGRAM_INVOICE_CHAT_ID` to a second private group's negative ID to send only issued invoices there. If blank, PDFs still go to staff. Everyone in the destination group sees tenant details and the payment QR. [Set up both groups](TELEGRAM.md#separate-staff-and-invoice-groups) and [rehearse a four-room round](TELEGRAM.md#record-multiple-rooms) before going live.

Set the token and `ROOMRENT_TELEGRAM_TASK_ALERTS=1` as described below. Each collector and approver links their own active Owner or Staff account through **My account → Telegram**. Run only one bot receiver. Local Docker users rebuild the app; existing webhook installations must re-run `python -m roomrent.webhook` after upgrading to subscribe to button callbacks.

For two or more rooms, start all once, send one three-photo album per room and confirm the reviewed list once. The immediate-issuance shortcut below applies only to **single-room** edits.

1. On the Cambodian billing date, new monthly tasks awaiting readings are grouped by assignee. Tap the room number in the Khmer reminder. The room sign is required only for album recognition. **📋 បន្ទប់ត្រូវកត់ថ្ងៃនេះ** on the group test message or a previous PDF reopens today's list. You can also reply to the bot with **កត់ត្រា**. Only active agreements with open monthly cutoff tasks due today appear.
2. Use Telegram **Reply** on the bot's water prompt with one water photo, then **Reply** to the electricity prompt with one electricity photo. Alternatively, when both readings are blank, [send a single three-photo album](TELEGRAM.md#three-photo-albums) with the room sign and both meters. Already recorded readings are reused. If recognition fails, reply with another photo or type the value in Khmer or Western digits.
3. The collector or a linked Owner checks the room, date and both numbers. **✏️ កែប្រែ** → **ទឹក** or **ភ្លើង** lets you replace a suggestion with a number or new photo. For a wrong room, **❌ បោះបង់** discards the draft; select the correct room and start again. Only the latest buttons are valid.
4. **If exactly one reading is missing**, check the other value first. Choose **✏️ កែប្រែ** → the missing meter. When the bot warns about immediate issuance, **replying with the number saves both readings, issues the real monthly invoice and sends the PDF to the group**, without a separate confirmation. Use Back or Cancel instead if the other value is wrong.
5. Photos, ordinary replies outside Edit and corrections to a complete pair still require **✅ បញ្ជាក់**. If billing checks fail, correct the data or property settings before retrying. If PDF delivery fails after issuance, **🔄 ផ្ញើម្ដងទៀត** retries the same invoice. Nothing is sent to a physical printer.

RoomRent keeps numeric drafts, not meter image files. Cancelling does not delete original Telegram messages, confirmed readings or invoices. Use **Bills** for older invoices. Private chat commands remain available separately.

## Telegram quick room record

In the private bot chat, a linked Owner or Staff member can tap **Quick room record** or send `/record`. The bot lists rooms with monthly readings due today. Send the room number sign, electricity meter, and water meter photos in that order. The bot shows the tenant name and move-in date after it identifies the room and includes them with both readings in the final review. When it finds a digit window, it replies with a close-up. Tap the photo to zoom. Correct the room or enter a reading manually with `/room 003`, `/electricity 00576`, or `/water 0056`, then tap **Confirm room**. For a room marked **Setup needed**, the bot labels the date **Reported move-in** and asks for an active agreement before confirmation. Use `/cancelrecord` to discard the current photo set.

Confirmation saves today's meter readings, not the photos. The original photos remain in the Telegram conversation unless deleted there. Saving both readings completes open meter tasks for that room and date, whether staff use the web app or Telegram. For a monthly cutoff, the bot issues that room's invoice when RoomRent has the required readings and billing settings, then sends the PDF to the same private chat. If a billing condition blocks issuance, the bot shows the reason. Send `/retryinvoice` after resolving it or if the PDF could not be delivered. It uses the most recent invoice from a Telegram room record, even after staff start the next room. On other dates the bot saves the readings without creating an invoice.

## Telegram single-meter photo test

Linked Owner and Staff accounts can try a meter scan in the private bot chat. Send `/scan 003 water` or `/scan 003 electricity` with the actual room number. When the bot shows the room and meter, take one photo and send it as a reply. You can also attach a photo with the command as its caption. The bot replies with the digits when the reading is clear, or asks you to recheck when it is unclear. It includes a close-up when it finds the digit window. Compare the digits with the photo, then record the value in RoomRent. This test does not save a reading or photo in the property records.

## Optional Telegram task alerts

Staff tasks are available in RoomRent. Set `ROOMRENT_TELEGRAM_TASK_ALERTS=1` in `.env` if you also want task messages in a Telegram group.

1. Create a bot with [BotFather](https://t.me/BotFather), add it to your staff Telegram group, and send a command such as `/start@YourBotName` in that group. Set its private token as `ROOMRENT_TELEGRAM_TOKEN` in `.env`.
2. Recreate the container with `docker compose --env-file .env up -d --build`. Run `docker compose exec app python -m roomrent.tasks` to list group IDs seen by the bot.
3. Add the staff group's numeric ID as `ROOMRENT_TELEGRAM_CHAT_ID` in `.env`, then run `docker compose --env-file .env up -d` again.
4. Choose **Notify staff in Telegram** when adding tasks. While RoomRent is running, the bot sends an assignment alert and sends an 8 a.m. Cambodia-time reminder for tasks created for a later date that are still open when due. The alert includes the task type, room, and due date. Staff open RoomRent for the instructions and to mark the task done.

Enter a staff member's Telegram `@username` in **Assign to** to mention them in the group. For automatic meter tasks and tasks without an assignee, you can set `ROOMRENT_TELEGRAM_STAFF_USERNAME=@username` in `.env` and recreate the container. Use the username of a staff member in the group.

To verify the bot connection, run `docker compose --env-file .env exec app python -m roomrent.tasks --check`. The command prints the bot username or an error with the HTTP status when Telegram provides one. If you change the token, run `docker compose --env-file .env up -d` before checking again.

Run `docker compose --env-file .env exec app python -m roomrent.tasks --test-message` to send a test alert to the configured group. If Telegram reports the group has a new ID, put the printed `ROOMRENT_TELEGRAM_CHAT_ID` value in `.env` and run `docker compose --env-file .env up -d` before testing again. A new task's delivery status appears in the owner's **Open tasks** list. If it shows **Failed**, run `docker compose --env-file .env logs app` to see the error.

## Tests

```sh
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

The tests use fictional records and cover billing and separate currency balances, meter replacements, tenant handover, deposit refunds, Excel import rollback, QR stickers, and staff permissions.

## MVP requirements

RoomRent-System is a phone-friendly rental management app for a 21-room property in Cambodia. The first release covers direct tenant registration, daily meter readings, monthly Khmer invoices, payments, and move-out refunds.

## Property and pricing

| Floor        |  Rooms | Monthly base rent per room |
| ------------ | -----: | -------------------------- |
| Ground floor |     11 | **50 USD**                 |
| First floor  |     10 | **40 USD**                 |
| **Total**    | **21** |                            |

These are the initial base rents. In **Settings → Utility and fixed fees → Base rent by floor**, choose an effective date, set both amounts and currencies, and select **Save base rents**. The history lists the saved prices. New move-ins use the rate in effect on their move-in date as a suggestion. Each agreement bills the rent agreed at move-in.

Every monthly bill includes room rent, metered electricity, metered water, a fixed Wi-Fi fee, and a fixed trash fee. The owner configures the utility rates and fee amounts, their currencies, and when price changes take effect. Each rental agreement stores the tenant's agreed rent and billing schedule. The owner confirms which room numbers belong to each floor during setup.

## Workflows to build

| Workflow               | What the owner or staff can do                                                                                                                                                                                                                                                                                                                                                        |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Rooms and registration | Register a new or returning tenant directly in a vacant room. Record the refundable deposit amount, currency and date received. Existing reservations can still be completed or cancelled.                                                                                                                                                                                            |
| Tenant registration    | Photograph a tenant ID card, extract the name and ID number, and confirm or correct them. Keep an ID photo when needed. Record phone, Telegram, and bank details for refunds, including bank, account holder, and account number. Include ABA, ACLEDA, and Other in the bank list.                                                                                                    |
| Move-in                | Create a rental agreement with the tenant, room, move-in date, agreed monthly rent, billing day, and opening electricity and water readings. Give each room agreement its own billing history when a tenant rents multiple rooms.                                                                                                                                                     |
| Daily utility readings | Scan the meter's QR sticker to select the correct room and meter, then photograph the display. Read the value from the photo, show the previous reading for comparison, and let staff confirm or correct the value before saving the reading, timestamp, and staff record (without meter image bytes). Allow manual room selection and entry when a sticker or photo is hard to scan. |
| Monthly billing        | Automatically create a draft on each agreement's billing date. Show missing readings, missing prices, and unusual readings so staff can resolve them before issuing the bill.                                                                                                                                                                                                         |
| Khmer invoices         | Preview, print, and download an A4 PDF with a tenant copy and an owner copy on one sheet.                                                                                                                                                                                                                                                                                             |
| Payments               | Record cash or confirmed bank payments with date, amount, currency, and a transfer reference when applicable. Accept full or partial payments and show the remaining balance in each currency.                                                                                                                                                                                        |
| Move-out and refund    | Capture the final meter readings, close the agreement, issue the final invoice, settle the deposit, and print a Khmer refund receipt after returning the money.                                                                                                                                                                                                                       |
| Excel records          | Import the existing tenant register from Excel and export room, tenant, and rental records to Excel.                                                                                                                                                                                                                                                                                  |

## Meter readings and monthly invoices

The room's floor and the meter's physical location are separate fields. For example, an upper-floor room can have its water meter downstairs. Give each physical meter its own QR sticker and link it to the room and utility type. Save decimal digits as displayed by the meter. Flag unreadable photos and decreasing readings for review. For a meter replacement, save the old meter's closing reading and the new meter's opening reading so usage can be calculated across both meters.

| Invoice line | Calculation                                                         |
| ------------ | ------------------------------------------------------------------- |
| Room rent    | Agreed monthly rent for the room                                    |
| Electricity  | (Closing reading − opening reading) in kWh × electricity unit price |
| Water        | (Closing reading − opening reading) in m³ × water unit price        |
| Wi-Fi        | Fixed monthly fee                                                   |
| Trash        | Fixed monthly fee                                                   |

Confirmed daily readings give staff a reading history. Billing uses the confirmed readings for the start and end of the billing period. Create at most one active monthly invoice per agreement and billing period, including when the billing job is retried. Save the readings, rates, dates, and amounts used at issuance so the same invoice can be reprinted later. Record the reason for corrections to an issued invoice.

The Khmer A4 invoice (វិក្កយបត្រ) uses Khmer OS Siemreap and shows the invoice number, room, tenant name, gender and phone, billing period, issue and due dates, itemized charges, old and new meter readings, usage, signature space, and separate KHR and USD columns. On a new installation, numbers start at 001 when the first bill is issued. Issued and voided bills retain their number. In **Settings**, enter the property address, upload the owner's payment QR, and fill in **QR bank and account holder** before issuing the invoice. Both copies show the property address and payment QR. The account name appears above the top QR. Reprints use the property and QR details saved at issuance. Unit prices are visible in the bill details. Keep deposit movements in the deposit record, with a separate refund receipt.

**Fictional billing example.** A ground-floor room uses 100 kWh at 1,000 KHR per kWh and 6 m³ at 2,000 KHR per m³. With fictional Wi-Fi and trash fees of 10,000 KHR and 5,000 KHR, the invoice shows **50 USD + 127,000 KHR**. The property owner still needs to confirm the actual utility rates and fixed fees.

## Tenant handover and deposit

Close the outgoing tenant's agreement with the move-out date and final readings. The final bill uses that tenant's utility usage and the agreed partial-month rule for rent, Wi-Fi, and trash. Show any unpaid balance alongside the deposit settlement.

Record how much of the deposit was received, any agreed deductions and their reasons, and the amount still owed back. Verify the saved bank details with the tenant before transferring a refund. Record the refund amount, date, method, and transfer reference when applicable. Once the refund is complete, issue the Khmer receipt.

Create a separate agreement and deposit record for the incoming tenant. Capture their own opening readings and keep charges or refunds tied to the original agreement. Track usage between the outgoing and incoming readings as vacancy usage.

## Excel and staff access

- Preview workbook imports before saving. Preserve leading zeros on room numbers, phone numbers, and IDs. Flag overlapping occupancy, duplicate agreements, missing fields, and uncertain floor assignments for review. Use the verified room list to resolve differences between the existing tenant sheets.
- Export an `.xlsx` register for all rooms or filter by floor, occupancy, or move-out date. Include room, floor, tenant contact, agreement dates, rent, and deposit or refund status.
- Limit full ID, ID photo, and bank details to authorized staff. Offer a restricted export for full tenant details when needed. Use fictional tenants, example photos, and payment placeholders in this public repository.

## Build order and acceptance checks

| Milestone                          | Done when                                                                                                                                                                                                                                                                                                |
| ---------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1. Rooms, tenants, and Excel       | Staff can set up 11 ground-floor and 10 upper-floor rooms, review an Excel import, register a tenant, and export the register by floor.                                                                                                                                                                  |
| 2. Phone scanning                  | Staff can confirm fields from a sample ID photo and record both utilities using QR stickers and meter photos. Test representative ID cards and physical meter displays, including decimal readings and photos that need correction.                                                                      |
| 3. Billing, printing, and payments | A fictional agreement gets one automatically generated monthly draft. The five charges calculate correctly, Khmer text prints on both A4 copies, and a partial payment leaves the correct balance. Check missing readings, price changes, and retries.                                                   |
| 4. Move-out and pilot              | Staff can close a lease, retain its final bill, refund the deposit, and move another tenant into the same room. The closing and opening readings assign usage correctly across the two agreements and any vacancy. Run one complete billing cycle with fictional data before importing verified records. |

## Owner decisions before the first live bill

- Confirm the room numbers on each floor and the agreed rent for each rental.
- Confirm electricity and water unit rates, Wi-Fi and trash fees, and the currency for each charge.
- Confirm the billing cutoff and payment due date. Confirm whether these follow each move-in date or use one schedule for the whole property. Decide how to handle a billing day that falls beyond the end of a shorter month.
- Confirm how to charge rent, Wi-Fi, and trash for a partial month, and whether a late fee applies.

## Serverless deployment

See [deployment and migration instructions](deploy/README.md). Local Docker Compose remains supported. Meter photos are processed temporarily and are not saved for new readings.
