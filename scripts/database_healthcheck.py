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

from app import _enable_sqlite_foreign_keys, db
from app import models  # noqa: F401
from app.config import Config


def check_sql_database() -> dict[str, object]:
    result: dict[str, object] = {
        "database_url_configured": bool(os.environ.get("DATABASE_URL")),
        "status": "UNAVAILABLE",
        "driver": "unknown",
        "connection": "failed",
        "foreign_key_enforcement": "not_checked",
        "missing_foreign_keys": [],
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
            _enable_sqlite_foreign_keys(engine)
        result["driver"] = engine.dialect.name
        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1").scalar_one()
            result["connection"] = "ok"
            if engine.dialect.name == "sqlite":
                enabled = connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one()
                result["foreign_key_enforcement"] = "enabled" if enabled == 1 else "disabled"
            else:
                result["foreign_key_enforcement"] = "database_native"
            existing = set(inspect(connection).get_table_names())
            expected = set(db.metadata.tables)
            result["missing_tables"] = sorted(expected - existing)
            missing_foreign_keys = []
            inspector = inspect(connection)
            for table_name, table in db.metadata.tables.items():
                if table_name not in existing:
                    continue
                actual = {
                    (
                        tuple(foreign_key.get("constrained_columns") or ()),
                        foreign_key.get("referred_table"),
                        tuple(foreign_key.get("referred_columns") or ()),
                    )
                    for foreign_key in inspector.get_foreign_keys(table_name)
                }
                for constraint in table.foreign_key_constraints:
                    expected_foreign_key = (
                        tuple(column.name for column in constraint.columns),
                        constraint.elements[0].column.table.name,
                        tuple(element.column.name for element in constraint.elements),
                    )
                    if expected_foreign_key not in actual:
                        missing_foreign_keys.append((table_name, expected_foreign_key))
            result["missing_foreign_keys"] = missing_foreign_keys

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
        result["status"] = (
        "HEALTHY"
        if result["missing_tables"] == []
        and result["missing_foreign_keys"] == []
        and result["foreign_key_enforcement"] in {"enabled", "database_native"}
        and result["read_write_probe"] == "ok"
        and result["pool_reconnect_probe"] == "ok"
        else "UNAVAILABLE"
        )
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
        "status": "UNAVAILABLE" if uri else "NOT_CONFIGURED",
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
        result["status"] = (
            "HEALTHY" if result["read_write_probe"] == "ok" else "UNAVAILABLE"
        )
    except Exception as exc:
        result["error_type"] = type(exc).__name__
        result["error"] = "MongoDB check failed; connection details are suppressed."
    finally:
        if collection is not None:
            try:
                collection.drop()
            except Exception as exc:
                result["status"] = "UNAVAILABLE"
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
        and sql["missing_foreign_keys"] == []
        and sql["foreign_key_enforcement"] in {"enabled", "database_native"}
        and sql["read_write_probe"] == "ok"
        and sql["pool_reconnect_probe"] == "ok"
    )
    if not sql_ok or (mongo_required and not mongo_ok):
        status = "UNAVAILABLE"
    elif mongo["configured"] and not mongo_ok:
        status = "DEGRADED"
    else:
        status = "HEALTHY"
    report = {
        "application": "SmartRecruit_LLM",
        "environment": Config.APP_ENV,
        "sql_database": sql,
        "mongodb": mongo,
        "status": status,
    }
    print(json.dumps(report, indent=2))
    return 0 if status in {"HEALTHY", "DEGRADED"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
