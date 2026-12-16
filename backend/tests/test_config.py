import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_production_rejects_default_api_key():
    with pytest.raises(ValidationError):
        Settings(APP_ENV="production", API_KEY="change-me")


def test_production_accepts_long_api_key():
    settings = Settings(APP_ENV="production", API_KEY="a" * 32)
    assert settings.API_KEY == "a" * 32


def test_demo_can_use_documented_demo_key():
    settings = Settings(APP_ENV="demo", API_KEY="change-me")
    assert settings.API_KEY == "change-me"
