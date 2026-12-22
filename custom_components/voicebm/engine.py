"""Find, install, configure and start the VoiceBM engine app.

The engine runs as a Home Assistant app (formerly called an add-on) and this
integration manages it, the same companion pattern Z-Wave JS and Matter use.

  * Looking after an installed engine is best-effort: it runs as a background
    task after setup, never blocks or fails the config entry, and only acts
    under the Supervisor.
  * Installing the engine only ever happens after the user confirms it, either
    during setup (config flow) or from the Repairs issue.
"""
from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.hassio import is_hassio

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

ENGINE_REPOSITORY = "https://github.com/sam3gp8/voicebm-ha"
ENGINE_NAME = "VoiceBM engine"

# The Supervisor names an app "<repository>_<slug>". <repository> is "local" for
# a folder copied into /addons, and otherwise the first 8 hex digits of
# sha1(lowercased repository URL). The slug itself is set in the engine's
# config.yaml.
ENGINE_SLUG = "voicebm"
ENGINE_SLUG_REPOSITORY = f"2d2993a0_{ENGINE_SLUG}"  # from ENGINE_REPOSITORY

ISSUE_ENGINE_MISSING = "engine_addon_missing"
DATA_ENGINE_INSTALLING = f"{DOMAIN}_engine_installing"


def _is_engine(slug: str) -> bool:
    """Match the engine from any repository (a fork or URL variant changes the hash)."""
    return slug.partition("_")[2] == ENGINE_SLUG


async def async_find_engine(hass: HomeAssistant) -> str | None:
    """Return the full slug of the installed engine, or None.

    Raises SupervisorError when the Supervisor can't be asked.
    """
    from aiohasupervisor.models import AddonState
    from homeassistant.components.hassio.handler import get_supervisor_client

    engines = [
        app
        for app in await get_supervisor_client(hass).addons.list()
        if _is_engine(app.slug)
    ]
    if not engines:
        return None
    # With more than one copy installed, manage the one already in use rather
    # than starting a second engine next to it.
    engines.sort(
        key=lambda app: (
            app.state != AddonState.STARTED,
            app.slug != ENGINE_SLUG_REPOSITORY,
        )
    )
    return engines[0].slug


async def async_engine_missing(hass: HomeAssistant) -> bool:
    """Return True only if the engine can be installed here and isn't."""
    if not is_hassio(hass):
        return False
    try:
        return await async_find_engine(hass) is None
    except Exception as err:  # noqa: BLE001 — never block setup on this
        _LOGGER.debug("Could not look for the VoiceBM engine: %s", err)
        return False


@callback
def async_start_engine_install(hass: HomeAssistant) -> None:
    """Install, configure and start the engine in the background.

    Call this only after the user agreed to the install.
    """
    if hass.data.get(DATA_ENGINE_INSTALLING):
        return
    hass.data[DATA_ENGINE_INSTALLING] = True
    # Tied to hass, not to the config entry: the image can take several minutes
    # to build, and reloading the entry must not cancel that.
    # Not started eagerly: the Repairs flow deletes the issue as it finishes, and
    # an install that failed at once would have its new issue deleted with it.
    hass.async_create_background_task(
        _async_install_engine(hass), name="voicebm_engine_install", eager_start=False
    )


async def _async_install_engine(hass: HomeAssistant) -> None:
    try:
        from aiohasupervisor import SupervisorNotFoundError
        from aiohasupervisor.models import StoreAddRepository
        from homeassistant.components.hassio.handler import get_supervisor_client

        if await async_find_engine(hass) is None:
            store = get_supervisor_client(hass).store
            try:
                await store.addon_info(ENGINE_SLUG_REPOSITORY)
            except SupervisorNotFoundError:
                _LOGGER.info("Adding %s to the app store", ENGINE_REPOSITORY)
                await store.add_repository(
                    StoreAddRepository(repository=ENGINE_REPOSITORY)
                )
            _LOGGER.info("Installing the VoiceBM engine; this can take several minutes")
            await store.install_addon(ENGINE_SLUG_REPOSITORY)
            _LOGGER.info("VoiceBM engine installed")
    except Exception as err:  # noqa: BLE001 — reported through Repairs
        _LOGGER.error("Could not install the VoiceBM engine: %s", err)
    finally:
        hass.data.pop(DATA_ENGINE_INSTALLING, None)

    # Configures and starts it, or raises the Repairs issue if it isn't there.
    await async_ensure_engine(hass)


async def async_ensure_engine(hass: HomeAssistant) -> None:
    """Configure and start the installed engine. Never raises."""
    if not is_hassio(hass):
        _LOGGER.debug("Not a Supervisor install; skipping engine management")
        return
    if hass.data.get(DATA_ENGINE_INSTALLING):
        return  # the install task calls this again when it finishes

    try:
        from homeassistant.components.hassio.addon_manager import (
            AddonManager,
            AddonState,
        )

        slug = await async_find_engine(hass)
        if slug is None:
            _LOGGER.warning(
                "The VoiceBM engine app is not installed, so speakers will not be "
                "identified. Open Settings > System > Repairs to install it."
            )
            ir.async_create_issue(
                hass,
                DOMAIN,
                ISSUE_ENGINE_MISSING,
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_ENGINE_MISSING,
                learn_more_url=f"{ENGINE_REPOSITORY}#2-the-engine-app",
            )
            return

        # Engine exists — clear any stale "missing" issue.
        ir.async_delete_issue(hass, DOMAIN, ISSUE_ENGINE_MISSING)

        manager = AddonManager(hass, _LOGGER, ENGINE_NAME, slug)
        info = await manager.async_get_addon_info()

        # Ensure stt.mode = integration (merge into existing options).
        opts = dict(info.options or {})
        stt_opts = dict(opts.get("stt") or {})
        needs_mode = stt_opts.get("mode") != "integration"
        if needs_mode:
            _LOGGER.info(
                "Setting VoiceBM engine stt.mode=integration (was %r)",
                stt_opts.get("mode"),
            )
            stt_opts["mode"] = "integration"
            opts["stt"] = stt_opts
            await manager.async_set_addon_options(opts)

        if info.state != AddonState.RUNNING:
            _LOGGER.info("Starting the VoiceBM engine app")
            await manager.async_start_addon()
        elif needs_mode:
            # The engine is already running and we just set stt.mode=integration
            # above. Deliberately do NOT restart it: the identity service runs
            # regardless of stt.mode, so identity keeps working, and restarting a
            # running engine out from under the user mid-session interrupts the
            # Speakers panel's engine round-trips (a Samples/enroll click during
            # the ~30-60s restart window times out). The option change takes
            # effect on the engine's next natural restart.
            _LOGGER.info(
                "Set VoiceBM engine stt.mode=integration; it applies on the "
                "engine's next restart (not restarting the running engine)."
            )

    except Exception as err:  # noqa: BLE001 — best-effort by design
        _LOGGER.warning(
            "Could not verify/configure the VoiceBM engine app (continuing; "
            "transcription is unaffected): %s",
            err,
        )
