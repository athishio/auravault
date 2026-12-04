import os
import sqlite3
import ssl
from urllib.parse import urlparse, parse_qs, unquote
import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError


class DuplicateUserError(Exception):
    pass


def get_storage_mode():
    if os.getenv("DATABASE_URL"):
        return "postgres"
    if os.getenv("USE_SQLITE", "").strip().lower() in ("1", "true", "yes"):
        return "sqlite"
    if not os.getenv("AWS_ACCESS_KEY_ID") or not os.getenv("AWS_SECRET_ACCESS_KEY"):
        return "sqlite"
    return "dynamodb"


STORAGE_MODE = get_storage_mode()
SQLITE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auravault.db")


def _get_pg_conn():
    import pg8000.dbapi

    raw_url = os.getenv("DATABASE_URL", "").strip().strip('"').strip("'")
    if not raw_url.startswith(("postgres://", "postgresql://")):
        raise ValueError(
            "DATABASE_URL must be a full PostgreSQL connection URL starting with 'postgresql://' or 'postgres://'"
        )
    parsed = urlparse(raw_url)
    qs = parse_qs(parsed.query)
    sslmode = (qs.get("sslmode", [""])[0] or "").lower()
    host = parsed.hostname
    if not host:
        raise ValueError("DATABASE_URL is missing a valid hostname")

    ssl_context = None
    if sslmode in ("require", "verify-ca", "verify-full") or (
        sslmode != "disable"
        and any(host.endswith(suffix) for suffix in (".render.com", ".neon.tech", ".supabase.co", ".amazonaws.com"))
    ):
        ssl_context = ssl.create_default_context()

    return pg8000.dbapi.connect(
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        host=host,
        port=parsed.port or 5432,
        database=(parsed.path or "/").lstrip("/") or "postgres",
        ssl_context=ssl_context,
    )


def _get_sqlite_conn():
    conn = sqlite3.connect(SQLITE_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    if STORAGE_MODE == "postgres":
        conn = _get_pg_conn()
        try:
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    email TEXT PRIMARY KEY,
                    account_id TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS user_settings (
                    user_id TEXT PRIMARY KEY,
                    currency TEXT DEFAULT 'INR',
                    monthly_budget TEXT DEFAULT '0',
                    theme TEXT DEFAULT 'dark',
                    language TEXT DEFAULT 'English',
                    notifications TEXT DEFAULT 'email'
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS transactions (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    category TEXT NOT NULL,
                    date TEXT NOT NULL
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_transactions_user_id ON transactions (user_id)")
            conn.commit()
        finally:
            conn.close()
    elif STORAGE_MODE == "sqlite":
        conn = _get_sqlite_conn()
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    email TEXT PRIMARY KEY,
                    account_id TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_settings (
                    user_id TEXT PRIMARY KEY,
                    currency TEXT DEFAULT 'INR',
                    monthly_budget TEXT DEFAULT '0',
                    theme TEXT DEFAULT 'dark',
                    language TEXT DEFAULT 'English',
                    notifications TEXT DEFAULT 'email'
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS transactions (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    category TEXT NOT NULL,
                    date TEXT NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_transactions_user_id ON transactions (user_id)")
            conn.commit()
        finally:
            conn.close()


if STORAGE_MODE == "dynamodb":
    _dynamodb = boto3.resource(
        "dynamodb",
        region_name=os.getenv("AWS_DEFAULT_REGION", "ap-south-1"),
        aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
        aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
    )
    _transactions_table = _dynamodb.Table("Transactions")
    _users_table = _dynamodb.Table("Users")
else:
    init_db()


def get_user_by_email(email: str):
    if STORAGE_MODE == "postgres":
        conn = _get_pg_conn()
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT email, account_id, name, password_hash, created_at FROM users WHERE email = %s",
                (email,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return {
                "email": row[0],
                "accountId": row[1],
                "name": row[2],
                "passwordHash": row[3],
                "createdAt": row[4],
            }
        finally:
            conn.close()

    if STORAGE_MODE == "sqlite":
        conn = _get_sqlite_conn()
        try:
            row = conn.execute(
                "SELECT email, account_id, name, password_hash, created_at FROM users WHERE email = ?",
                (email,),
            ).fetchone()
            if not row:
                return None
            return {
                "email": row["email"],
                "accountId": row["account_id"],
                "name": row["name"],
                "passwordHash": row["password_hash"],
                "createdAt": row["created_at"],
            }
        finally:
            conn.close()

    res = _users_table.get_item(Key={"userId": f"AUTH#{email}"})
    return res.get("Item")


def create_user(account_id: str, email: str, name: str, password_hash: str, created_at: str):
    if STORAGE_MODE == "postgres":
        conn = _get_pg_conn()
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM users WHERE email = %s", (email,))
            if cur.fetchone():
                raise DuplicateUserError("Account already exists")
            cur.execute(
                "INSERT INTO users (email, account_id, name, password_hash, created_at) VALUES (%s, %s, %s, %s, %s)",
                (email, account_id, name, password_hash, created_at),
            )
            conn.commit()
            return
        finally:
            conn.close()

    if STORAGE_MODE == "sqlite":
        conn = _get_sqlite_conn()
        try:
            try:
                conn.execute(
                    "INSERT INTO users (email, account_id, name, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                    (email, account_id, name, password_hash, created_at),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                raise DuplicateUserError("Account already exists")
            return
        finally:
            conn.close()

    try:
        _users_table.put_item(
            Item={
                "userId": f"AUTH#{email}",
                "accountId": account_id,
                "email": email,
                "name": name,
                "passwordHash": password_hash,
                "createdAt": created_at,
            },
            ConditionExpression=Attr("userId").not_exists(),
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise DuplicateUserError("Account already exists")
        raise


def update_user_name(email: str, new_name: str):
    if STORAGE_MODE == "postgres":
        conn = _get_pg_conn()
        try:
            cur = conn.cursor()
            cur.execute("UPDATE users SET name = %s WHERE email = %s", (new_name, email))
            conn.commit()
            return
        finally:
            conn.close()

    if STORAGE_MODE == "sqlite":
        conn = _get_sqlite_conn()
        try:
            conn.execute("UPDATE users SET name = ? WHERE email = ?", (new_name, email))
            conn.commit()
            return
        finally:
            conn.close()

    _users_table.update_item(
        Key={"userId": f"AUTH#{email}"},
        UpdateExpression="SET #n = :name",
        ExpressionAttributeNames={"#n": "name"},
        ExpressionAttributeValues={":name": new_name},
    )


def get_user_settings(user_id: str):
    if STORAGE_MODE == "postgres":
        conn = _get_pg_conn()
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT user_id, currency, monthly_budget, theme, language, notifications FROM user_settings WHERE user_id = %s",
                (user_id,),
            )
            row = cur.fetchone()
            if not row:
                return {}
            return {
                "userId": row[0],
                "currency": row[1],
                "monthlyBudget": row[2],
                "theme": row[3],
                "language": row[4],
                "notifications": row[5],
            }
        finally:
            conn.close()

    if STORAGE_MODE == "sqlite":
        conn = _get_sqlite_conn()
        try:
            row = conn.execute(
                "SELECT user_id, currency, monthly_budget, theme, language, notifications FROM user_settings WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if not row:
                return {}
            return {
                "userId": row["user_id"],
                "currency": row["currency"],
                "monthlyBudget": row["monthly_budget"],
                "theme": row["theme"],
                "language": row["language"],
                "notifications": row["notifications"],
            }
        finally:
            conn.close()

    res = _users_table.get_item(Key={"userId": user_id})
    return res.get("Item", {})


def save_user_settings(user_id: str, item: dict):
    if STORAGE_MODE == "postgres":
        conn = _get_pg_conn()
        try:
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO user_settings (user_id, currency, monthly_budget, theme, language, notifications)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (user_id) DO UPDATE SET
                    currency = EXCLUDED.currency,
                    monthly_budget = EXCLUDED.monthly_budget,
                    theme = EXCLUDED.theme,
                    language = EXCLUDED.language,
                    notifications = EXCLUDED.notifications
                """,
                (
                    user_id,
                    item.get("currency", "INR"),
                    str(item.get("monthlyBudget", "0")),
                    item.get("theme", "dark"),
                    item.get("language", "English"),
                    str(item.get("notifications", "email")),
                ),
            )
            conn.commit()
            return
        finally:
            conn.close()

    if STORAGE_MODE == "sqlite":
        conn = _get_sqlite_conn()
        try:
            conn.execute(
                """
                INSERT INTO user_settings (user_id, currency, monthly_budget, theme, language, notifications)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    currency = excluded.currency,
                    monthly_budget = excluded.monthly_budget,
                    theme = excluded.theme,
                    language = excluded.language,
                    notifications = excluded.notifications
                """,
                (
                    user_id,
                    item.get("currency", "INR"),
                    str(item.get("monthlyBudget", "0")),
                    item.get("theme", "dark"),
                    item.get("language", "English"),
                    str(item.get("notifications", "email")),
                ),
            )
            conn.commit()
            return
        finally:
            conn.close()

    _users_table.put_item(Item=item)


def get_transactions(user_id: str):
    if STORAGE_MODE == "postgres":
        conn = _get_pg_conn()
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT id, user_id, name, amount, category, date FROM transactions WHERE user_id = %s",
                (user_id,),
            )
            return [
                {
                    "id": row[0],
                    "userId": row[1],
                    "name": row[2],
                    "amount": float(row[3]),
                    "category": row[4],
                    "date": row[5],
                }
                for row in cur.fetchall()
            ]
        finally:
            conn.close()

    if STORAGE_MODE == "sqlite":
        conn = _get_sqlite_conn()
        try:
            rows = conn.execute(
                "SELECT id, user_id, name, amount, category, date FROM transactions WHERE user_id = ?",
                (user_id,),
            ).fetchall()
            return [
                {
                    "id": row["id"],
                    "userId": row["user_id"],
                    "name": row["name"],
                    "amount": float(row["amount"]),
                    "category": row["category"],
                    "date": row["date"],
                }
                for row in rows
            ]
        finally:
            conn.close()

    response = _transactions_table.query(
        IndexName="UserIndex",
        KeyConditionExpression=Key("userId").eq(user_id),
    )
    items = response.get("Items", [])
    for item in items:
        item["amount"] = float(item.get("amount", 0))
    return items


def add_transaction(item: dict):
    add_transactions_bulk([item])


def add_transactions_bulk(items: list):
    if not items:
        return
    if STORAGE_MODE == "postgres":
        conn = _get_pg_conn()
        try:
            cur = conn.cursor()
            for item in items:
                cur.execute(
                    "INSERT INTO transactions (id, user_id, name, amount, category, date) VALUES (%s, %s, %s, %s, %s, %s)",
                    (item["id"], item["userId"], item["name"], str(item["amount"]), item["category"], item["date"]),
                )
            conn.commit()
            return
        finally:
            conn.close()

    if STORAGE_MODE == "sqlite":
        conn = _get_sqlite_conn()
        try:
            conn.executemany(
                "INSERT INTO transactions (id, user_id, name, amount, category, date) VALUES (?, ?, ?, ?, ?, ?)",
                [(i["id"], i["userId"], i["name"], str(i["amount"]), i["category"], i["date"]) for i in items],
            )
            conn.commit()
            return
        finally:
            conn.close()

    with _transactions_table.batch_writer() as batch:
        for item in items:
            batch.put_item(Item=item)


def delete_transaction(transaction_id: str, user_id: str) -> bool:
    if STORAGE_MODE == "postgres":
        conn = _get_pg_conn()
        try:
            cur = conn.cursor()
            cur.execute(
                "DELETE FROM transactions WHERE id = %s AND user_id = %s",
                (transaction_id, user_id),
            )
            deleted = cur.rowcount > 0
            conn.commit()
            return deleted
        finally:
            conn.close()

    if STORAGE_MODE == "sqlite":
        conn = _get_sqlite_conn()
        try:
            cur = conn.execute(
                "DELETE FROM transactions WHERE id = ? AND user_id = ?",
                (transaction_id, user_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    try:
        _transactions_table.delete_item(
            Key={"id": transaction_id},
            ConditionExpression=Attr("userId").eq(user_id),
        )
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def delete_all_transactions(user_id: str):
    if STORAGE_MODE == "postgres":
        conn = _get_pg_conn()
        try:
            cur = conn.cursor()
            cur.execute("DELETE FROM transactions WHERE user_id = %s", (user_id,))
            conn.commit()
            return
        finally:
            conn.close()

    if STORAGE_MODE == "sqlite":
        conn = _get_sqlite_conn()
        try:
            conn.execute("DELETE FROM transactions WHERE user_id = ?", (user_id,))
            conn.commit()
            return
        finally:
            conn.close()

    response = _transactions_table.query(
        IndexName="UserIndex",
        KeyConditionExpression=Key("userId").eq(user_id),
    )
    items = response.get("Items", [])
    with _transactions_table.batch_writer() as batch:
        for item in items:
            batch.delete_item(Key={"id": item["id"]})
