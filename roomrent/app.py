import asyncio
import hmac
import json
import logging
import os
import secrets
import sqlite3
import psycopg
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from threading import Lock

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

from . import business as ledger
from . import accounting, accounts, backup, media, tasks, telegram_recovery, workbook, serverless, postgres
from .store import UTILITIES, FormError, calendar_date, choice, clean, database, initialize, many, one, photo_mime_type, require, today

LOGGER = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
COOKIE = "roomrent_session"
SESSION_SECONDS = 12 * 60 * 60
MAX_BODY = 12_000_000
EXCEL_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def secure_cookie():
    return os.getenv("ROOMRENT_SECURE_COOKIE") == "1"


def automatic_billing():
    with database(write=True) as db:
        ledger.create_drafts(db, today())


async def billing_loop():
    while True:
        try:
            await asyncio.to_thread(automatic_billing)
        except (sqlite3.Error, psycopg.Error):
            LOGGER.exception("Monthly billing could not run.")
        await asyncio.sleep(60)


async def telegram_loop():
    while True:
        try:
            await asyncio.to_thread(tasks.deliver_notifications)
        except (sqlite3.Error, psycopg.Error):
            LOGGER.exception("Telegram task notifications could not run.")
        await asyncio.sleep(15)


async def telegram_recovery_loop(bot_key):
    offset = None
    last_update = time.monotonic()
    failures = 0
    short_until = 0
    connected = False
    while True:
        if time.monotonic() - last_update > 24 * 60 * 60:
            offset = None
        delay = 1
        try:
            # Some networks interrupt idle connections. After a failure, check for
            # queued taps promptly, keeping the same offset and a single receiver.
            timeout = 1 if time.monotonic() < short_until else 5
            offset, received = await asyncio.to_thread(telegram_recovery.poll, bot_key, offset, timeout=timeout)
            if not connected:
                tasks.LOGGER.info("Telegram polling connected.")
                connected = True
            failures = 0
            if received:
                last_update = time.monotonic()
                delay = 0
        except tasks.TelegramError as error:
            connected = False
            if error.status_code is None and error.retry_after is None:
                delay = min(2 ** failures, 15)
                failures = min(failures + 1, 4)
                short_until = time.monotonic() + 60
            else:
                delay = max(10, error.retry_after or 10)
            if error.status_code == 409:
                LOGGER.warning("Telegram returned HTTP 409. Check for another running bot instance or a Telegram webhook.")
            else:
                LOGGER.warning("Telegram polling failed (%s); retrying in %ss.", error.diagnostic, delay)
        except (sqlite3.Error, psycopg.Error):
            LOGGER.exception("Telegram account processing could not run.")
            delay = 30
        await asyncio.sleep(delay)


@asynccontextmanager
async def lifespan(app):
    serverless.validate()
    initialize()
    accounts.bootstrap()
    app.state.attempts = {}
    app.state.attempts_lock = Lock()
    workers = []
    if not serverless.enabled():
        workers.append(asyncio.create_task(billing_loop()))
        if tasks.telegram_target():
            workers.append(asyncio.create_task(telegram_loop()))
        if bot_key := tasks.telegram_bot_key():
            workers.append(asyncio.create_task(telegram_recovery_loop(bot_key)))
    try:
        yield
    finally:
        for worker in workers:
            worker.cancel()
        for worker in workers:
            with suppress(asyncio.CancelledError):
                await worker


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


class AccessError(Exception):
    def __init__(self, message, code):
        self.message, self.code = message, code


@app.exception_handler(FormError)
async def bad_form(request, error):
    return JSONResponse({"error": str(error)}, status_code=422)


@app.exception_handler(AccessError)
async def access_error(request, error):
    return JSONResponse({"error": error.message}, status_code=error.code)


@app.exception_handler(psycopg.IntegrityError)
@app.exception_handler(sqlite3.IntegrityError)
async def write_conflict(request, error):
    return JSONResponse({"error": "A matching record already exists or a required field conflicts. Refresh and check the record."},
                        status_code=409)


@app.middleware("http")
async def privacy_headers(request, call_next):
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        declared = request.headers.get("content-length")
        if not declared or not declared.isdigit() or int(declared) > MAX_BODY:
            return JSONResponse({"error": "The request is too large or has an unknown size."}, status_code=413)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: blob:; font-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'; object-src 'none'"
    )
    return response


def session_record(db, token):
    return one(db, """
        SELECT s.token,s.csrf,s.account_id,a.role,a.username,a.name FROM sessions s JOIN accounts a ON a.id=s.account_id
        WHERE s.token=? AND s.expires_at>? AND a.active=1
    """, (token, int(time.time())))


def session(request: Request):
    token = request.cookies.get(COOKIE, "")
    with database() as db:
        current = session_record(db, accounts.digest(token))
    if current is None:
        raise AccessError("Sign in to continue.", 401)
    if request.method not in ("GET", "HEAD"):
        sent = request.headers.get("x-csrf-token", "")
        if not sent.isascii() or not hmac.compare_digest(sent, current["csrf"]):
            raise AccessError("Refresh the page and try again.", 403)
    return current


def owner(user=Depends(session)):
    if user["role"] != "owner":
        raise AccessError("Owner access is required.", 403)
    return user


def property_user(user=Depends(session)):
    if user["role"] not in accounts.ROLES:
        raise AccessError("Owner or staff access is required.", 403)
    return user


def developer(user=Depends(session)):
    if user["role"] != accounts.DEVELOPER:
        raise AccessError("Developer access is required.", 403)
    return user


def limit_account_attempts(request, operation):
    site = request.client.host if request.client else "local"
    key = (operation, site)
    if serverless.enabled():
        # Use a shared counter rather than resettable per-instance memory.
        now = int(time.time())
        with database(write=True) as db:
            db.execute("DELETE FROM account_attempts WHERE window_start<?", (now - 60,))
            db.execute("""
                INSERT INTO account_attempts(operation,site,window_start,attempts) VALUES (?,?,?,1)
                ON CONFLICT(operation,site) DO UPDATE SET attempts=account_attempts.attempts+1
            """, (operation, site, now))
            count = one(db, "SELECT attempts FROM account_attempts WHERE operation=? AND site=?", (operation, site))["attempts"]
        if count > 12:
            raise AccessError("Too many attempts. Try again in one minute.", 429)
        return
    now = time.monotonic()
    attempts = request.app.state.attempts
    with request.app.state.attempts_lock:
        if len(attempts) > 128:
            for stale in [item for item, value in attempts.items() if value[0] + 60 < now]:
                attempts.pop(stale, None)
        window, count = attempts.get(key, (now, 0))
        if window + 60 < now:
            window, count = now, 0
        if count >= 12:
            raise AccessError("Too many attempts. Try again in one minute.", 429)
        attempts[key] = (window, count + 1)


def confirm_current_password(db, user, body):
    if not session_record(db, user["token"]):
        raise AccessError("Sign in to continue.", 401)
    account = one(db, "SELECT * FROM accounts WHERE id=?", (user["account_id"],))
    if not accounts.matches_password(account, body.get("current_password")):
        raise FormError("Check your current password.")


@app.post("/api/login")
def login(request: Request, response: Response, body: dict):
    limit_account_attempts(request, "login")
    legacy_role = body.get("role") if "username" not in body else None
    handle = accounts.username(body.get("username", legacy_role))
    secret = body.get("password")
    with database() as db:
        account = one(db, "SELECT * FROM accounts WHERE username=?", (handle,))
    if not accounts.matches_password(account, secret) or (legacy_role is not None and account["role"] != legacy_role):
        raise AccessError("Check the username and password.", 401)
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    with database(write=True) as db:
        if not one(db, "SELECT id FROM accounts WHERE id=? AND active=1 AND password_hash=?",
                   (account["id"], account["password_hash"])):
            raise AccessError("Check the username and password.", 401)
        current = int(time.time())
        old_token = accounts.digest(request.cookies.get(COOKIE, ""))
        db.execute("DELETE FROM sessions WHERE expires_at<=? OR token=?", (current, old_token))
        db.execute("INSERT INTO sessions(token,role,csrf,expires_at,account_id) VALUES (?,?,?,?,?)",
                   (accounts.digest(token), account["role"], csrf, current + SESSION_SECONDS, account["id"]))
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                        secure=secure_cookie(), samesite="strict")
    return {"role": account["role"], "csrf": csrf}


@app.get("/api/session")
def get_session(user=Depends(session)):
    return {key: user[key] for key in ("role", "csrf", "account_id", "username", "name")} | {"today": today().isoformat()}


@app.post("/api/logout")
def logout(response: Response, user=Depends(session)):
    with database(write=True) as db:
        db.execute("DELETE FROM sessions WHERE token=?", (user["token"],))
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.post("/api/password/reset")
def recover_password(request: Request, body: dict):
    limit_account_attempts(request, "recover")
    with database(write=True) as db:
        accounts.recover(db, body, tasks.telegram_bot_key())
    return {"ok": True}


@app.post("/api/account/password")
def change_password(request: Request, response: Response, body: dict, user=Depends(session)):
    limit_account_attempts(request, "confirm")
    with database(write=True) as db:
        confirm_current_password(db, user, body)
        accounts.replace_password(db, user["account_id"], accounts.confirmed_password(body))
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.post("/api/account/recovery-code")
def personal_recovery_code(request: Request, body: dict, user=Depends(session)):
    limit_account_attempts(request, "confirm")
    with database(write=True) as db:
        confirm_current_password(db, user, body)
        return accounts.issue_code(db, user["account_id"], accounts.PERSONAL_RECOVERY_SECONDS)


@app.get("/api/account/telegram")
def telegram_account(user=Depends(session)):
    key = tasks.telegram_bot_key()
    with database() as db:
        link = one(db, "SELECT 1 FROM telegram_account_links WHERE account_id=? AND bot_key=?",
                   (user["account_id"], key))
    return {"available": key is not None, "linked": link is not None}


@app.post("/api/account/telegram/link")
def link_telegram_account(request: Request, body: dict, user=Depends(session)):
    limit_account_attempts(request, "confirm")
    name = telegram_recovery.bot_username()
    with database(write=True) as db:
        confirm_current_password(db, user, body)
        return telegram_recovery.start_pairing(db, user["account_id"], name)


@app.post("/api/account/telegram/unlink")
def unlink_telegram_account(request: Request, body: dict, user=Depends(session)):
    limit_account_attempts(request, "confirm")
    with database(write=True) as db:
        confirm_current_password(db, user, body)
        telegram_recovery.unlink(db, user["account_id"])
    return {"ok": True}


@app.get("/api/accounts")
def list_accounts(user=Depends(developer)):
    with database() as db:
        return accounts.list_accounts(db)


@app.post("/api/accounts")
def create_account(request: Request, body: dict, user=Depends(developer)):
    limit_account_attempts(request, "confirm")
    with database(write=True) as db:
        confirm_current_password(db, user, body)
        return accounts.create_account(db, body)


@app.post("/api/accounts/{account_id}/recovery-code")
def account_recovery_code(account_id: int, request: Request, body: dict, user=Depends(developer)):
    limit_account_attempts(request, "confirm")
    with database(write=True) as db:
        confirm_current_password(db, user, body)
        return accounts.issue_code(db, account_id, accounts.RESET_SECONDS)


@app.put("/api/accounts/{account_id}/status")
def change_account_status(account_id: int, request: Request, body: dict, user=Depends(developer)):
    if account_id == user["account_id"]:
        raise FormError("You cannot disable your own account.")
    limit_account_attempts(request, "confirm")
    with database(write=True) as db:
        confirm_current_password(db, user, body)
        accounts.set_active(db, account_id, body.get("active"))
    return {"ok": True}


@app.delete("/api/accounts/{account_id}")
def delete_account(account_id: int, request: Request, body: dict, user=Depends(developer)):
    limit_account_attempts(request, "confirm")
    with database(write=True) as db:
        confirm_current_password(db, user, body)
        accounts.delete_account(db, account_id, body.get("username"))
    return {"ok": True}


@app.get("/api/overview")
def overview(include_actions: bool = False, meter_month: str | None = None, user=Depends(property_user)):
    with database() as db:
        db.execute("BEGIN")
        rooms = ledger.room_list(db)
        result = {"rooms": rooms, "meters": ledger.meter_list(db)}
        if user["role"] == "staff":
            result["rooms"] = [
                {key: room[key] for key in ("id", "floor", "state", "needs_setup", "tenant", "start_on")}
                | ({key: room[key] for key in ("registered_name", "reported_move_in")} if room["needs_setup"] else {})
                for room in rooms
            ]
        else:
            totals = {"USD": 0, "KHR": 0}
            counts = {"draft": 0, "overdue": 0}
            overdue = []
            day = today().isoformat()
            for item in many(db, """
                SELECT i.id,i.number,i.status,i.snapshot,i.due_on,l.room FROM invoices i
                JOIN leases l ON l.id=i.lease WHERE i.status<>'void' ORDER BY i.due_on,i.id
            """):
                if item["status"] == "draft":
                    counts["draft"] += 1
                    continue
                _, balance = ledger.payment_summary(db, item["id"], json.loads(item["snapshot"])["totals"])
                for currency, amount in balance.items():
                    totals[currency] += amount
                if any(balance.values()) and item["due_on"] < day:
                    counts["overdue"] += 1
                    overdue.append({key: item[key] for key in ("id", "number", "room", "due_on")} | {"balance": balance})
            result.update(totals=totals, counts=counts, floor_rents=ledger.floor_rents_on(db, day))
            if include_actions:
                result["actions"] = ledger.owner_actions(db, day, overdue)
                report = ledger.monthly_meter_report(db, meter_month if meter_month is not None else day[:7])
                result["meter_progress"] = {key: report[key] for key in ("month", "recorded", "total")}
        return result


@app.put("/api/floors")
def floors(body: dict, user=Depends(owner)):
    with database(write=True) as db:
        ledger.set_floors(db, body)
    return {"ok": True}


@app.get("/api/tenants")
def tenants(user=Depends(owner)):
    with database() as db:
        return many(db, """
            SELECT t.id,t.name,t.phone,t.telegram,t.bank,t.gender,
            (SELECT group_concat(room,', ') FROM (
                SELECT room FROM leases l WHERE l.tenant=t.id AND l.state IN ('reserved','active')
                UNION SELECT room FROM room_registrations r WHERE r.tenant=t.id
            ) AS room_list) AS rooms
            FROM tenants t ORDER BY name,id
        """)


@app.get("/api/tenants/{tenant_id}")
def tenant(tenant_id: int, user=Depends(owner)):
    with database() as db:
        record = require(one(db, "SELECT * FROM tenants WHERE id=?", (tenant_id,)), "Tenant not found.")
        record["agreements"] = many(db, "SELECT id,room,state,start_on,end_on FROM leases WHERE tenant=? ORDER BY id DESC",
                                    (tenant_id,))
        return record


@app.post("/api/tenants")
def new_tenant(body: dict, user=Depends(owner)):
    with database(write=True) as db:
        return {"id": ledger.save_tenant(db, body)}


@app.put("/api/tenants/{tenant_id}")
def edit_tenant(tenant_id: int, body: dict, user=Depends(owner)):
    with database(write=True) as db:
        return {"id": ledger.save_tenant(db, body, tenant_id)}


@app.get("/api/agreements")
def agreements(room: str | None = None, user=Depends(owner)):
    with database() as db:
        return many(db, """
            SELECT l.*,t.name AS tenant_name,r.floor FROM leases l JOIN tenants t ON l.tenant=t.id
            JOIN rooms r ON l.room=r.id WHERE (? IS NULL OR l.room=?) ORDER BY l.id DESC
        """, (room, room))


@app.get("/api/agreements/{lease_id}")
def agreement(lease_id: int, user=Depends(owner)):
    with database() as db:
        db.execute("BEGIN")
        item = ledger.lease_by_id(db, lease_id)
        settlements, held = ledger.deposit_balance(db, item)
        item.update(settlements=settlements, held=held, vacancy=ledger.vacancy_usage(db, item))
        item["document"] = one(db, "SELECT uploaded_on FROM agreement_documents WHERE lease=?", (lease_id,))
        profile = one(db, """
            SELECT name,gender,phone,telegram,identity_number,identity_photo,bank,bank_holder,bank_account
            FROM tenants WHERE id=?
        """, (item["tenant"],))
        item["tenant_profile"] = profile
        item["bank"] = {key: profile[key] for key in ("bank", "bank_holder", "bank_account")}
        if item["state"] == "active":
            item["services"] = ledger.current_services(db, item)
        item["invoices"] = many(db, "SELECT id,number,status,period_start,period_end FROM invoices WHERE lease=? ORDER BY period_start,id",
                                (lease_id,))
        if item["state"] == "reserved":
            item["opening_task"] = one(db, """
                SELECT t.due_on FROM meter_requests r JOIN staff_tasks t ON t.id=r.task
                WHERE r.lease=? AND r.invoice IS NULL AND t.state<>'cancelled' ORDER BY t.id DESC LIMIT 1
            """, (lease_id,))
        if item["start_on"]:
            bill = ledger.move_in_bill(db, item)
            item["move_in_bill"] = {key: bill[key] for key in ("advance", "remaining", "refund")}
        return item


@app.get("/api/agreements/{lease_id}/document")
def get_agreement_document(lease_id: int, download: bool = False, user=Depends(owner)):
    with database() as db:
        document = require(one(db, "SELECT mime,content FROM agreement_documents WHERE lease=?", (lease_id,)),
                           "No signed agreement has been uploaded.")
    extension = "pdf" if document["mime"] == "application/pdf" else "jpg"
    disposition = "attachment" if download else "inline"
    return Response(document["content"], media_type=document["mime"], headers={
        "Content-Disposition": f'{disposition}; filename="agreement-{lease_id}.{extension}"',
    })


@app.post("/api/rooms/{room}/register")
def register_room(room: str, body: dict, user=Depends(owner)):
    with database(write=True) as db:
        return {"id": ledger.register_move_in(db, room, body, user["username"])}


@app.post("/api/room-registrations/{room}/activate")
def activate_registration(room: str, body: dict, user=Depends(owner)):
    # Validate the exact registration the owner reviewed. Booking and move-in
    # must roll back together if either opening reading or any date is invalid.
    with database(write=True) as db:
        registration = one(db, """
            SELECT tenant,reported_move_in,reported_deposit,reported_currency,reported_deposit_on
            FROM room_registrations WHERE room=?
        """, (room,))
        if not registration or registration != body.get("registration"):
            raise FormError("Room details changed. Refresh the page and review the agreement again.")
        if registration["reported_deposit"] is not None and body.get("deposit") in (None, ""):
            raise FormError("Confirm the deposit amount. Enter 0 for no deposit.")
        calendar_date(body.get("billing_start_on"), "Start billing on")
        identifier = ledger.create_booking(db, {
            **body, "room": room, "tenant": registration["tenant"], "booked_on": body.get("start_on"),
        })
        ledger.move_in(db, identifier, body, user["username"])
        return {"id": identifier}


@app.post("/api/agreements")
def booking(body: dict, user=Depends(owner)):
    with database(write=True) as db:
        identifier = ledger.create_booking(db, body)
        if body.get("planned_move_in"):
            schedule_opening_readings(db, identifier, body["planned_move_in"])
        return {"id": identifier}


@app.get("/api/agreements/{lease_id}/services")
def agreement_services(lease_id: int, effective_on: str | None = None, user=Depends(owner)):
    with database() as db:
        return ledger.fixed_fees_view(db, lease_id, effective_on)


@app.put("/api/agreements/{lease_id}/services")
def save_agreement_services(lease_id: int, body: dict, user=Depends(owner)):
    with database(write=True) as db:
        ledger.save_fixed_fees(db, lease_id, body)
    return {"ok": True}


@app.post("/api/agreements/{lease_id}/{action}")
def agreement_action(lease_id: int, action: str, body: dict, user=Depends(owner)):
    with database(write=True) as db:
        if action == "move-in":
            ledger.move_in(db, lease_id, body, user["username"])
        elif action == "move-out":
            ledger.move_out(db, lease_id, body, user["username"])
        elif action == "cancel":
            ledger.cancel_booking(db, lease_id)
        elif action == "settle":
            return {"id": ledger.settle_deposit(db, lease_id, body)}
        elif action == "refund-advance":
            ledger.refund_rent_advance(db, lease_id, body)
        else:
            raise FormError("Select an agreement action.")
    return {"ok": True}


@app.post("/api/agreements/{lease_id}/opening-readings/request")
def request_opening_readings(lease_id: int, body: dict, user=Depends(owner)):
    with database(write=True) as db:
        return {"id": schedule_opening_readings(db, lease_id, body.get("on_date"))}


def schedule_opening_readings(db, lease_id, value):
    day = calendar_date(value, "Move-in date", future=True).isoformat()
    agreement = ledger.lease_by_id(db, lease_id)
    if agreement["state"] != "reserved" or day < agreement["booked_on"]:
        raise FormError("Choose a date on or after the booking date of a reserved room.")
    return tasks.request_meter_readings(db, lease_id, agreement["room"], day)


@app.get("/api/tasks")
def staff_tasks(user=Depends(property_user)):
    is_owner = user["role"] == "owner"
    with database() as db:
        return {"tasks": tasks.list_tasks(db, is_owner), "telegram_ready": is_owner and bool(tasks.telegram_target())}


@app.post("/api/tasks")
def new_staff_task(body: dict, user=Depends(owner)):
    with database(write=True) as db:
        return {"id": tasks.create_task(db, body)}


def meter_request(db, task_id, *, open_only=True):
    task = require(one(db, """
        SELECT s.room,s.due_on,s.state,t.name AS tenant,l.start_on FROM staff_tasks s
        LEFT JOIN meter_requests r ON r.task=s.id
        LEFT JOIN leases l ON l.id=r.lease LEFT JOIN tenants t ON t.id=l.tenant
        WHERE s.id=? AND s.kind='meter' AND s.room IS NOT NULL AND (?=0 OR s.state='open')
    """, (task_id, open_only)), "Meter task is closed or missing.")
    day = calendar_date(task["due_on"], future=True)
    task["meters"] = []
    for kind in UTILITIES:
        meter = ledger.lease_meter(db, task["room"], kind, day, required=False)
        reading = ledger.daily_boundary(db, task["room"], kind, task["due_on"])
        task["meters"].append({"id": meter["id"] if meter else None, "kind": kind, "room": task["room"],
                               "value": reading["value"] if reading else None})
    return task


@app.get("/api/tasks/{task_id}/readings")
def task_readings(task_id: int, user=Depends(property_user)):
    with database() as db:
        return meter_request(db, task_id)


@app.post("/api/tasks/{task_id}/readings")
def save_task_reading(task_id: int, body: dict, user=Depends(property_user)):
    with database(write=True) as db:
        request = meter_request(db, task_id)
        if not any(meter["id"] is not None and meter["id"] == body.get("meter") for meter in request["meters"]):
            raise FormError("This meter does not belong to the task room and date.")
        ledger.save_daily(db, {**body, "on_date": request["due_on"]}, user["username"])
        return {"complete": bool(one(db, "SELECT 1 FROM staff_tasks WHERE id=? AND state='done'", (task_id,)))}


@app.post("/api/tasks/{task_id}/{action}")
def update_staff_task(task_id: int, action: str, body: dict, user=Depends(property_user)):
    choice(action, ("complete", "cancel"), "Task action")
    if action == "cancel" and user["role"] != "owner":
        raise AccessError("Owner access is required.", 403)
    with database(write=True) as db:
        if action == "complete" and one(db, """
            SELECT id FROM staff_tasks WHERE id=? AND kind='meter' AND room IS NOT NULL
        """, (task_id,)):
            request = meter_request(db, task_id, open_only=False)
            if request["state"] == "open" and any(meter["value"] is None for meter in request["meters"]):
                raise FormError("Save both water and electricity readings for the task date first.")
        tasks.change_task(db, task_id, action, user["username"])
    return {"ok": True}


@app.get("/api/meters/{meter_id}/history")
def meter_history(meter_id: int, user=Depends(property_user)):
    with database() as db:
        meter = require(one(db, "SELECT * FROM meters WHERE id=?", (meter_id,)), "Meter not found.")
        readings = many(db, "SELECT * FROM readings WHERE meter=? ORDER BY on_date DESC,id DESC LIMIT 90", (meter_id,))
        return {"meter": meter, "readings": readings}


@app.get("/api/monthly-readings")
def monthly_meter_readings(month: str | None = None, user=Depends(property_user)):
    with database() as db:
        db.execute("BEGIN")
        return ledger.monthly_readings(db, month if month is not None else today().isoformat()[:7])


@app.put("/api/meters/{meter_id}")
def edit_meter(meter_id: int, body: dict, user=Depends(owner)):
    with database(write=True) as db:
        field = clean(body.get("location"), "Meter location", 100, True)
        row = db.execute("UPDATE meters SET location=? WHERE id=? AND retired_on IS NULL", (field, meter_id))
        if not row.rowcount:
            raise FormError("Active meter not found.")
    return {"ok": True}


@app.post("/api/meters/{meter_id}/replace")
def replace_meter(meter_id: int, body: dict, user=Depends(owner)):
    with database(write=True) as db:
        return {"id": ledger.change_meter(db, meter_id, body, user["username"])}


@app.get("/api/meters/{meter_id}/sticker")
def meter_sticker(meter_id: int, user=Depends(property_user)):
    with database() as db:
        require(one(db, "SELECT id FROM meters WHERE id=?", (meter_id,)), "Meter not found.")
    return Response(media.sticker(meter_id), media_type="image/png")


@app.post("/api/readings")
def save_reading(body: dict, user=Depends(property_user)):
    with database(write=True) as db:
        return {"id": ledger.save_daily(db, body, user["username"])}


@app.put("/api/readings/{reading_id}")
def correct_reading(reading_id: int, body: dict, user=Depends(owner)):
    with database(write=True) as db:
        ledger.update_reading(db, reading_id, body, user["username"])
    return {"ok": True}


@app.post("/api/scan/{kind}")
def scan(kind: str, body: dict, user=Depends(property_user)):
    choice(kind, ("identity", "meter", "qr"), "Scan type")
    if kind == "identity" and user["role"] != "owner":
        raise AccessError("Owner access is required.", 403)
    if kind == "qr":
        meter_id = media.read_meter_qr(body.get("photo"))
        with database() as db:
            return require(one(db, "SELECT id,room,kind,location FROM meters WHERE id=? AND retired_on IS NULL",
                               (meter_id,)), "This meter sticker is no longer active.")
    return media.ocr(body.get("photo"), kind, corners=body.get("corners"),
                     find_window=body.get("find_window"), black_digits=body.get("black_digits"),
                     meter_kind=body.get("meter_kind") if kind == "meter" else None)


@app.get("/api/photos/{photo_id}")
def photo(photo_id: int, user=Depends(property_user)):
    with database() as db:
        picture = require(one(db, "SELECT kind,jpg FROM photos WHERE id=?", (photo_id,)), "Photo not found.")
    if picture["kind"] != "meter" and user["role"] != "owner":
        raise AccessError("Owner access is required.", 403)
    return Response(picture["jpg"], media_type=photo_mime_type(picture["jpg"]))


@app.get("/api/invoices")
def invoices(room: str | None = None, include_move_in: bool = False, user=Depends(owner)):
    with database() as db:
        result = []
        rows = many(db, """
            SELECT i.*,l.room,t.name AS tenant_name FROM invoices i JOIN leases l ON i.lease=l.id
            JOIN tenants t ON t.id=l.tenant WHERE (? IS NULL OR l.room=?) ORDER BY i.period_end DESC,i.id DESC
        """, (room, room))
        for row in rows:
            snapshot = row.pop("snapshot")
            if snapshot:
                row["totals"] = json.loads(snapshot)["totals"]
                _, row["balance"] = ledger.payment_summary(db, row["id"], row["totals"])
            result.append(row)
        if include_move_in:
            for row in many(db, """
                SELECT l.*,t.name AS tenant_name FROM leases l JOIN tenants t ON t.id=l.tenant
                WHERE l.start_on IS NOT NULL AND (? IS NULL OR l.room=?)
            """, (room, room)):
                bill = ledger.move_in_bill(db, row)
                result.append({"id": row["id"], "type": "move_in", "room": row["room"],
                               "tenant_name": bill["tenant_name"], "start_on": bill["start_on"],
                               "period_start": bill["billing_start_on"], "period_end": bill["period_end"],
                               "issued_on": bill["issued_on"], "status": "issued"})
            result.sort(key=lambda row: (row.get("issued_on") or row.get("start_on") or row["period_end"], row["id"]), reverse=True)
        return result


@app.post("/api/invoices/generate")
def generate(body: dict, user=Depends(owner)):
    with database(write=True) as db:
        return {"created": ledger.create_drafts(db, today())}


@app.get("/api/invoices/{invoice_id}")
def get_invoice(invoice_id: int, user=Depends(owner)):
    with database() as db:
        return ledger.invoice_detail(db, ledger.invoice_by_id(db, invoice_id))


@app.post("/api/invoices/{invoice_id}/{action}")
def invoice_action(invoice_id: int, action: str, body: dict, user=Depends(owner)):
    with database(write=True) as db:
        if action == "issue":
            ledger.issue_invoice(db, invoice_id)
        elif action == "pay":
            return {"id": ledger.post_payment(db, invoice_id, body)}
        elif action == "void":
            return {"id": ledger.void_invoice(db, invoice_id, body)}
        elif action == "request-readings":
            identifier = ledger.request_invoice_readings(db, ledger.invoice_by_id(db, invoice_id))
            if identifier is None:
                raise FormError("This bill has no missing cutoff readings to request.")
            return {"id": identifier}
        else:
            raise FormError("Select an invoice action.")
    return {"ok": True}


@app.post("/api/payments/{payment_id}/reverse")
def payment_reverse(payment_id: int, body: dict, user=Depends(owner)):
    with database(write=True) as db:
        ledger.reverse_payment(db, payment_id, body)
    return {"ok": True}


def printed(html, filename, download):
    if download:
        return Response(media.pdf_bytes(html), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{filename}.pdf"'})
    return HTMLResponse(html)


@app.get("/print/test-invoice")
def print_test_invoice(pdf: bool = False, user=Depends(owner)):
    with database() as db:
        html = media.test_invoice_document(db, today(), ledger.invoice_template(db))
    return printed(html, "roomrent-test-invoice", pdf)


@app.get("/print/meter-report/{month}")
def print_meter_report(month: str, pdf: bool = False, user=Depends(property_user)):
    with database() as db:
        db.execute("BEGIN")
        report = ledger.monthly_meter_report(db, month)
        html = media.meter_report_document(db, report)
    return printed(html, f"roomrent-meter-report-{month}", pdf)


@app.get("/print/profit-loss/{month}")
def print_profit_loss(month: str, pdf: bool = False, khr_per_usd: str | None = None, user=Depends(owner)):
    with database() as db:
        db.execute("BEGIN")
        report = accounting.expenses_for_month(db, month, khr_per_usd)
        html = media.profit_loss_document(db, report)
    return printed(html, f"roomrent-profit-loss-{month}", pdf)


@app.get("/print/invoice/{invoice_id}")
def print_invoice(invoice_id: int, pdf: bool = False, user=Depends(owner)):
    with database() as db:
        record = ledger.invoice_by_id(db, invoice_id)
        if record["status"] != "issued":
            raise FormError("Issue the invoice before printing.")
        html = media.invoice_document(db, ledger.invoice_detail(db, record))
    return printed(html, f"invoice-{record['number']:03}", pdf)


@app.get("/print/refund/{refund_id}")
def print_refund(refund_id: int, pdf: bool = False, user=Depends(owner)):
    with database() as db:
        html = media.refund_document(db, refund_id)
    return printed(html, f"refund-RF-{refund_id:05}", pdf)


@app.get("/print/payment/{payment_id}")
def print_payment(payment_id: int, pdf: bool = False, user=Depends(owner)):
    with database() as db:
        html = media.payment_document(db, payment_id)
    return printed(html, f"payment-PR-{payment_id:05}", pdf)


@app.get("/print/move-in/{lease_id}")
def print_move_in(lease_id: int, pdf: bool = False, user=Depends(owner)):
    with database() as db:
        bill = ledger.move_in_bill(db, ledger.lease_by_id(db, lease_id))
        html = media.move_in_document(db, bill)
    return printed(html, f"move-in-MI-{lease_id:05}", pdf)


@app.get("/api/settings")
def get_settings(user=Depends(owner)):
    with database() as db:
        settings = one(db, "SELECT * FROM configuration WHERE id=1")
        settings["rates"] = [dict(sheet, rates=json.loads(sheet["rates"]))
                             for sheet in many(db, "SELECT * FROM rate_sheets ORDER BY effective_on DESC")]
        settings["floor_rent_sheets"] = [dict(sheet, rents=json.loads(sheet["rents"]))
                                         for sheet in many(db, "SELECT * FROM floor_rent_sheets ORDER BY effective_on DESC")]
        settings["default_floor_rents"] = ledger.DEFAULT_FLOOR_RENTS
        return settings


@app.get("/api/invoice-template")
def get_invoice_template(user=Depends(owner)):
    with database() as db:
        return ledger.invoice_template(db)


@app.put("/api/invoice-template")
def edit_invoice_template(body: dict, user=Depends(owner)):
    with database(write=True) as db:
        ledger.save_invoice_template(db, body)
    return {"ok": True}


@app.put("/api/settings")
def settings(body: dict, user=Depends(owner)):
    with database(write=True) as db:
        ledger.save_configuration(db, body)
    return {"ok": True}


@app.put("/api/rates")
def rates(body: dict, user=Depends(owner)):
    with database(write=True) as db:
        ledger.save_rates(db, body)
    return {"ok": True}


@app.put("/api/floor-rents")
def floor_rents(body: dict, user=Depends(owner)):
    with database(write=True) as db:
        ledger.save_floor_rents(db, body)
    return {"ok": True}


@app.get("/api/excel")
def excel(floor: str = "", status: str = "", moved_after: str = "", full: bool = False,
          template: bool = False, user=Depends(owner)):
    with database() as db:
        result = workbook.export_register(db, {"floor": floor, "status": status, "moved_after": moved_after}, full, template)
    filename = "roomrent-import-template.xlsx" if template else "roomrent-tenant-register.xlsx"
    return Response(result, media_type=EXCEL_TYPE, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.post("/api/excel")
def import_excel(body: dict, user=Depends(owner)):
    with database(write=True) as db:
        return workbook.import_register(db, body.get("file"), user["username"], body.get("apply") is True,
                                        contacts_only=body.get("contacts_only") is True)


@app.get("/api/excel/tenant-contacts")
def download_tenant_contacts(user=Depends(owner)):
    with database() as db:
        data = workbook.export_tenant_contacts(db)
    return Response(data, media_type=EXCEL_TYPE,
                    headers={"Content-Disposition": 'attachment; filename="roomrent-editable-tenants.xlsx"'})


@app.post("/api/excel/tenant-contacts")
def import_tenant_contacts(body: dict, user=Depends(owner)):
    with database(write=True) as db:
        return workbook.import_tenant_contacts(db, body.get("file"), apply=body.get("apply") is True,
                                               token=body.get("preview_token"))


@app.get("/api/excel/meter-history")
def meter_history_template(user=Depends(owner)):
    return Response(workbook.meter_history_template(), media_type=EXCEL_TYPE,
                    headers={"Content-Disposition": 'attachment; filename="Meter-History-Template.xlsx"'})


@app.post("/api/excel/meter-history")
def import_meter_history(body: dict, user=Depends(owner)):
    with database(write=True) as db:
        return workbook.import_meter_history(db, body.get("file"), user["username"], body.get("apply") is True)


@app.post("/api/telegram/webhook")
def telegram_webhook(request: Request, body: dict):
    if not serverless.enabled() or not serverless.authorized(
        "ROOMRENT_WEBHOOK_SECRET", request.headers.get("x-telegram-bot-api-secret-token", "")
    ):
        raise AccessError("Webhook access denied.", 403)
    bot_key = tasks.telegram_bot_key()
    if not bot_key or not serverless.enqueue(bot_key, body):
        raise FormError("Invalid Telegram update.")
    # Run one update inside the request; the scheduled drain recovers pending work.
    serverless.drain(bot_key)
    return {"ok": True}


@app.post("/api/internal/tick")
def scheduled_tick(request: Request, body: dict):
    if not serverless.enabled() or not serverless.authorized(
        "ROOMRENT_JOB_SECRET", request.headers.get("x-roomrent-job-secret", "")
    ):
        raise AccessError("Job access denied.", 403)
    automatic_billing()
    tasks.deliver_notifications()
    serverless.drain(tasks.telegram_bot_key(), limit=5)
    return {"ok": True}


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/api/accounting")
def monthly_expenses(month: str | None = None, khr_per_usd: str | None = None, user=Depends(owner)):
    with database() as db:
        db.execute("BEGIN")
        return accounting.expenses_for_month(db, month if month is not None else today().isoformat()[:7], khr_per_usd)


@app.get("/api/backup")
def download_backup(user=Depends(owner)):
    file = backup.create_backup(include_accounts=False)
    return FileResponse(file, media_type="application/vnd.sqlite3", filename=f"roomrent-{today()}.sqlite3",
                        background=BackgroundTask(file.unlink, missing_ok=True))


@app.post("/api/accounting/expenses")
def record_expense(body: dict, user=Depends(owner)):
    with database(write=True) as db:
        return {"id": accounting.save_expense(db, body)}


@app.put("/api/accounting/expenses/{expense_id}")
def edit_expense(expense_id: int, body: dict, user=Depends(owner)):
    with database(write=True) as db:
        return {"id": accounting.save_expense(db, body, expense_id)}


app.mount("/", StaticFiles(directory=STATIC, html=True), name="app")
