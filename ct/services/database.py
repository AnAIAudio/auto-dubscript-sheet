"""AWS SDK의 기본 자격 증명으로 시크릿을 조회해 anai-service-api와 같은 DB에 연결한다."""

import os
import threading
import time
from functools import cache
from pathlib import Path

import psycopg

from ct.services import keys

_lock = threading.Lock()
_credentials = {}
_expiry = 0.0


def production():
    return os.getenv("RUN_ENV") == "production"


def connect():
    global _credentials, _expiry
    with _lock:
        if time.monotonic() >= _expiry:
            secret = os.getenv("DUBSCRIPT_DB_SECRET_ID") or (
                "production/rds/anai-wave" if production() else "dev/rds/anai-dev"
            )
            fields = ("host", "username", "password")
            values = keys.read_fields(
                secret,
                fields,
                os.getenv("DUBSCRIPT_DB_SECRET_REGION", "ap-northeast-1"),
            )
            if not all(values.values()):
                raise keys.SecretError(
                    "DB 시크릿에 host, username, password가 필요합니다."
                )
            _credentials = dict(
                host=values["host"],
                user=values["username"],
                password=values["password"],
            )
            _expiry = time.monotonic() + 300
    return psycopg.connect(
        **_credentials,
        dbname="anai",
        port=5432,
        sslmode="verify-full",
        sslrootcert="/etc/ssl/certs/rds-global-bundle.pem",
        connect_timeout=5,
        application_name="dubnote",
    )


@cache
def read_sql(path):
    return (Path(__file__).parent / path).read_text("utf-8")


def initialize():
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(49738126)")
        db.execute(read_sql("schema.sql"))
