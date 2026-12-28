from runpy import run_module

from tests.unit.test_proxy_settings import required_env


def test_api_kit_error_logs_reach_the_console_without_debug(required_env):
    required_env.setenv("TRUSTED_PROXY_COUNT", "0")
    required_env.setenv("GROW_ENVIRONMENT", "local")

    loaded = run_module("grow.settings")

    assert loaded["LOGGING"]["loggers"]["the_music_tree_api_kit"]["handlers"] == ["console"]
    assert "filters" not in loaded["LOGGING"]["handlers"]["console"]
