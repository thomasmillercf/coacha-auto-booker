from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import Member
from .coordinator import CoachaConfigEntry, CoachaCoordinator
from .entity import CoachaEntity, CoachaMemberEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: CoachaConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [AutoBookSwitch(coordinator), *(MemberAutoBookSwitch(coordinator, member) for member in coordinator.members)]
    )


class AutoBookSwitch(CoachaEntity, SwitchEntity):
    def __init__(self, coordinator: CoachaCoordinator) -> None:
        super().__init__(coordinator, "auto_book")

    @property
    def is_on(self) -> bool:
        return self.coordinator.auto_book_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_auto_book(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_auto_book(False)
        self.async_write_ha_state()


class MemberAutoBookSwitch(CoachaMemberEntity, SwitchEntity):
    def __init__(self, coordinator: CoachaCoordinator, member: Member) -> None:
        super().__init__(coordinator, member, "member_auto_book")

    @property
    def is_on(self) -> bool:
        return self._member.user_id not in self.coordinator.paused_user_ids

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_member_auto_book(self._member.user_id, True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_member_auto_book(self._member.user_id, False)
        self.async_write_ha_state()
