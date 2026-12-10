"""Read the current service credentials from one AWS Secrets Manager JSON secret."""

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
}
_lock = threading.Lock()
_values = {}
_expires = 0.0


class SecretError(RuntimeError):
    """Safe to display without exposing the SDK response or secret contents."""


def get(name):
    global _values, _expires
    field = FIELDS[name]
    with _lock:
        if time.monotonic() >= _expires:
            secret_id = os.environ.get("DUBSCRIPT_SECRET_ID")
            if not secret_id:
                raise SecretError("DUBSCRIPT_SECRET_ID를 설정하세요.")
            try:
                client = boto3.client(
                    "secretsmanager",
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
                key in values and not isinstance(values[key], str)
                for key in FIELDS.values()
            ):
                raise SecretError("AWS 시크릿의 서비스 인증 값은 문자열이어야 합니다.")
            _values = {key: values.get(key, "").strip() for key in FIELDS.values()}
            _expires = time.monotonic() + 300
        return _values[field] or None
