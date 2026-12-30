"""SYQENZA_LAN=1: opt-in LAN exposure — bind 0.0.0.0, forced APP_TOKEN,
base_url from SYQENZA_PUBLIC_URL. Default (flag unset) stays loopback."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app.config as config_mod
from app import main as main_mod
from app.api.routes import system as system_routes
from app.config import Settings
from app.services.limits import Limits

ROOT = Path(__file__).resolve().parents[2]


def _fresh_settings(monkeypatch, *, lan=None, host=None, public_url=None, token=None):
    """A Settings built from the env the test just arranged."""
    if lan is None:
        monkeypatch.delenv("SYQENZA_LAN", raising=False)
    else:
        monkeypatch.setenv("SYQENZA_LAN", lan)
    if host is None:
        monkeypatch.delenv("APP_HOST", raising=False)
    else:
        monkeypatch.setenv("APP_HOST", host)
    monkeypatch.setenv("SYQENZA_PUBLIC_URL", "" if public_url is None else public_url)
    monkeypatch.setenv("APP_TOKEN", "" if token is None else token)
    monkeypatch.setenv("APP_PORT", "8080")
    return Settings()


# --------------------------------------------------------------------------- #
#  CONFIG: host and base_url
# --------------------------------------------------------------------------- #
def test_default_is_loopback_without_lan(monkeypatch):
    s = _fresh_settings(monkeypatch)
    assert s.lan is False
    assert s.host == "127.0.0.1"
    assert s.base_url == "http://127.0.0.1:8080"
    assert s.share_base_url == "http://127.0.0.1:8080"


def test_lan_binds_all_interfaces_when_app_host_unset(monkeypatch):
    s = _fresh_settings(monkeypatch, lan="1")
    assert s.lan is True
    assert s.host == "0.0.0.0"


def test_lan_respects_an_explicit_app_host(monkeypatch):
    s = _fresh_settings(monkeypatch, lan="1", host="192.168.0.10")
    assert s.host == "192.168.0.10"


def test_lan_flag_parsing(monkeypatch):
    assert _fresh_settings(monkeypatch, lan="1").lan is True
    assert _fresh_settings(monkeypatch, lan="true").lan is True
    assert _fresh_settings(monkeypatch, lan="0").lan is False
    assert _fresh_settings(monkeypatch, lan="").lan is False
    assert _fresh_settings(monkeypatch).lan is False


def test_lan_base_url_prefers_public_url(monkeypatch):
    s = _fresh_settings(monkeypatch, lan="1", public_url="http://192.168.0.10:8080/")
    assert s.base_url == "http://192.168.0.10:8080"
    assert s.share_base_url == "http://192.168.0.10:8080"


def test_lan_without_public_url_does_not_fall_back_to_loopback_and_warns(
        monkeypatch, caplog):
    monkeypatch.setattr(config_mod, "_lan_public_url_warned", False)
    s = _fresh_settings(monkeypatch, lan="1")
    with caplog.at_level(logging.WARNING, logger="syqenza.config"):
        assert s.base_url == "http://0.0.0.0:8080"      # no silent 127.0.0.1
        assert s.base_url == "http://0.0.0.0:8080"      # warned only once
    assert "127.0.0.1" not in s.base_url
    warnings = [r for r in caplog.records if r.name == "syqenza.config"
                and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "SYQENZA_PUBLIC_URL" in warnings[0].getMessage()
    assert s.share_base_url == ""                       # nothing shareable yet


def test_non_lan_exposed_host_still_falls_back_to_loopback(monkeypatch):
    s = _fresh_settings(monkeypatch, host="0.0.0.0")
    assert s.lan is False
    assert s.base_url == "http://127.0.0.1:8080"        # previous behaviour kept


# --------------------------------------------------------------------------- #
#  MAIN: APP_TOKEN is forced when lan is on (same generation path as exposed host)
# --------------------------------------------------------------------------- #
def _run_ensure_auth(monkeypatch, tmp_path, settings, caplog):
    env_path = tmp_path / ".env"
    env_path.write_text("APP_HOST=127.0.0.1\nAPP_TOKEN=\nSYQENZA_LAN=1\n",
                        encoding="utf-8")
    monkeypatch.setattr(main_mod, "settings", settings)
    with caplog.at_level(logging.WARNING, logger="syqenza"):
        main_mod._ensure_auth_for_exposed_host(env_path)
    return env_path


def test_lan_generates_and_logs_a_token_when_app_token_empty(
        monkeypatch, tmp_path, caplog):
    s = _fresh_settings(monkeypatch, lan="1")
    env_path = _run_ensure_auth(monkeypatch, tmp_path, s, caplog)
    assert s.auth_token
    assert f"APP_TOKEN={s.auth_token}" in env_path.read_text(encoding="utf-8")
    assert s.auth_token in caplog.text
    assert "SYQENZA_LAN" in caplog.text


def test_lan_generates_a_token_even_with_explicit_loopback_host(
        monkeypatch, tmp_path, caplog):
    s = _fresh_settings(monkeypatch, lan="1", host="127.0.0.1")
    _run_ensure_auth(monkeypatch, tmp_path, s, caplog)
    assert s.auth_token


def test_loopback_without_lan_stays_token_free(monkeypatch, tmp_path, caplog):
    s = _fresh_settings(monkeypatch)
    env_path = _run_ensure_auth(monkeypatch, tmp_path, s, caplog)
    assert s.auth_token == ""
    assert env_path.read_text(encoding="utf-8").endswith("SYQENZA_LAN=1\n")
    assert "Generated one" not in caplog.text


def test_exposed_host_without_lan_still_generates_a_token(
        monkeypatch, tmp_path, caplog):
    s = _fresh_settings(monkeypatch, host="0.0.0.0")
    _run_ensure_auth(monkeypatch, tmp_path, s, caplog)
    assert s.auth_token


def test_existing_token_is_kept_in_lan_mode(monkeypatch, tmp_path, caplog):
    s = _fresh_settings(monkeypatch, lan="1", token="mine")
    _run_ensure_auth(monkeypatch, tmp_path, s, caplog)
    assert s.auth_token == "mine"


# --------------------------------------------------------------------------- #
#  SYSTEM: the frontend's /api/system payload exposes lan + share_base_url
# --------------------------------------------------------------------------- #
def _stub_system_db(monkeypatch):
    @contextlib.asynccontextmanager
    async def fake_scope():
        yield object()

    async def fake_limits(db):
        return Limits(max_agents=3, max_agents_per_flow=0, max_flows=0)

    async def fake_timeout(db):
        return 30.0

    async def fake_thinking(db):
        return None

    monkeypatch.setattr(system_routes, "session_scope", fake_scope)
    monkeypatch.setattr(system_routes, "get_limits", fake_limits)
    monkeypatch.setattr(system_routes, "get_default_timeout", fake_timeout)
    monkeypatch.setattr(system_routes, "_thinking_max_chars", fake_thinking)


def test_system_info_exposes_lan_and_share_base_url(monkeypatch):
    _stub_system_db(monkeypatch)
    s = _fresh_settings(monkeypatch, lan="1",
                        public_url="http://192.168.0.10:8080")
    monkeypatch.setattr(system_routes, "settings", s)
    info = asyncio.run(system_routes.system_info())
    assert info["lan"] is True
    assert info["share_base_url"] == "http://192.168.0.10:8080"


def test_system_info_lan_without_public_url_shares_nothing(monkeypatch):
    _stub_system_db(monkeypatch)
    s = _fresh_settings(monkeypatch, lan="1")
    monkeypatch.setattr(system_routes, "settings", s)
    info = asyncio.run(system_routes.system_info())
    assert info["lan"] is True
    assert info["share_base_url"] is None


def test_system_info_default_shares_base_url(monkeypatch):
    _stub_system_db(monkeypatch)
    s = _fresh_settings(monkeypatch)
    monkeypatch.setattr(system_routes, "settings", s)
    info = asyncio.run(system_routes.system_info())
    assert info["lan"] is False
    assert info["share_base_url"] == "http://127.0.0.1:8080"


# --------------------------------------------------------------------------- #
#  INIT / ENV_EXAMPLE: the flag is wired into bootstrap and documented
# --------------------------------------------------------------------------- #
def test_init_generates_a_token_for_lan_too():
    text = (ROOT / "init.sh").read_text(encoding="utf-8")
    assert "^SYQENZA_LAN=" in text                     # lan joins the exposed-host check
    assert "secrets.token_urlsafe(24)" in text         # same generation, not duplicated
    subprocess.run(["bash", "-n", str(ROOT / "init.sh")], check=True)


def test_env_example_documents_lan_and_its_public_url_pairing():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "SYQENZA_LAN=0" in text
    lan_block = text[text.index("# LAN mode"):text.index("SYQENZA_PUBLIC_URL=")]
    assert "0.0.0.0" in lan_block and "APP_TOKEN" in lan_block
    assert "SYQENZA_PUBLIC_URL" in lan_block          # the pairing is documented
    assert "SYQENZA_PUBLIC_URL" in text
