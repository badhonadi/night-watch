# Night Watch — Real-Time Fraud Rule Engine

**Byte City AI Hackathon (RUET CSE Fest 2K27) — Mission 01: Night Watch**

Night Watch is a real-time, stateful HTTP fraud-evaluation engine for Byte City Bank. It receives simulated banking night streams per `session_id`, reorders out-of-order deliveries with bounded gap timeouts, enforces idempotency, compiles natural-English fraud rulesets into an executable AST, maintains per-night account balances/holds/freezes/history, and returns exact synchronous decisions.

## Technology Stack

- **Language:** Python 3.12+ (tested on Python 3.15.2)
- **Web Framework:** FastAPI
- **ASGI Server:** Uvicorn
- **Validation & Parsing:** Strict custom JSON & schema validation (`app/validation.py`) + deterministic natural-language rule compiler (`app/rule_engine/compiler.py`)
- **Testing:** `pytest` + `httpx` (`ASGITransport` & FastAPI `TestClient`)

## Project Structure

```
night-watch/
├── app/
│   ├── __init__.py
│   ├── main.py                 # FastAPI app, GET /health, POST /decide
│   ├── models.py               # Domain constants, enums, compiled rule models
│   ├── validation.py           # Strict request validation & error codes (400)
│   ├── bank.py                 # Per-night balances, holds, freezes, pipeline
│   ├── session.py              # Session isolation, OOO buffering, gap timeout, idempotency
│   └── rule_engine/
│       ├── __init__.py
│       ├── keywords.py         # Official Keyword Table (event fields, built-ins, features)
│       ├── facts.py            # Built-in fact & rolling-window feature computation
│       ├── compiler.py         # Natural-English rule compiler (Rule Language §1.7)
│       └── evaluator.py        # Strict-type condition evaluator & ruleset runner
├── tests/
│   ├── fixtures/
│   │   └── Night_Watch_Night_0.json
│   ├── test_night_0.py
│   ├── test_validation.py
│   ├── test_ooo_idempotency.py
│   ├── test_bank_mechanics.py
│   └── test_rule_engine.py
├── requirements.txt
├── Dockerfile
├── render.yaml
├── .env.example
├── .gitignore
├── .dockerignore
└── README.md
```

## Local Setup

1. **Clone the repository:**
   ```bash
   git clone https://github.com/badhonadi/night-watch.git
   cd night-watch
   ```

2. **Create and activate a Python virtual environment:**
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   # Linux/macOS:
   source .venv/bin/activate
   ```

3. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

4. **Environment variables:**
   Copy `.env.example` to `.env` if needed (no database or external API keys are required; all night state is isolated in memory per `session_id`):
   ```bash
   cp .env.example .env
   ```
   - `PORT`: Listening port (default `8000`)
   - `LOG_LEVEL`: Uvicorn/app log level (default `info`)

5. **Run the server:**
   ```bash
   uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```

## Database Setup

No external database is required. Each `session_id` represents an isolated simulated night with no state carried over between nights, so state is managed in memory per session with `asyncio.Lock` concurrency control.

## API Endpoints

### `GET /health`
Returns HTTP `200`:
```json
{"status": "ok"}
```

### `POST /decide`
Accepts one event JSON object and returns HTTP `200` with the synchronous decision, or `400` / `409` / `422` with `{"error": "<CODE>"}`.

**Example non-money response (`SESSION_START`, `LOGIN`, `SIM_SWAP`, `RULES_UPDATE`, `SESSION_END`, etc.):**
```json
{
  "decision": "ACK",
  "reason_codes": ["NONE"],
  "matched_rules": [],
  "actions": []
}
```

**Example money-out response (`TRANSFER`):**
```json
{
  "decision": "HOLD",
  "reason_codes": ["ACCOUNT_TAKEOVER"],
  "matched_rules": ["R-ATO-03"],
  "actions": [],
  "balance_after": 65000,
  "facts": {
    "f.mins_since_sim_swap": 15,
    "counterparty.is_new": true,
    "f.out_count_10m": 0,
    "f.failed_logins_45m": 2
  },
  "explanation": "HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: f.mins_since_sim_swap=15, counterparty.is_new=true, f.out_count_10m=0, f.failed_logins_45m=2."
}
```

## Running Automated Tests

```bash
python -m pytest -v
```

The test suite includes:
- Full replay of `Night_Watch_Night_0.json` (including out-of-order wave `[4, 3]` and live `RULES_UPDATE`)
- Request & schema validation (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`)
- Out-of-order buffering, `gap_timeout_ms`, `STALE_SEQ`, idempotency, `PAYLOAD_MISMATCH`, and concurrent session isolation
- Bank mechanics (holds, Dhaka-hour capacity, `HOLD_CAPACITY_EXCEEDED`, `FREEZE`, `ANALYST_VERDICT`, `INTERNAL` transfers)
- Rule engine operators, strict type checks, missing-fact semantics, and natural-language compilation

## Deployment

### Render (Free Tier)
1. Push this repository to GitHub (`https://github.com/badhonadi/night-watch`).
2. Create a new **Web Service** on Render connected to the repo (or use `render.yaml`).
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
   - **Health Check Path:** `/health`
3. Once deployed, verify:
   - **Public API Base URL:** `<YOUR_RENDER_HTTPS_URL>` (fill in after deployment)
   - **Health Endpoint URL:** `<YOUR_RENDER_HTTPS_URL>/health`

### Docker
```bash
docker build -t night-watch .
docker run -p 8000:8000 night-watch
```

## AI Coding Assistants Used

- **Antigravity** (powered by **Gemini 4 Hydrogen (Medium)**) — used for architecture design, FastAPI implementation, deterministic natural-language rule compiler, and automated test suite.
