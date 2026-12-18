from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any, Iterator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_database_url
from app.orm_models import Base, SettingRow
from app.security import decrypt_setting_value, encrypt_setting_value

_ENGINE_CACHE: dict[str, Engine] = {}
_SESSION_FACTORY_CACHE: dict[str, sessionmaker[Session]] = {}

_CAMPAIGN_INPUT_COLUMNS = {
    "target_country_code": "VARCHAR(2) NOT NULL DEFAULT 'IN'",
    "meta_image_url": "TEXT NOT NULL DEFAULT ''",
    "shipping_cost_per_unit": "FLOAT NOT NULL DEFAULT 0",
    "fulfillment_cost_per_unit": "FLOAT NOT NULL DEFAULT 0",
    "payment_processing_fee_percent": "FLOAT NOT NULL DEFAULT 0",
    "other_variable_cost_per_unit": "FLOAT NOT NULL DEFAULT 0",
    "one_time_campaign_cost": "FLOAT NOT NULL DEFAULT 0",
    "sales_target_units": "INTEGER",
    "campaign_duration_days": "INTEGER NOT NULL DEFAULT 30",
    "campaign_start_date": "DATE",
    "campaign_timezone": "VARCHAR(64) NOT NULL DEFAULT 'Asia/Kolkata'",
}

_CHANNEL_METRIC_COLUMNS = {
    "provider_resources_json": "TEXT NOT NULL DEFAULT '{}'",
    "platform_reach": "INTEGER",
    "platform_impressions": "INTEGER",
    "platform_clicks": "INTEGER",
    "platform_spend": "FLOAT",
    "platform_currency": "VARCHAR(10) NOT NULL DEFAULT ''",
    "platform_metrics_start_date": "DATE",
    "platform_metrics_end_date": "DATE",
    "platform_metrics_synced_at": "TIMESTAMP",
}

_CAMPAIGN_MESSAGE_COLUMNS = {
    "provider_status_updated_at": "TIMESTAMP",
}


def get_engine(database_url: str | None = None) -> Engine:
    url = database_url or get_database_url()
    if url not in _ENGINE_CACHE:
        connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        engine = create_engine(url, future=True, pool_pre_ping=True, connect_args=connect_args)
        if url.startswith("sqlite"):
            @event.listens_for(engine, "connect")
            def _enable_sqlite_fk(dbapi_conn: Any, _: Any) -> None:
                cursor = dbapi_conn.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()
        _ENGINE_CACHE[url] = engine
    return _ENGINE_CACHE[url]


def get_session_factory(database_url: str | None = None) -> sessionmaker[Session]:
    url = database_url or get_database_url()
    if url not in _SESSION_FACTORY_CACHE:
        engine = get_engine(url)
        _SESSION_FACTORY_CACHE[url] = sessionmaker(
            bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
        )
    return _SESSION_FACTORY_CACHE[url]


def init_db(database_url: str | None = None) -> None:
    engine = get_engine(database_url)
    Base.metadata.create_all(bind=engine)
    with db_session(database_url) as session:
        for setting in session.query(SettingRow).all():
            plaintext = decrypt_setting_value(setting.key, setting.value)
            encrypted = encrypt_setting_value(setting.key, plaintext)
            if encrypted != setting.value:
                setting.value = encrypted
    inspector = inspect(engine)
    if "campaigns" not in inspector.get_table_names():
        return

    existing_columns = {
        column["name"] for column in inspector.get_columns("campaigns")
    }
    with engine.begin() as connection:
        for column_name, column_definition in _CAMPAIGN_INPUT_COLUMNS.items():
            if column_name not in existing_columns:
                connection.execute(
                    text(
                        f"ALTER TABLE campaigns ADD COLUMN "
                        f"{column_name} {column_definition}"
                    )
                )

        if "created_at" in existing_columns:
            if engine.dialect.name == "sqlite":
                start_date_expression = "date(created_at)"
            else:
                start_date_expression = "CAST(created_at AS DATE)"
        else:
            start_date_expression = "CURRENT_DATE"
        connection.execute(
            text(
                "UPDATE campaigns SET campaign_start_date = "
                f"{start_date_expression} WHERE campaign_start_date IS NULL"
            )
        )

        for table_name, columns in (
            ("channel_executions", _CHANNEL_METRIC_COLUMNS),
            ("campaign_messages", _CAMPAIGN_MESSAGE_COLUMNS),
        ):
            table_columns = {
                column["name"] for column in inspect(connection).get_columns(table_name)
            }
            for column_name, column_definition in columns.items():
                if column_name not in table_columns:
                    connection.execute(
                        text(
                            f"ALTER TABLE {table_name} ADD COLUMN "
                            f"{column_name} {column_definition}"
                        )
                    )


@contextmanager
def db_session(database_url: str | None = None) -> Iterator[Session]:
    factory = get_session_factory(database_url)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


def is_postgres_active(database_url: str | None = None) -> bool:
    url = database_url or get_database_url()
    return url.startswith("postgresql")
