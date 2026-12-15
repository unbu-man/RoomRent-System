import argparse
import getpass
import hashlib
import hmac
import os
import re
import secrets
import time

from .store import FormError, add, choice, clean, database, many, one, require

ROLES = ("owner", "staff")
DEVELOPER = "developer"
RESET_SECONDS = 30 * 60
SETUP_SECONDS = 24 * 60 * 60
PERSONAL_RECOVERY_SECONDS = 365 * SETUP_SECONDS
CODE_PATTERN = r"[A-Za-z0-9_-]{32}"


def username(value):
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{3,40}", value.strip()):
        return value.strip().lower()
    return ""


def valid_password(value, minimum=1):
    return (isinstance(value, str) and minimum <= len(value) <= 512
            and not any(0xD800 <= ord(char) <= 0xDFFF for char in value))


def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024**2)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def credentials(password):
    salt = secrets.token_bytes(16)
    return salt, password_hash(password, salt)


def matches_password(account, password):
    if not valid_password(password):
        return False
    salt = (account and account["password_salt"]) or bytes(16)
    expected = (account and account["password_hash"]) or bytes(64)
    matches = hmac.compare_digest(password_hash(password, salt), expected)
    return bool(matches and account and account["active"] and account["password_hash"])


def confirmed_password(data):
    password = data.get("new_password")
    if not valid_password(password, 12):
        raise FormError("Enter a password of 12 to 512 characters.")
    if password != data.get("confirm_password"):
        raise FormError("The new passwords do not match.")
    return password


def bootstrap():
    with database(write=True) as db:
        if one(db, "SELECT id FROM accounts LIMIT 1"):
            return
        for role in ROLES:
            variable = f"ROOMRENT_{role.upper()}_PASSWORD"
            password = os.getenv(variable, "")
            if role == "staff" and not password:
                continue
            if not valid_password(password, 12):
                raise RuntimeError(f"Set {variable} to a password of 12 to 512 characters.")
            db.execute(
                "INSERT INTO accounts(username,name,role,password_salt,password_hash) VALUES (?,?,?,?,?)",
                (role, role.title(), role, *credentials(password)),
            )


def list_accounts(db, limit=-1, offset=0):
    return many(db, """
        SELECT id,username,name,role,active,password_hash IS NOT NULL AS password_set
        FROM accounts ORDER BY role,name COLLATE NOCASE,username
        LIMIT ? OFFSET ?
    """, (limit, offset))


def create_account(db, data):
    handle = username(data.get("username"))
    if not handle:
        raise FormError("Use 3 to 40 letters, numbers, periods, hyphens or underscores for the username.")
    if handle == DEVELOPER:
        raise FormError("Choose a different username. Developer is reserved for server setup.")
    name = clean(data.get("name"), "Name", 80, required=True)
    role = choice(data.get("role"), ROLES, "Role")
    if one(db, "SELECT id FROM accounts WHERE username=?", (handle,)):
        raise FormError("This username is already in use.")
    account_id = add(db, "INSERT INTO accounts(username,name,role) VALUES (?,?,?)", (handle, name, role))
    return issue_code(db, account_id, SETUP_SECONDS)


def issue_code(db, account_id, duration):
    account = require(one(db, "SELECT username,active,password_hash IS NOT NULL AS password_set FROM accounts WHERE id=?", (account_id,)), "Account not found.")
    if not account["active"]:
        raise FormError("Enable this account before issuing a code.")
    if not account["password_set"]:
        db.execute("DELETE FROM telegram_account_links WHERE account_id=?", (account_id,))
    code = secrets.token_urlsafe(24)
    db.execute("UPDATE accounts SET recovery_hash=?,recovery_expires=? WHERE id=?",
               (digest(code), int(time.time()) + duration, account_id))
    return {"username": account["username"], "code": code}


def replace_password(db, account_id, password):
    db.execute("""
        UPDATE accounts SET password_salt=?,password_hash=?,recovery_hash=NULL,recovery_expires=NULL WHERE id=?
    """, (*credentials(password), account_id))
    db.execute("DELETE FROM sessions WHERE account_id=?", (account_id,))
    db.execute("DELETE FROM telegram_account_pairings WHERE account_id=?", (account_id,))
    db.execute("UPDATE telegram_account_links SET code_hash=NULL,expires_at=NULL,last_requested=0 WHERE account_id=?", (account_id,))
    db.execute("DELETE FROM telegram_account_creation WHERE account_id=?", (account_id,))
    db.execute("DELETE FROM telegram_account_deletion WHERE account_id=?", (account_id,))


def recover(db, data, bot_key=None):
    handle = username(data.get("username"))
    value = data.get("code")
    code = value.strip() if isinstance(value, str) else ""
    if not re.fullmatch(CODE_PATTERN, code):
        raise FormError("Check the username and use a valid, unused recovery code.")
    now = int(time.time())
    account = one(db, """
        SELECT a.id,CASE WHEN a.recovery_expires>? THEN a.recovery_hash END AS manual_hash,
            l.code_hash AS telegram_hash
        FROM accounts a LEFT JOIN telegram_account_links l
            ON l.account_id=a.id AND l.bot_key=? AND l.expires_at>? AND a.role<>'developer'
        WHERE a.username=? AND a.active=1
    """, (now, bot_key, now, handle))
    code_hash = digest(code)
    if not account or not any(hmac.compare_digest(code_hash, account[key]) for key in
                              ("manual_hash", "telegram_hash") if account[key]):
        raise FormError("Check the username and use a valid, unused recovery code.")
    replace_password(db, account["id"], confirmed_password(data))


def set_active(db, account_id, active):
    require(one(db, "SELECT id FROM accounts WHERE id=?", (account_id,)), "Account not found.")
    if type(active) is not bool:
        raise FormError("Select a valid account status.")
    db.execute("UPDATE accounts SET active=? WHERE id=?", (active, account_id))
    if not active:
        db.execute("UPDATE accounts SET recovery_hash=NULL,recovery_expires=NULL WHERE id=?", (account_id,))
        revoke_account_access(db, account_id)


def revoke_account_access(db, account_id):
    db.execute("DELETE FROM sessions WHERE account_id=?", (account_id,))
    db.execute("DELETE FROM telegram_account_pairings WHERE account_id=?", (account_id,))
    db.execute("DELETE FROM telegram_account_links WHERE account_id=?", (account_id,))


def delete_account(db, account_id, confirmation):
    target = require(one(db, "SELECT username,role FROM accounts WHERE id=?", (account_id,)), "Account not found.")
    if target["role"] not in ROLES:
        raise FormError("Only Owner and Staff accounts can be deleted.")
    if username(confirmation) != target["username"]:
        raise FormError("Type the username of the account you want to delete.")
    revoke_account_access(db, account_id)
    db.execute("DELETE FROM accounts WHERE id=?", (account_id,))


def setup_developer(db, handle, password):
    handle = username(handle)
    if not handle:
        raise FormError("Use 3 to 40 letters, numbers, periods, hyphens or underscores for the username.")
    if not valid_password(password, 12):
        raise FormError("Enter a password of 12 to 512 characters.")
    if one(db, "SELECT id FROM accounts WHERE role=?", (DEVELOPER,)):
        raise FormError("A Developer account already exists. Use recovery-code if you forgot its password.")
    if one(db, "SELECT id FROM accounts WHERE username=?", (handle,)):
        raise FormError("This username is already in use. Choose a different Developer username.")
    db.execute("INSERT INTO accounts(username,name,role,password_salt,password_hash) VALUES (?,?,?,?,?)",
               (handle, "Developer", DEVELOPER, *credentials(password)))
    return handle


def main():
    parser = argparse.ArgumentParser(description="Manage RoomRent sign-in recovery and Developer setup from the server.")
    operations = parser.add_subparsers(dest="operation", required=True)
    setup = operations.add_parser("setup-developer", help="Create the Developer account")
    setup.add_argument("username", nargs="?", default=DEVELOPER, help="Username for the Developer account")
    recovery = operations.add_parser("recovery-code", help="Issue a password recovery code")
    recovery.add_argument("username", help="The RoomRent username")
    args = parser.parse_args()
    if args.operation == "setup-developer":
        try:
            if not os.isatty(0):
                raise FormError("Run Developer setup from an interactive terminal.")
            password = getpass.getpass("New Developer password: ")
            password = confirmed_password({"new_password": password,
                                           "confirm_password": getpass.getpass("Confirm Developer password: ")})
            with database(write=True) as db:
                handle = setup_developer(db, args.username, password)
        except (FormError, EOFError, KeyboardInterrupt) as error:
            parser.exit(1, f"{error or 'Developer setup cancelled.'}\n")
        print(f"Developer account ready. Sign in as {handle}.")
        return
    try:
        with database(write=True) as db:
            account = require(one(db, "SELECT id FROM accounts WHERE username=?", (username(args.username),)),
                              "Account not found.")
            result = issue_code(db, account["id"], RESET_SECONDS)
    except FormError as error:
        parser.exit(1, f"{error}\n")
    print(f"Recovery code for {result['username']} (valid for 30 minutes): {result['code']}")


if __name__ == "__main__":
    main()
