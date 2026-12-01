from flask import Flask, request, jsonify
from flask_cors import CORS
import google.generativeai as genai
import boto3
import csv
import io
import math
import uuid
import tempfile
import os
from datetime import datetime, timedelta, timezone
from boto3.dynamodb.conditions import Attr, Key
import re
import pdfplumber
import jwt
from functools import wraps
from botocore.exceptions import ClientError
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

from dotenv import load_dotenv
load_dotenv()

allowed_origins_env = os.getenv("ALLOWED_ORIGIN")
if allowed_origins_env:
    allowed_origins = [orig.strip().rstrip("/") for orig in allowed_origins_env.split(",") if orig.strip()]
else:
    allowed_origins = ["https://auravault-ai.vercel.app", "https://auravault-two.vercel.app", "http://localhost:3000"]

app = Flask(__name__)
CORS(app, resources={r"/*": {"origins": allowed_origins}})

genai.configure(api_key=os.getenv("API_KEY"))

dynamodb = boto3.resource(
    'dynamodb',
    region_name='ap-south-1',
    aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
    aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY")
)

transactions_table = dynamodb.Table('Transactions')
users_table = dynamodb.Table('Users')


def log_debug(msg):
    try:
        with open("debug.log", "a") as f:
            f.write(f"{datetime.now().isoformat()} - {msg}\n")
            f.flush()
    except Exception:
        pass


jwt_secret_configured = "SET" if os.getenv("JWT_SECRET") else "NOT SET"
startup_msg = f"STARTUP CONFIG: ALLOWED_ORIGIN={allowed_origins} | JWT_SECRET={jwt_secret_configured}"
print(startup_msg, flush=True)
log_debug(startup_msg)


def get_jwt_secret():
    return os.getenv("JWT_SECRET")


def create_access_token(account_id, email, name):
    secret = get_jwt_secret()
    if not secret:
        raise RuntimeError("JWT_SECRET is not configured on the server")
    payload = {
        "sub": account_id,
        "email": email,
        "name": name,
        "iat": datetime.now(timezone.utc),
        "exp": datetime.now(timezone.utc) + timedelta(days=7),
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def requires_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        secret = get_jwt_secret()
        if not secret:
            log_debug("JWT_SECRET is not configured on the server")
            return jsonify({"error": "Server authentication is not configured"}), 500

        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            log_debug("Unauthorized request: missing Bearer token")
            return jsonify({"error": "Authentication required"}), 401

        token = auth_header[7:].strip()
        if not token:
            log_debug("Unauthorized request: empty Bearer token")
            return jsonify({"error": "Authentication required"}), 401

        try:
            payload = jwt.decode(token, secret, algorithms=["HS256"])
        except jwt.ExpiredSignatureError:
            log_debug("Unauthorized request: expired token")
            return jsonify({"error": "Session expired. Please sign in again."}), 401
        except jwt.InvalidTokenError:
            log_debug("Unauthorized request: invalid token")
            return jsonify({"error": "Invalid authentication token"}), 401

        user_id = payload.get("sub")
        if not user_id:
            return jsonify({"error": "Invalid token payload"}), 401

        request.user_id = user_id
        request.user_email = payload.get("email", "")
        request.user_name = payload.get("name", "User")
        return f(*args, **kwargs)
    return decorated


@app.route('/api/auth/register', methods=['POST'])
def register():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))

    if not name or len(name) < 2:
        return jsonify({"error": "Name must be at least 2 characters"}), 400
    if not email or "@" not in email or "." not in email.split("@")[-1]:
        return jsonify({"error": "Please provide a valid email address"}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters"}), 400

    auth_key = f"AUTH#{email}"
    account_id = str(uuid.uuid4())

    try:
        users_table.put_item(
            Item={
                "userId": auth_key,
                "accountId": account_id,
                "email": email,
                "name": name,
                "passwordHash": generate_password_hash(password),
                "createdAt": datetime.now(timezone.utc).isoformat(),
            },
            ConditionExpression=Attr("userId").not_exists(),
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return jsonify({"error": "An account with this email already exists"}), 409
        log_debug(f"Register DB error: {e.response['Error']['Code']}")
        return jsonify({"error": "Failed to create account"}), 500
    except Exception as e:
        log_debug(f"Register unexpected error: {str(e)}")
        return jsonify({"error": "Failed to create account"}), 500

    try:
        token = create_access_token(account_id, email, name)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 500

    return jsonify({
        "token": token,
        "user": {"userId": account_id, "email": email, "name": name}
    }), 201


@app.route('/api/auth/login', methods=['POST'])
def login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))

    if not email or not password:
        return jsonify({"error": "Email and password are required"}), 400

    auth_key = f"AUTH#{email}"
    try:
        response = users_table.get_item(Key={"userId": auth_key})
        user_item = response.get("Item")
    except Exception as e:
        log_debug(f"Login DB error: {str(e)}")
        return jsonify({"error": "Authentication service error"}), 500

    if not user_item or not check_password_hash(user_item.get("passwordHash", ""), password):
        return jsonify({"error": "Invalid email or password"}), 401

    account_id = user_item["accountId"]
    name = user_item.get("name", "User")
    try:
        token = create_access_token(account_id, email, name)
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 500

    return jsonify({
        "token": token,
        "user": {"userId": account_id, "email": email, "name": name}
    }), 200


@app.route('/api/auth/me', methods=['GET'])
@requires_auth
def get_me():
    email = request.user_email
    name = request.user_name
    if email:
        try:
            res = users_table.get_item(Key={"userId": f"AUTH#{email}"})
            item = res.get("Item")
            if item and item.get("name"):
                name = item["name"]
        except Exception:
            pass
    return jsonify({
        "user": {
            "userId": request.user_id,
            "email": email,
            "name": name,
        }
    }), 200


@app.route('/api/auth/profile', methods=['PUT'])
@requires_auth
def update_profile():
    data = request.get_json(silent=True) or {}
    new_name = str(data.get("name", "")).strip()
    if not new_name or len(new_name) < 2 or len(new_name) > 80:
        return jsonify({"error": "Display name must be between 2 and 80 characters"}), 400

    email = request.user_email
    if email:
        try:
            users_table.update_item(
                Key={"userId": f"AUTH#{email}"},
                UpdateExpression="SET #n = :name",
                ExpressionAttributeNames={"#n": "name"},
                ExpressionAttributeValues={":name": new_name},
            )
        except Exception as e:
            log_debug(f"Profile update error: {str(e)}")
            return jsonify({"error": "Failed to update profile"}), 500

    token = create_access_token(request.user_id, email, new_name)
    return jsonify({
        "token": token,
        "user": {
            "userId": request.user_id,
            "email": email,
            "name": new_name,
        }
    }), 200


@app.route('/api/transactions', methods=['GET', 'POST'])
@requires_auth
def handle_transactions():
    if request.method == 'GET':
        user_id = request.user_id
        try:
            response = transactions_table.query(
                IndexName='UserIndex',
                KeyConditionExpression=Key('userId').eq(user_id)
            )
            items = response.get('Items', [])
            for item in items:
                item['amount'] = float(item.get('amount', 0))
            return jsonify(items)
        except Exception as e:
            log_debug(f"GET TRANSACTIONS ERROR: {str(e)}")
            return jsonify({"error": "Failed to fetch transactions"}), 500

    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        name = str(data.get('name', '')).strip()
        category = str(data.get('category', 'Other')).strip() or 'Other'

        if not name:
            return jsonify({"error": "Transaction name is required"}), 400

        try:
            amount_val = float(data.get('amount', 0))
            if not math.isfinite(amount_val) or amount_val == 0:
                return jsonify({"error": "Amount must be a valid non-zero number"}), 400
        except (TypeError, ValueError):
            return jsonify({"error": "Amount must be a valid number"}), 400

        try:
            new_id = str(uuid.uuid4())
            transaction_item = {
                'id': new_id,
                'userId': request.user_id,
                'name': name[:120],
                'amount': str(round(amount_val, 2)),
                'category': category[:50],
                'date': datetime.now().strftime('%b %d, %Y')
            }
            transactions_table.put_item(Item=transaction_item)
            transaction_item['amount'] = float(transaction_item['amount'])
            return jsonify({"message": "Transaction added successfully!", "transaction": transaction_item}), 201
        except Exception:
            return jsonify({"error": "Failed to save transaction"}), 500


@app.route('/api/transactions/all', methods=['DELETE'])
@requires_auth
def delete_all_transactions():
    user_id = request.user_id
    try:
        response = transactions_table.query(IndexName='UserIndex', KeyConditionExpression=Key('userId').eq(user_id))
        items = response.get('Items', [])
        with transactions_table.batch_writer() as batch:
            for item in items:
                batch.delete_item(Key={'id': item['id']})
        return jsonify({"message": "Vault cleared successfully!"}), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/transactions/<transaction_id>', methods=['DELETE'])
@requires_auth
def delete_transaction(transaction_id):
    user_id = request.user_id
    try:
        transactions_table.delete_item(
            Key={'id': transaction_id},
            ConditionExpression=Attr('userId').eq(user_id)
        )
        return jsonify({"message": "Transaction deleted successfully!"}), 200
    except ClientError as e:
        if e.response['Error']['Code'] == 'ConditionalCheckFailedException':
            return jsonify({"error": "Transaction not found or unauthorized"}), 404
        return jsonify({"error": "Failed to delete from database"}), 500
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/settings', methods=['GET', 'POST'])
@requires_auth
def handle_settings():
    if request.method == 'GET':
        user_id = request.user_id
        try:
            response = users_table.get_item(Key={'userId': user_id})
            return jsonify(response.get('Item', {}))
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        try:
            item = {
                'userId': request.user_id,
                'currency': data.get('currency', 'INR'),
                'monthlyBudget': str(data.get('monthlyBudget', 0)),
                'theme': data.get('theme', 'dark'),
                'language': data.get('language', 'English'),
                'notifications': data.get('notifications', 'email')
            }
            users_table.put_item(Item=item)
            return jsonify({"message": "Settings locked in!"})
        except Exception as e:
            return jsonify({"error": str(e)}), 500


@app.route('/api/chat', methods=['POST'])
@requires_auth
def chat():
    data = request.get_json(silent=True) or {}
    try:
        user_message = str(data.get("message", "")).strip()
        if not user_message:
            return jsonify({"reply": "Please enter a message."}), 400

        user_id = request.user_id
        history = data.get("history", [])

        response = transactions_table.query(IndexName='UserIndex', KeyConditionExpression=Key('userId').eq(user_id))
        transactions = response.get('Items', [])

        raw_currency = str(data.get('currency_code', data.get('currency', 'inr'))).lower()
        symbol_map = {
            "usd": "$", "eur": "€", "inr": "₹", "gbp": "£",
            "$": "$", "€": "€", "₹": "₹", "£": "£"
        }
        currency_symbol = symbol_map.get(raw_currency, raw_currency)
        total_balance = 0.0
        total_expenses = 0.0
        recent_txs = []
        category_spending = {}

        for tx in transactions:
            amt = float(tx.get('amount', 0))
            cat = str(tx.get('category', '')).lower()

            if cat in ['salary', 'income']:
                total_balance += amt
            elif cat not in ['savings', 'investment', 'savings_external', 'savings_internal']:
                total_expenses += abs(amt)
                total_balance -= abs(amt)
                category_spending[cat] = category_spending.get(cat, 0.0) + abs(amt)
        category_str = ", ".join([f"{k.capitalize()}: {currency_symbol}{v:,.2f}" for k, v in category_spending.items()]) if category_spending else "No categorized expenses."

        sorted_txs = sorted(transactions, key=lambda x: str(x.get('date', '')), reverse=True)[:5]
        for tx in sorted_txs:
            recent_txs.append(f"{tx.get('name')} ({currency_symbol}{tx.get('amount')})")

        recent_tx_str = ", ".join(recent_txs) if recent_txs else "No recent transactions"
        current_datetime = datetime.now().strftime('%B %d, %Y at %I:%M %p')

        system_context = f"""
        You are AuraVault AI, a personal finance analytics assistant.
        Your tone is direct, clear, concise, and helpful.

        LIVE TELEMETRY DATA FOR THIS USER:
        - Current Date & Time: {current_datetime}
        - Net Balance: {currency_symbol}{total_balance:,.2f}
        - Total Expenses: {currency_symbol}{total_expenses:,.2f}
        - Categorized Spending: {category_str}
        - Recent Transactions: {recent_tx_str}

        OPERATING RULES & COMPLIANCE SAFEGUARDS:
        1. ICEBREAKER PROTOCOL: If the user simply greets you (e.g., "hi", "hello"), reply with ONE short sentence acknowledging their current Net Balance and asking what they want to review.
        2. GENERAL INQUIRY OVERRIDE: If the user asks a simple, factual, or non-financial question, answer it directly and concisely.
        3. AUDITOR PROTOCOL: Use only the exact numbers provided in the telemetry data. Never fabricate transactions, balances, or returns.
        4. CONCISE COMMUNICATION: Maximum 3 short paragraphs. No generic AI intros.
        5. BOLD FIGURES: Bold financial figures with the currency symbol (e.g., **{currency_symbol}27,770**).
        6. FINANCIAL DISCLAIMER GUARDRAIL: You are an informational assistant, NOT a licensed financial advisor, CPA, or fiduciary. Never present investment ideas or forecasts as guaranteed outcomes. When offering budgeting or investment suggestions, include a brief reminder that this is informational analysis, not certified financial advice.
        """

        model = genai.GenerativeModel('gemini-3.5-flash', system_instruction=system_context)

        formatted_history = []
        for msg in history:
            role = "model" if msg.get("role") == "ai" else "user"
            formatted_history.append({"role": role, "parts": [str(msg.get("content", ""))]})

        while len(formatted_history) > 0 and formatted_history[0]["role"] == "model":
            formatted_history.pop(0)

        chat_session = model.start_chat(history=formatted_history)
        ai_response = chat_session.send_message(user_message)

        return jsonify({"reply": ai_response.text}), 200

    except Exception as e:
        return jsonify({"reply": f"API Error: {str(e)}"}), 500


def categorize_description(description: str) -> str:
    desc_lower = description.lower()
    if any(k in desc_lower for k in ("salary", "payroll", "direct dep", "wages")):
        return "Salary"
    if any(k in desc_lower for k in ("rent", "housing", "mortgage", "lease")):
        return "Housing"
    if any(k in desc_lower for k in ("grocery", "coffee", "restaurant", "dining", "cafe", "food", "uber eats", "swiggy", "zomato")):
        return "Food"
    if any(k in desc_lower for k in ("uber", "lyft", "fuel", "petrol", "gas", "metro", "train", "flight")):
        return "Transport"
    if any(k in desc_lower for k in ("netflix", "spotify", "movie", "cinema", "gaming")):
        return "Entertainment"
    if "atm" in desc_lower:
        return "Cash"
    return "Other"


def parse_statement_lines(text: str):
    patterns = [
        # e.g. 05-May-2026   Rent Payment   10,000.00
        re.compile(r"(\d{1,2}-[a-zA-Z]{3}-\d{4})\s+(.+?)\s+([-+]?[$₹€£]?\s*[\d,]+\.\d{2})"),
        # e.g. 2026-05-05   Rent Payment   1000.00  or  05/05/2026  Coffee  $4.50
        re.compile(r"(\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\s+(.+?)\s+([-+]?[$₹€£]?\s*[\d,]+\.\d{2})"),
    ]
    results = []
    for raw_line in text.split('\n'):
        line = raw_line.strip()
        if not line:
            continue
        for pat in patterns:
            match = pat.search(line)
            if match:
                date_str, description, amount_str = match.groups()
                clean_amt_str = re.sub(r"[$₹€£,\s]", "", amount_str)
                try:
                    amt_val = abs(float(clean_amt_str))
                    if math.isfinite(amt_val) and amt_val > 0 and description.strip():
                        results.append((date_str.strip(), description.strip(), round(amt_val, 2)))
                        break
                except ValueError:
                    continue
    return results


@app.route('/api/upload', methods=['POST'])
@requires_auth
def upload_statement():
    if 'file' not in request.files:
        return jsonify({"error": "No file uploaded"}), 400

    file = request.files['file']
    user_id = request.user_id

    if file.filename == '':
        return jsonify({"error": "Missing file"}), 400

    filename = secure_filename(file.filename)
    if not filename:
        return jsonify({"error": "Invalid filename"}), 400

    allowed_extensions = {'.pdf', '.csv', '.txt'}
    _, ext = os.path.splitext(filename.lower())
    if ext not in allowed_extensions:
        return jsonify({"error": "Invalid file extension. Only .pdf, .csv, and .txt are allowed"}), 400

    try:
        file.seek(0, os.SEEK_END)
        file_size = file.tell()
        file.seek(0)
        if file_size > 10 * 1024 * 1024:
            return jsonify({"error": "File size exceeds 10MB limit"}), 400
    except Exception as e:
        return jsonify({"error": f"Failed to check file size: {str(e)}"}), 400

    temp_dir = tempfile.gettempdir()
    filepath = os.path.join(temp_dir, f"{uuid.uuid4().hex}_{filename}")

    try:
        file.save(filepath)
        parsed_rows = []

        if ext == '.pdf':
            extracted_parts = []
            with pdfplumber.open(filepath) as pdf:
                for page in pdf.pages:
                    page_text = page.extract_text() or ""
                    if page_text:
                        extracted_parts.append(page_text)
            extracted_text = "\n".join(extracted_parts)
            if not extracted_text.strip():
                return jsonify({"error": "No readable text found in PDF. Scanned/image-only PDFs are not supported."}), 400
            parsed_rows = parse_statement_lines(extracted_text)

        elif ext == '.csv':
            with open(filepath, 'r', encoding='utf-8-sig', errors='replace') as f:
                raw_csv = f.read()
            reader = csv.reader(io.StringIO(raw_csv))
            for row in reader:
                if len(row) >= 3:
                    date_str = row[0].strip()
                    description = row[1].strip()
                    clean_amt_str = re.sub(r"[$₹€£,\s]", "", row[2].strip())
                    try:
                        amt_val = abs(float(clean_amt_str))
                        if math.isfinite(amt_val) and amt_val > 0 and description:
                            parsed_rows.append((date_str, description, round(amt_val, 2)))
                    except ValueError:
                        continue
            if not parsed_rows:
                parsed_rows = parse_statement_lines(raw_csv)

        else:
            with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
                extracted_text = f.read()
            parsed_rows = parse_statement_lines(extracted_text)

        if not parsed_rows:
            return jsonify({"error": "No valid transactions matched in the uploaded statement."}), 400

        added_txs = []
        with transactions_table.batch_writer() as batch:
            for date_str, description, amt_val in parsed_rows:
                new_id = str(uuid.uuid4())
                item = {
                    'id': new_id,
                    'userId': user_id,
                    'name': description[:120],
                    'amount': str(amt_val),
                    'category': categorize_description(description),
                    'date': date_str[:40]
                }
                batch.put_item(Item=item)
                added_txs.append(item)

        return jsonify({"message": "Successfully processed statement", "count": len(added_txs)}), 200

    except Exception as e:
        log_debug(f"Upload parsing error: {str(e)}")
        return jsonify({"error": f"Failed to parse statement: {str(e)}"}), 500
    finally:
        if os.path.exists(filepath):
            try:
                os.remove(filepath)
            except OSError:
                pass


if __name__ == '__main__':
    port = int(os.environ.get("PORT", 5000))
    debug_mode = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(host="0.0.0.0", port=port, debug=debug_mode)
