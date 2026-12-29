import json

import boto3
import pytest
from botocore.stub import Stubber

from ct.media import captions
from ct.services import claude_cli, keys, setup


@pytest.fixture
def secrets(monkeypatch):
    client = boto3.client(
        "secretsmanager",
        region_name="us-east-1",
        aws_access_key_id="testing",
        aws_secret_access_key="testing",
    )

    def get_client(service, *, region_name, config):
        assert service == "secretsmanager"
        assert region_name == "us-east-1"
        return client

    monkeypatch.setattr(keys.boto3, "client", get_client)
    monkeypatch.setenv("DUBSCRIPT_DB_SECRET_ID", "testing/shared")
    monkeypatch.setenv("DUBSCRIPT_DB_SECRET_REGION", "us-east-1")
    monkeypatch.setattr(keys, "_expires", 0)
    monkeypatch.setattr(keys, "_values", {})
    with Stubber(client) as stub:
        yield stub
        stub.assert_no_pending_responses()


def test_rotated_credentials_only_reach_their_consumer(secrets, monkeypatch):
    for token in ("test-first", "test-next"):
        secrets.add_response(
            "get_secret_value",
            {
                "SecretString": json.dumps(
                    {"GROQ_API_KEY": "test-asr", "CLAUDE_CODE_OAUTH_TOKEN": token}
                )
            },
            {"SecretId": "testing/shared"},
        )
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-aws")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-paid-api")
    assert keys.get("groq") == "test-asr"
    assert keys.get("gemini") is None
    env = claude_cli.auth_environment()
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "test-first"
    assert (
        not {"AWS_SECRET_ACCESS_KEY", "ANTHROPIC_API_KEY", "GROQ_API_KEY"} & env.keys()
    )
    monkeypatch.setattr(keys, "_expires", 0)
    assert keys.get("claude") == "test-next"


def test_company_api_key_replaces_subscription_token(secrets):
    secrets.add_response(
        "get_secret_value",
        {
            "SecretString": json.dumps(
                {
                    "ANTHROPIC_API_KEY": "test-company",
                    "CLAUDE_CODE_OAUTH_TOKEN": "test-personal",
                }
            )
        },
        {"SecretId": "testing/shared"},
    )
    env = claude_cli.auth_environment()
    assert env["ANTHROPIC_API_KEY"] == "test-company"
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert claude_cli.redact_credentials("key test-company", env) == "key [redacted]"


def test_ai_keys_come_from_the_dedicated_secret(secrets, monkeypatch):
    monkeypatch.setenv("DUBSCRIPT_AI_SECRET_ID", "testing/ai")
    secrets.add_response(
        "get_secret_value",
        {"SecretString": json.dumps({"ANTHROPIC_API_KEY": "test-company"})},
        {"SecretId": "testing/ai"},
    )
    assert keys.get("anthropic") == "test-company"


def test_missing_ai_credentials_name_both_fields(secrets):
    secrets.add_response("get_secret_value", {"SecretString": "{}"})
    with pytest.raises(keys.SecretError, match="ANTHROPIC_API_KEY.*CLAUDE_CODE"):
        claude_cli.auth_environment()


def test_secret_errors_do_not_disclose_values(secrets):
    secrets.add_client_error(
        "get_secret_value",
        service_error_code="AccessDeniedException",
        service_message="private-detail",
    )
    with pytest.raises(keys.SecretError, match="AccessDeniedException") as error:
        keys.get("groq")
    assert "private-detail" not in str(error.value)
    secrets.add_response("get_secret_value", {"SecretString": "private-detail"})
    with pytest.raises(keys.SecretError, match="SecretString") as error:
        keys.get("claude")
    assert "private-detail" not in str(error.value)


def test_missing_ai_fields_keep_service_status_available(secrets):
    secrets.add_response(
        "get_secret_value", {"SecretString": '{"claude_key":"test-api"}'}
    )
    assert all(
        not service["ok"] and keys.FIELDS[name] in service["detail"]
        for name, service in setup.service_status().items()
    )


def test_gemini_reads_existing_shared_field(secrets):
    secrets.add_response(
        "get_secret_value", {"SecretString": '{"gemini_key":"test-gemini"}'}
    )
    assert keys.get("gemini") == "test-gemini"


def test_tesseract_converts_words_to_bottom_left_line_box(monkeypatch, tmp_path):
    from subprocess import CompletedProcess

    rows = [
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
        "1\t1\t0\t0\t0\t0\t0\t0\t200\t100\t-1\t",
        "5\t1\t1\t1\t1\t1\t20\t10\t20\t10\t90\t하나",
        "5\t1\t1\t1\t1\t2\t50\t10\t30\t10\t80\t둘",
    ]
    monkeypatch.setattr(
        captions.subprocess,
        "run",
        lambda cmd, **_: CompletedProcess(cmd, 0, "\n".join(rows)),
    )
    assert captions._ocr_image(tmp_path / "frame.jpg") == [
        {"text": "하나 둘", "box": [0.1, 0.8, 0.3, 0.1], "conf": 0.85}
    ]


@pytest.mark.parametrize(
    ("environment", "expected"),
    [("development", "dev/rds/anai-dev"), ("production", "production/rds/anai-wave")],
)
def test_db_and_ai_read_the_same_environment_secret(monkeypatch, environment, expected):
    from ct.services import database

    seen = []

    class Client:
        def get_secret_value(self, *, SecretId):
            seen.append(SecretId)
            return {
                "SecretString": json.dumps(
                    {
                        "host": "db.example",
                        "username": "app",
                        "password": "test-password ",
                        "GROQ_API_KEY": "test-asr",
                    }
                )
            }

    def get_client(service, *, region_name, config):
        assert (service, region_name) == ("secretsmanager", "ap-northeast-1")
        return Client()

    monkeypatch.setenv("RUN_ENV", environment)
    monkeypatch.delenv("DUBSCRIPT_DB_SECRET_ID", raising=False)
    monkeypatch.delenv("DUBSCRIPT_DB_SECRET_REGION", raising=False)
    monkeypatch.setattr(database, "_expiry", 0)
    monkeypatch.setattr(database, "_credentials", {})
    monkeypatch.setattr(keys, "_expires", 0)
    monkeypatch.setattr(keys, "_values", {})
    monkeypatch.setattr(keys.boto3, "client", get_client)
    monkeypatch.setattr(database.psycopg, "connect", lambda **options: options)
    options = database.connect()
    assert (
        options["dbname"],
        options["port"],
        options["password"],
        options["sslmode"],
    ) == ("anai", 5432, "test-password ", "verify-full")
    assert database.connect() == options and seen == [expected]
    assert keys.get("groq") == "test-asr" and seen == [expected, expected]
