"""Repairs for VoiceBM: install the engine app when it is missing."""
from __future__ import annotations

from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult

from . import engine


class InstallEngineFlow(RepairsFlow):
    """Ask for confirmation, then install the engine in the background."""

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> FlowResult:
        if user_input is None:
            return self.async_show_form(
                step_id="confirm",
                description_placeholders={"repository": engine.ENGINE_REPOSITORY},
            )
        # Finishing the flow clears the issue; a failed install raises it again.
        engine.async_start_engine_install(self.hass)
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the flow for a fixable VoiceBM issue."""
    return InstallEngineFlow()
