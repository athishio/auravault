# AuraVault AI

AuraVault AI is a multi-user personal wealth and expense tracker featuring an integrated AI financial advisor powered by Google Gemini.

![AuraVault Dashboard](./docs/dashboard-preview.png)

## Features

- **Multi-User Vault & Authentication**: Email/password registration and sign-in with isolated per-user data, editable profile display names, and `HttpOnly` JWT session cookies.
- **Transaction Ledger & Dashboard**: Real-time spending tracker, quick-add transactions, balance/savings cards, and ledger management.
- **Statement Parsing & Rule-Based Categorization**: Extracts transaction lines from uploaded PDF, CSV, or text statements using `pdfplumber` text extraction, `csv.reader`, and regex pattern matching for dates, descriptions, and amounts. Transactions are categorized automatically using keyword rules (e.g. "rent" → Housing, "salary" → Salary, "atm" → Cash).
- **AI Financial Advisor Chat**: Conversational financial assistant powered by Google Gemini (`gemini-3.5-flash`) with live context access to your current balance, category-wise spending breakdown, and recent transactions, guarded by informational-only financial disclaimers.
- **Visual Analytics**: Interactive charts showing expense breakdowns, monthly trends, and categories.

## Architecture

AuraVault is built as a decoupled client-server application with a Backend-for-Frontend (BFF) proxy pattern:
- **Frontend & Server Proxy (Next.js)**: Built with React, TypeScript, and Tailwind CSS. Browser requests stay same-origin (`/api/auth/*` and `/api/backend/*`), while Next.js server-side Route Handlers manage `HttpOnly` session cookies and attach `Authorization: Bearer <jwt>` headers before forwarding to Flask — keeping all tokens and backend URLs off the client bundle.
- **Backend (Flask)**: A lightweight Python REST API that verifies `HS256` JWTs, enforces per-user isolation, parses statements (`pdfplumber` + `csv` + regex), applies keyword categorization rules, persists data to PostgreSQL / SQLite / DynamoDB via `db.py`, and queries the Google Gemini API.

```mermaid
graph TD
    Browser[Browser UI] -->|Same-origin + HttpOnly Cookie| Proxy[Next.js API Proxy]
    Proxy -->|Authorization: Bearer JWT| Server[Flask Backend]
    Server -->|Read/Write Per-User Data| DB[(PostgreSQL / SQLite / DynamoDB)]
    Server -->|Generate Analysis| Gemini[Google Gemini API]
```

## Tech Stack

- **Frontend**: Next.js (App Router), React, TypeScript, Tailwind CSS, Radix UI, Recharts, Lucide Icons, pnpm
- **Backend**: Flask, PyJWT, pg8000, Boto3, pdfplumber, Werkzeug, python-dotenv
- **AI Engine**: Google Gemini API (`google-generativeai` / `gemini-3.5-flash` for Advisor Chat)
- **Database**: PostgreSQL (`DATABASE_URL` on Render), SQLite (`USE_SQLITE=1` for local dev), or Amazon DynamoDB (optional)
- **Deployment**: Vercel (Frontend), Render (Backend + PostgreSQL)

---

## Required Environment Variables

### Backend (`ai-backend/`)

| Variable Name | Description | Example / Format |
|---|---|---|
| `JWT_SECRET` | Secret key used to sign and verify `HS256` JWT session tokens. | `your_long_random_secret_string` |
| `API_KEY` | Google Gemini API access key. | `AIzaSy...` |
| `DATABASE_URL` | PostgreSQL connection URL (recommended for Render/production). | `postgresql://user:pass@host/db` |
| `USE_SQLITE` | Set to `1` for local development using `auravault.db` with zero setup. | `1` |
| `AWS_ACCESS_KEY_ID` | *(Optional)* AWS access key if using DynamoDB instead of Postgres/SQLite. | `AKIA...` |
| `AWS_SECRET_ACCESS_KEY` | *(Optional)* AWS secret key if using DynamoDB. | `...` |
| `ALLOWED_ORIGIN` | Comma-separated list of CORS origins allowed to access the API. | `https://auravault-two.vercel.app` |
| `FLASK_DEBUG` | Enables Flask debug mode when set to `1`. | `0` |

### Frontend (`auravault/`)

| Variable Name | Description | Example / Format |
|---|---|---|
| `API_URL` | Server-side base URL of the Flask backend (used by Next.js Route Handlers, never exposed to the browser). | `https://auravault-backend.onrender.com` |

---

## Local Setup

### Prerequisites
Ensure you have `Node.js` (v18+), `pnpm` (v11+), and `Python` (3.12+) installed.

### 1. Setup Backend (`ai-backend/`)
1. Navigate to the backend directory:
   ```bash
   cd ai-backend
   ```
2. Create and activate a Python virtual environment:
   ```bash
   python -m venv venv
   # On Windows (Git Bash):
   source venv/Scripts/activate
   # On macOS/Linux:
   source venv/bin/activate
   ```
3. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
4. Copy the environment template and fill in your values (`JWT_SECRET`, `API_KEY`, and `USE_SQLITE=1` for local SQLite):
   ```bash
   cp .env.example .env
   ```
5. Run the Flask server (runs on port 5000 by default):
   ```bash
   python app.py
   ```

### 2. Setup Frontend (`auravault/`)
1. Navigate to the frontend directory:
   ```bash
   cd auravault
   ```
2. Install Node dependencies:
   ```bash
   pnpm install
   ```
3. Copy the environment template and set `API_URL=http://127.0.0.1:5000`:
   ```bash
   cp .env.example .env.local
   ```
4. Start the development server (runs on port 3000 by default):
   ```bash
   pnpm dev
   ```

---

## Security Architecture

- **Zero Browser-Exposed Secrets**: No `NEXT_PUBLIC_` API secrets exist in client-side JavaScript bundles.
- **HttpOnly Session Cookies**: Authentication tokens are stored in `HttpOnly`, `SameSite=Lax` cookies (`Secure` in production) and attached server-side by Next.js API Route Handlers.
- **Per-User Data Isolation**: Passwords are hashed with `werkzeug.security`, and every database query, upload, and delete is strictly scoped to the `userId` (`sub`) verified from the `HS256` JWT.
- **Safe Logging & Upload Cleanup**: Authentication headers/tokens are never logged, and uploaded statement temp files are always cleaned up in a `finally` block.
- **AI Financial Guardrails**: Gemini responses are constrained to informational analytics using the user's recorded telemetry and are explicitly framed as non-certified financial guidance.

---

## Live Demo

- **Hosted Application**: https://auravault-two.vercel.app
- **API Backend Service**: https://auravault-backend.onrender.com
