import json
import smtplib
import ssl
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv
from sqlalchemy.engine import make_url

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")
sys.path.insert(0, str(PROJECT_ROOT))

from app.config import Config
from scripts.database_healthcheck import check_mongodb, check_sql_database


def check_ai() -> dict[str, object]:
    if not Config.API_TOKEN or not Config.API_URL:
        return {"status": "NOT_CONFIGURED", "required": False}

    try:
        response = requests.post(
            Config.API_URL,
            headers={"Authorization": f"Bearer {Config.API_TOKEN}"},
            json={
                "inputs": "Reply with exactly OK.",
                "parameters": {"max_new_tokens": 8, "do_sample": False},
            },
            timeout=(5, 20),
        )
        response.raise_for_status()
        payload = response.json()
        generated = (
            payload[0].get("generated_text")
            if isinstance(payload, list) and payload and isinstance(payload[0], dict)
            else payload.get("generated_text") if isinstance(payload, dict) else None
        )
        if not isinstance(generated, str) or not generated.strip():
            return {"status": "UNAVAILABLE", "required": False, "error": "invalid_response"}
        return {"status": "HEALTHY", "required": False}
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else None
        return {
            "status": "DEGRADED" if status == 429 or (status and status >= 500) else "UNAVAILABLE",
            "required": False,
            "http_status": status,
        }
    except (requests.RequestException, ValueError, TypeError) as exc:
        return {"status": "UNAVAILABLE", "required": False, "error_type": type(exc).__name__}


def check_smtp() -> dict[str, object]:
    if not Config.MAIL_SERVER:
        return {"status": "NOT_CONFIGURED", "required": False}
    if Config.MAIL_USE_TLS and Config.MAIL_USE_SSL:
        return {"status": "UNAVAILABLE", "required": False, "error": "conflicting_tls_settings"}
    if bool(Config.MAIL_USERNAME) != bool(Config.MAIL_PASSWORD):
        return {"status": "UNAVAILABLE", "required": False, "error": "incomplete_credentials"}
    if Config.MAIL_USERNAME and not (Config.MAIL_USE_TLS or Config.MAIL_USE_SSL):
        return {"status": "UNAVAILABLE", "required": False, "error": "authenticated_smtp_requires_tls"}

    try:
        if Config.MAIL_USE_SSL:
            client = smtplib.SMTP_SSL(
                Config.MAIL_SERVER,
                Config.MAIL_PORT,
                timeout=8,
                context=ssl.create_default_context(),
            )
        else:
            client = smtplib.SMTP(Config.MAIL_SERVER, Config.MAIL_PORT, timeout=8)
        with client as smtp:
            smtp.ehlo()
            if Config.MAIL_USE_TLS:
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
            if Config.MAIL_USERNAME:
                smtp.login(Config.MAIL_USERNAME, Config.MAIL_PASSWORD)
        return {"status": "HEALTHY", "required": False, "delivery_test": "not_sent"}
    except smtplib.SMTPAuthenticationError as exc:
        return {
            "status": "UNAVAILABLE",
            "required": False,
            "error": "authentication_failed",
            "smtp_code": exc.smtp_code,
        }
    except (OSError, smtplib.SMTPException) as exc:
        return {"status": "UNAVAILABLE", "required": False, "error_type": type(exc).__name__}


def check_postgresql(sql: dict[str, object]) -> dict[str, object]:
    try:
        database_url = make_url(Config.SQLALCHEMY_DATABASE_URI)
    except (TypeError, ValueError):
        return {"status": "UNAVAILABLE", "configured": True, "required": False}
    if database_url.get_backend_name() != "postgresql":
        return {"status": "NOT_CONFIGURED", "configured": False, "required": False}
    return {
        "status": sql["status"],
        "provider": "Neon" if (database_url.host or "").lower().endswith(".neon.tech") else "PostgreSQL",
        "configured": True,
        "required": Config.APP_ENV == "production",
    }


def main() -> int:
    sql = check_sql_database()
    mongo = check_mongodb()
    postgresql = check_postgresql(sql)
    ai = check_ai()
    smtp = check_smtp()

    components = {
        "sql_database": sql,
        "postgresql": postgresql,
        "mongodb": mongo,
        "ai": ai,
        "smtp": smtp,
    }
    required_unavailable = any(
        component.get("required") and component.get("status") != "HEALTHY"
        for component in components.values()
    )
    optional_degraded = any(
        not component.get("required")
        and component.get("status") in {"DEGRADED", "UNAVAILABLE"}
        for component in components.values()
    )
    overall = (
        "UNAVAILABLE" if required_unavailable
        else "DEGRADED" if optional_degraded
        else "HEALTHY"
    )
    print(json.dumps({"status": overall, "components": components}, indent=2))
    return 1 if required_unavailable else 0


if __name__ == "__main__":
    raise SystemExit(main())
