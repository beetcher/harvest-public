"""Guard: tests must never reach a real API key, even when .env is filled in."""

import os

import pytest

import config
from common.errors import ConfigError
from harvest_db import distill


def test_tests_do_not_read_the_real_env_file():
    assert not config.ENV_FILE.exists()
    assert config.ENV_FILE != config.ROOT / ".env"
    assert "ANTHROPIC_API_KEY" not in os.environ and "OPENAI_API_KEY" not in os.environ


def test_no_key_means_a_readable_error_not_a_call():
    distill.set_client(None)
    with pytest.raises(ConfigError):
        distill._get_client()
