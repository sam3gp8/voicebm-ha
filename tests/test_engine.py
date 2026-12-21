"""Finding, installing and starting the engine app, against a fake Supervisor."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohasupervisor import SupervisorError, SupervisorNotFoundError
from aiohasupervisor.models import AddonState
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
import pytest

from custom_components.voicebm import engine
from custom_components.voicebm.const import DOMAIN

LOCAL = "local_voicebm"
REPO = engine.ENGINE_SLUG_REPOSITORY


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    """Load custom_components from this repository."""


class FakeSupervisor:
    """Just enough Supervisor state for the calls the integration makes."""

    def __init__(self) -> None:
        self.installed: dict[str, SimpleNamespace] = {}
        self.repository_added = False
        self.addons = SimpleNamespace(
            list=AsyncMock(side_effect=lambda: list(self.installed.values())),
            addon_info=AsyncMock(side_effect=lambda slug: self.installed[slug]),
            set_addon_options=AsyncMock(side_effect=self._set_options),
            start_addon=AsyncMock(side_effect=self._start),
        )
        self.store = SimpleNamespace(
            addon_info=AsyncMock(side_effect=self._store_info),
            add_repository=AsyncMock(side_effect=self._add_repository),
            install_addon=AsyncMock(side_effect=self.install),
        )

    def install(self, slug, state=AddonState.STOPPED, mode="integration"):
        self.installed[slug] = SimpleNamespace(
            slug=slug,
            state=state,
            options={"stt": {"mode": mode}, "log_level": "info"},
            available=True,
            hostname=slug.replace("_", "-"),
            update_available=False,
            version="3.11.0",
        )

    def _store_info(self, slug):
        if slug not in self.installed and not self.repository_added:
            raise SupervisorNotFoundError("not in store")
        return SimpleNamespace(
            installed=slug in self.installed, available=True, to_dict=dict
        )

    def _add_repository(self, options):
        assert options.repository == engine.ENGINE_REPOSITORY
        self.repository_added = True

    def _set_options(self, slug, options):
        self.installed[slug].options = options.config

    def _start(self, slug):
        self.installed[slug].state = AddonState.STARTED


@pytest.fixture
def supervisor(hass):
    fake = FakeSupervisor()
    hass.config.components.add("hassio")
    with (
        patch(
            "homeassistant.components.hassio.handler.get_supervisor_client",
            return_value=fake,
        ),
        patch(
            "homeassistant.components.hassio.addon_manager.get_supervisor_client",
            return_value=fake,
        ),
    ):
        yield fake


def _issue(hass):
    return ir.async_get(hass).async_get_issue(DOMAIN, engine.ISSUE_ENGINE_MISSING)


def test_repository_slug_matches_supervisor_hash():
    digest = hashlib.sha1(engine.ENGINE_REPOSITORY.lower().encode()).hexdigest()[:8]
    assert REPO == f"{digest}_voicebm"


@pytest.mark.parametrize("slug", [LOCAL, REPO, "0123abcd_voicebm"])
async def test_installed_engine_is_configured_and_started(hass, supervisor, slug):
    supervisor.install("core_whisper")
    supervisor.install(slug, mode="internal")
    await engine.async_ensure_engine(hass)
    app = supervisor.installed[slug]
    assert app.state == AddonState.STARTED
    assert app.options == {"stt": {"mode": "integration"}, "log_level": "info"}
    assert _issue(hass) is None


async def test_running_copy_wins_when_two_are_installed(hass, supervisor):
    supervisor.install(REPO)
    supervisor.install(LOCAL, state=AddonState.STARTED)
    await engine.async_ensure_engine(hass)
    supervisor.addons.start_addon.assert_not_called()


async def test_missing_engine_raises_fixable_issue_without_installing(hass, supervisor):
    supervisor.install("a0d7b954_notvoicebm")
    await engine.async_ensure_engine(hass)
    assert _issue(hass).is_fixable
    supervisor.store.install_addon.assert_not_called()


async def test_supervisor_error_does_not_claim_engine_is_missing(hass, supervisor):
    supervisor.addons.list.side_effect = SupervisorError("down")
    await engine.async_ensure_engine(hass)
    assert _issue(hass) is None
    assert not await engine.async_engine_missing(hass)


async def test_no_supervisor(hass):
    await engine.async_ensure_engine(hass)
    assert _issue(hass) is None
    assert not await engine.async_engine_missing(hass)


@pytest.fixture
def whisper(hass):
    """A Whisper to transcribe with, and VoiceBM's dependencies already loaded."""
    er.async_get(hass).async_get_or_create("stt", "wyoming", "whisper")
    manifest = Path(engine.__file__).with_name("manifest.json")
    for dependency in json.loads(manifest.read_text())["dependencies"]:
        hass.config.components.add(dependency)
    with patch("homeassistant.config_entries.ConfigEntries.async_setup"):
        yield


async def _run_repair(hass):
    hass.config.components.add(DOMAIN)
    assert await async_setup_component(hass, "repairs", {})
    await hass.async_block_till_done()
    manager = repairs_flow_manager(hass)
    result = await manager.async_init(
        DOMAIN, data={"issue_id": engine.ISSUE_ENGINE_MISSING}
    )
    assert result["type"] is FlowResultType.FORM
    result = await manager.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_repair_installs_and_starts(hass, supervisor):
    await engine.async_ensure_engine(hass)
    await _run_repair(hass)
    assert supervisor.repository_added
    assert supervisor.installed[REPO].state == AddonState.STARTED
    assert _issue(hass) is None


async def test_failed_install_brings_the_issue_back(hass, supervisor):
    await engine.async_ensure_engine(hass)
    supervisor.store.install_addon.side_effect = SupervisorError("build failed")
    await _run_repair(hass)
    assert _issue(hass) is not None
    assert engine.DATA_ENGINE_INSTALLING not in hass.data  # can be retried


@pytest.mark.parametrize("install", [True, False])
async def test_setup_offers_install(hass, supervisor, whisper, install):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["step_id"] == "engine"
    supervisor.store.install_addon.assert_not_called()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"install_engine": install}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"backend_stt_entity": "stt.wyoming_whisper"}
    assert (REPO in supervisor.installed) is install


async def test_setup_skips_the_step_when_engine_is_installed(
    hass, supervisor, whisper
):
    supervisor.install(LOCAL)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
