"""
Module for test jwt scenarios and the main weaknesses
"""

import time

import pytest
from freezegun import freeze_time
from litestar.exceptions import HTTPException
from pydantic import SecretStr

from app.core.config import get_settings
from app.core.security import jwt


@freeze_time("2024-01-01")
def test_jwt_payload_is_correct() -> None:
    user_id = "test_user_id"
    token = jwt.create_jwt_token(user_id, session_id=1)

    assert token.payload.iat == int(time.time())
    assert token.payload.sub == user_id
    assert jwt.verify_jwt_token(token=token.access_token).sub == user_id
    assert token.payload.iss == get_settings().security.jwt_issuer
    assert (
        token.payload.exp
        == int(time.time()) + get_settings().security.jwt_access_token_expire_secs
    )


def test_jwt_error_after_exp_time() -> None:
    user_id = "test_user_id"
    with freeze_time("2024-01-01"):
        token = jwt.create_jwt_token(user_id, session_id=1)
    with freeze_time("2024-02-01"):
        with pytest.raises(HTTPException) as e:
            jwt.verify_jwt_token(token=token.access_token)

        assert e.value.detail == "Token invalid: Signature has expired"


def test_jwt_error_before_iat_time() -> None:
    user_id = "test_user_id"
    with freeze_time("2024-01-01"):
        token = jwt.create_jwt_token(user_id, session_id=1)
    with freeze_time("2023-12-01"):
        with pytest.raises(HTTPException) as e:
            jwt.verify_jwt_token(token=token.access_token)

        assert e.value.detail == "Token invalid: The token is not yet valid (iat)"


def test_jwt_error_with_invalid_token() -> None:
    with pytest.raises(HTTPException) as e:
        jwt.verify_jwt_token(token="invalid!")

    assert e.value.detail == "Token invalid: Not enough segments"


def test_jwt_error_with_invalid_issuer() -> None:
    user_id = "test_user_id"
    token = jwt.create_jwt_token(user_id, session_id=1)

    get_settings().security.jwt_issuer = "another_issuer"

    with pytest.raises(HTTPException) as e:
        jwt.verify_jwt_token(token=token.access_token)

    assert e.value.detail == "Token invalid: Invalid issuer"


def test_jwt_error_with_invalid_secret_key() -> None:
    user_id = "test_user_id"
    token = jwt.create_jwt_token(user_id, session_id=1)
    ch_now = SecretStr("the secret has changed now!")
    get_settings().security.jwt_secret_key = ch_now

    with pytest.raises(HTTPException) as e:
        jwt.verify_jwt_token(token=token.access_token)

    assert e.value.detail == "Token invalid: Signature verification failed"
