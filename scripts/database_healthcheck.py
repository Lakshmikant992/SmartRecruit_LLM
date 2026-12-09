import json
import os
import sys
import uuid
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")
sys.path.insert(0, str(PROJECT_ROOT))

from pymongo import MongoClient
from sqlalchemy import inspect

from app import db
from app import models  # noqa: F401
from app.config import Config


def check_sql_database() -> dict[str, object]:
    result: dict[str, object] = {
        "database_url_configured": bool(os.environ.get("DATABASE_URL")),
        "driver": "unknown",
        "connection": "failed",
        "missing_tables": [],
        "read_write_probe": "not_run",
        "pool_reconnect_probe": "not_run",
    }
    app = Flask("database_healthcheck", instance_path=str(PROJECT_ROOT / "instance"))
    app.config.from_object(Config)
    db.init_app(app)
    engine = None
    try:
        with app.app_context():
            engine = db.engine
        result["driver"] = engine.dialect.name
        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1").scalar_one()
            result["connection"] = "ok"
            existing = set(inspect(connection).get_table_names())
            expected = set(db.metadata.tables)
            result["missing_tables"] = sorted(expected - existing)

        probe_table = f"health_probe_{uuid.uuid4().hex}"
        with engine.begin() as connection:
            connection.exec_driver_sql(f"CREATE TEMPORARY TABLE {probe_table} (value INTEGER NOT NULL)")
            connection.exec_driver_sql(f"INSERT INTO {probe_table} (value) VALUES (1)")
            value = connection.exec_driver_sql(f"SELECT value FROM {probe_table}").scalar_one()
            connection.exec_driver_sql(f"DROP TABLE {probe_table}")
            result["read_write_probe"] = "ok" if value == 1 else "failed"

        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1").scalar_one()
        result["pool_reconnect_probe"] = "ok"
    except Exception as exc:
        result["error_type"] = type(exc).__name__
        result["error"] = "Database check failed; connection details are suppressed."
    finally:
        if engine is not None:
            engine.dispose()
    return result


def check_mongodb() -> dict[str, object]:
    uri = Config.MONGO_URI
    result: dict[str, object] = {
        "configured": bool(uri),
        "database_configured": bool(Config.MONGO_DB_NAME),
        "required": Config.APP_ENV == "production",
        "connection": "not_configured" if not uri else "failed",
        "read_write_probe": "not_run",
    }
    if not uri:
        return result

    client = None
    collection = None
    try:
        client = MongoClient(
            uri,
            serverSelectionTimeoutMS=5000,
            connectTimeoutMS=5000,
        )
        client.admin.command("ping")
        result["connection"] = "ok"
        collection_name = f"__ruc_rut_health_{uuid.uuid4().hex}"
        collection = client[Config.MONGO_DB_NAME][collection_name]
        probe_id = uuid.uuid4().hex
        collection.insert_one({"_id": probe_id, "probe": True})
        found = collection.find_one({"_id": probe_id})
        deleted = collection.delete_one({"_id": probe_id}).deleted_count
        result["read_write_probe"] = "ok" if found and deleted == 1 else "failed"
    except Exception as exc:
        result["error_type"] = type(exc).__name__
        result["error"] = "MongoDB check failed; connection details are suppressed."
    finally:
        if collection is not None:
            try:
                collection.drop()
            except Exception as exc:
                result["cleanup"] = "failed"
                result["cleanup_error_type"] = type(exc).__name__
        if client is not None:
            client.close()
    return result


def main() -> int:
    sql = check_sql_database()
    mongo = check_mongodb()
    mongo_required = Config.APP_ENV == "production"
    mongo_ok = mongo["connection"] == "ok" and mongo["read_write_probe"] == "ok"
    if not mongo["configured"] and not mongo_required:
        mongo_ok = True
    if mongo.get("cleanup") == "failed":
        mongo_ok = False

    sql_ok = (
        sql["connection"] == "ok"
        and sql["missing_tables"] == []
        and sql["read_write_probe"] == "ok"
        and sql["pool_reconnect_probe"] == "ok"
    )
    status = "failed" if not sql_ok or not mongo_ok else (
        "partial" if not mongo["configured"] else "ok"
    )
    report = {
        "application": "SmartRecruit_LLM",
        "environment": Config.APP_ENV,
        "sql_database": sql,
        "mongodb": mongo,
        "status": status,
    }
    print(json.dumps(report, indent=2))
    return 0 if status in {"ok", "partial"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
