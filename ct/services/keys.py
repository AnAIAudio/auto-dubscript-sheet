"""AWS Secrets Manager의 JSON 시크릿 하나에서 현재 서비스 인증 정보를 읽는다."""

import json
import os
import threading
import time

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

FIELDS = {
    "groq": "GROQ_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "claude": "CLAUDE_CODE_OAUTH_TOKEN",
    "anthropic": "ANTHROPIC_API_KEY",
}
_lock = threading.Lock()
_values = {}
_expires = 0.0


class SecretError(RuntimeError):
    """SDK 응답이나 시크릿 내용을 노출하지 않고 화면에 표시할 수 있는 오류."""


def production():
    return os.getenv("RUN_ENV") == "production"


def database_secret_id():
    return os.getenv("DUBSCRIPT_DB_SECRET_ID") or (
        "production/rds/anai-wave" if production() else "dev/rds/anai-dev"
    )


def ai_secret_id():
    """AI 서비스 키 전용 시크릿. 지정하지 않으면 DB 시크릿에서 함께 읽는다."""
    return os.getenv("DUBSCRIPT_AI_SECRET_ID") or database_secret_id()


def get(name):
    global _values, _expires
    field = FIELDS[name]
    with _lock:
        if time.monotonic() >= _expires:
            _values = read_fields(
                (*FIELDS.values(), "gemini_key"), secret_id=ai_secret_id()
            )
            _expires = time.monotonic() + 300
        value = _values[field].strip()
        if name == "gemini" and not value:
            value = _values["gemini_key"].strip()
        return value or None


def read_fields(fields, secret_id=None):
    secret_id = secret_id or database_secret_id()
    try:
        client = boto3.client(
            "secretsmanager",
            region_name=os.getenv("DUBSCRIPT_DB_SECRET_REGION") or "ap-northeast-1",
            config=Config(
                connect_timeout=3,
                read_timeout=5,
                retries={"total_max_attempts": 2},
            ),
        )
        response = client.get_secret_value(SecretId=secret_id)
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "ClientError")
        raise SecretError(f"AWS Secrets Manager 조회 실패 ({code})") from None
    except BotoCoreError as error:
        raise SecretError(
            f"AWS 리전·인증·연결을 확인하세요 ({type(error).__name__})."
        ) from None
    try:
        values = json.loads(response["SecretString"])
    except (KeyError, TypeError, ValueError):
        raise SecretError(
            "AWS 시크릿에는 JSON 객체 형식의 SecretString이 필요합니다."
        ) from None
    if not isinstance(values, dict) or any(
        key in values and not isinstance(values[key], str) for key in fields
    ):
        raise SecretError("AWS 시크릿의 서비스 인증 값은 문자열이어야 합니다.")
    return {key: values.get(key, "") for key in fields}
