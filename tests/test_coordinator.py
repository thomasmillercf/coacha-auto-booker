from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events, async_mock_service

from custom_components.coacha.api import Booking, ClassAvailability, Member, OutstandingPayments, Session
from custom_components.coacha.const import DOMAIN

ALEX = Member(user_id=1000001, name="Alex Skier")
SAM = Member(user_id=1000002, name="Sam Skier")
WANTED_TYPES = ["BOOK THIS FIRST if on WGCSRC ERSA members list!", "MEMBERS"]
FRIDAY_ERSA = Session(
    class_id=6872335,
    class_type_id=334825,
    title="BOOK THIS FIRST if on WGCSRC ERSA members list! (2nd Oct 2026)",
    start=datetime(2026, 10, 2, 19),
    end=datetime(2026, 10, 2, 21),
    bookable=True,
)
FRIDAY_MEMBERS = Session(
    class_id=6872334,
    class_type_id=334824,
    title="MEMBERS (2nd Oct 2026)",
    start=datetime(2026, 10, 2, 19),
    end=datetime(2026, 10, 2, 21),
    bookable=True,
)


def build_booking(class_id: int, paid: bool = True) -> Booking:
    return Booking(
        class_id=class_id,
        user_id=ALEX.user_id,
        user_name=ALEX.name,
        class_name=FRIDAY_MEMBERS.title,
        start=FRIDAY_MEMBERS.start,
        paid=paid,
        on_waiting_list=False,
        payment_request_code=None,
    )


def build_client(bookings: list[list[Booking]], full_class_ids: frozenset[int] = frozenset()) -> MagicMock:
    client = MagicMock()
    client.async_get_sessions = AsyncMock(return_value=[FRIDAY_MEMBERS, FRIDAY_ERSA])
    client.async_get_bookings = AsyncMock(side_effect=bookings)
    client.async_get_waiting_list_class_type_ids = AsyncMock(
        return_value={FRIDAY_MEMBERS.class_type_id, FRIDAY_ERSA.class_type_id}
    )
    client.async_get_class_availability = AsyncMock(
        side_effect=lambda class_type_id, user_id: [
            ClassAvailability(class_id=session.class_id, bookable=True, full=session.class_id in full_class_ids)
            for session in (FRIDAY_MEMBERS, FRIDAY_ERSA)
            if session.class_type_id == class_type_id
        ]
    )
    client.async_get_payment_method = AsyncMock(return_value=1)
    client.async_book = AsyncMock(return_value="pay-me")
    client.async_join_waiting_list = AsyncMock()
    client.async_cancel = AsyncMock()
    client.async_get_outstanding_payments = AsyncMock(
        return_value=OutstandingPayments(amount=30.0, request_codes=("R4FTD1494774", "YEXBY1494775"))
    )
    return client


async def set_up(hass: HomeAssistant, client: MagicMock, members: tuple[Member, ...] = (ALEX,)) -> MockConfigEntry:
    await hass.config.async_set_time_zone("Europe/London")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"login_url": "https://my.coacha.app/login/X", "email": "me@example.com", "password": "secret"},
        options={
            "session_types": {str(member.user_id): WANTED_TYPES for member in members},
            "weekdays": ["friday"],
            "waiting_list": True,
            "scan_interval": 300,
            "notify_service": "notify.mobile_app_phone",
        },
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.coacha.async_connect_members",
        AsyncMock(return_value=({member.user_id: client for member in members}, list(members))),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def restart(hass: HomeAssistant, entry: MockConfigEntry, client: MagicMock) -> None:
    members = entry.runtime_data.members
    with patch(
        "custom_components.coacha.async_connect_members",
        AsyncMock(return_value=({member.user_id: client for member in members}, members)),
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()


async def switch(hass: HomeAssistant, service: str, entity_id: str) -> None:
    await hass.services.async_call("switch", service, {"entity_id": entity_id}, blocking=True)
    await hass.async_block_till_done()


@pytest.fixture
def phone_notifications(hass: HomeAssistant):
    return async_mock_service(hass, "notify", "mobile_app_phone")


class TestCoachaCoordinator:
    async def test_books_only_the_ersa_session_and_sends_the_payment_link(self, hass, phone_notifications):
        client = build_client([[], [build_booking(FRIDAY_ERSA.class_id, paid=False)]])

        await set_up(hass, client)

        client.async_book.assert_awaited_once_with(ALEX.user_id, FRIDAY_ERSA.class_id, 1)
        assert phone_notifications[0].data["data"]["url"] == "https://my.coacha.app/member_payment?rc=pay-me"
        assert hass.states.get("sensor.coacha_alex_unpaid_bookings").state == "1"

    async def test_books_members_when_ersa_is_full(self, hass, phone_notifications):
        client = build_client([[], []], full_class_ids=frozenset({FRIDAY_ERSA.class_id}))

        await set_up(hass, client)

        client.async_book.assert_awaited_once_with(ALEX.user_id, FRIDAY_MEMBERS.class_id, 1)
        client.async_join_waiting_list.assert_not_awaited()

    async def test_joins_the_ersa_waiting_list_when_both_are_full(self, hass, phone_notifications):
        client = build_client([[], []], full_class_ids=frozenset({FRIDAY_ERSA.class_id, FRIDAY_MEMBERS.class_id}))

        await set_up(hass, client)

        client.async_join_waiting_list.assert_awaited_once_with(ALEX.user_id, FRIDAY_ERSA.class_id)
        client.async_book.assert_not_awaited()

    async def test_never_rebooks_a_cancelled_session(self, hass, phone_notifications):
        client = build_client([[build_booking(FRIDAY_MEMBERS.class_id)], []])
        entry = await set_up(hass, client)

        await entry.runtime_data.async_refresh()

        client.async_book.assert_not_awaited()

    async def test_does_not_book_when_auto_book_is_off(self, hass, phone_notifications):
        client = build_client([[], [], []])
        entry = await set_up(hass, client)
        client.async_book.reset_mock()

        await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.coacha_auto_book"}, blocking=True)
        await entry.runtime_data.async_refresh()

        client.async_book.assert_not_awaited()

    async def test_does_not_book_after_a_restart_when_auto_book_was_off(self, hass, phone_notifications):
        client = build_client([[]] * 6)
        client.async_get_sessions = AsyncMock(return_value=[])
        entry = await set_up(hass, client)
        await switch(hass, "turn_off", "switch.coacha_auto_book")
        client.async_get_sessions = AsyncMock(return_value=[FRIDAY_MEMBERS, FRIDAY_ERSA])

        await restart(hass, entry, client)

        client.async_book.assert_not_awaited()
        assert hass.states.get("switch.coacha_auto_book").state == "off"

    async def test_books_only_for_members_switched_on(self, hass, phone_notifications):
        client = build_client([[]] * 6)
        client.async_get_sessions = AsyncMock(return_value=[])
        entry = await set_up(hass, client, (ALEX, SAM))
        await switch(hass, "turn_off", "switch.coacha_alex_auto_book")
        client.async_get_sessions = AsyncMock(return_value=[FRIDAY_MEMBERS, FRIDAY_ERSA])

        await entry.runtime_data.async_refresh()

        client.async_book.assert_awaited_once_with(SAM.user_id, FRIDAY_ERSA.class_id, 1)
        assert hass.states.get("switch.coacha_alex_auto_book").state == "off"
        assert hass.states.get("switch.coacha_sam_auto_book").state == "on"

    async def test_keeps_a_member_switched_off_after_a_restart(self, hass, phone_notifications):
        client = build_client([[]] * 6)
        client.async_get_sessions = AsyncMock(return_value=[])
        entry = await set_up(hass, client, (ALEX, SAM))
        await switch(hass, "turn_off", "switch.coacha_alex_auto_book")
        client.async_get_sessions = AsyncMock(return_value=[FRIDAY_MEMBERS, FRIDAY_ERSA])

        await restart(hass, entry, client)

        client.async_book.assert_awaited_once_with(SAM.user_id, FRIDAY_ERSA.class_id, 1)
        assert hass.states.get("switch.coacha_alex_auto_book").state == "off"

    async def test_books_for_a_member_switched_back_on(self, hass, phone_notifications):
        client = build_client([[]] * 8)
        client.async_get_sessions = AsyncMock(return_value=[])
        entry = await set_up(hass, client)
        await switch(hass, "turn_off", "switch.coacha_alex_auto_book")
        client.async_get_sessions = AsyncMock(return_value=[FRIDAY_MEMBERS, FRIDAY_ERSA])

        await entry.runtime_data.async_refresh()
        client.async_book.assert_not_awaited()

        await switch(hass, "turn_on", "switch.coacha_alex_auto_book")
        await entry.runtime_data.async_refresh()

        client.async_book.assert_any_await(ALEX.user_id, FRIDAY_ERSA.class_id, 1)

    async def test_slows_to_ten_minute_checks_once_friday_is_booked(self, hass, phone_notifications, freezer):
        freezer.move_to("2026-09-28 09:00:00+01:00")
        booked = [build_booking(FRIDAY_ERSA.class_id)]
        client = build_client([booked, booked])

        entry = await set_up(hass, client)

        assert entry.runtime_data.update_interval == timedelta(minutes=10)
        client.async_book.assert_not_awaited()

    async def test_checks_every_five_minutes_while_waiting_for_a_place(self, hass, phone_notifications, freezer):
        freezer.move_to("2026-09-28 09:00:00+01:00")
        client = build_client([[], []], full_class_ids=frozenset({FRIDAY_ERSA.class_id, FRIDAY_MEMBERS.class_id}))
        client.async_get_waiting_list_class_type_ids = AsyncMock(return_value=set())

        entry = await set_up(hass, client)

        assert entry.runtime_data.update_interval == timedelta(minutes=5)

    async def test_announces_a_session_that_opens_after_setup(self, hass, phone_notifications):
        booked = [build_booking(FRIDAY_ERSA.class_id)]
        client = build_client([booked, booked])
        client.async_get_sessions = AsyncMock(side_effect=[[], [FRIDAY_MEMBERS, FRIDAY_ERSA]])
        entry = await set_up(hass, client)
        available = async_capture_events(hass, "coacha_session_available")

        await entry.runtime_data.async_refresh()

        assert [event.data["class_id"] for event in available] == [FRIDAY_MEMBERS.class_id, FRIDAY_ERSA.class_id]

    async def test_does_not_announce_sessions_already_open_at_setup(self, hass, phone_notifications):
        booked = [build_booking(FRIDAY_ERSA.class_id)]
        client = build_client([booked, booked])
        available = async_capture_events(hass, "coacha_session_available")
        entry = await set_up(hass, client)

        await entry.runtime_data.async_refresh()

        assert available == []

    async def test_lists_upcoming_bookings_that_can_be_cancelled(self, hass, phone_notifications, freezer):
        freezer.move_to("2026-09-28 09:00:00+01:00")
        booked = [build_booking(FRIDAY_ERSA.class_id), replace(build_booking(9999), can_cancel=False)]
        await set_up(hass, build_client([booked]))

        select = hass.states.get("select.coacha_alex_booking_to_cancel")

        assert select.attributes["options"] == ["Fri 2 Oct 19:00 MEMBERS"]
        assert select.state == "unknown"

    async def test_cancels_the_selected_booking_and_never_rebooks_it(self, hass, phone_notifications, freezer):
        freezer.move_to("2026-09-28 09:00:00+01:00")
        booked = [build_booking(FRIDAY_ERSA.class_id)]
        client = build_client([booked, []])
        await set_up(hass, client)

        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": "select.coacha_alex_booking_to_cancel", "option": "Fri 2 Oct 19:00 MEMBERS"},
            blocking=True,
        )
        await hass.services.async_call(
            "button", "press", {"entity_id": "button.coacha_alex_cancel_booking"}, blocking=True
        )
        await hass.async_block_till_done()

        client.async_cancel.assert_awaited_once_with(ALEX.user_id, FRIDAY_ERSA.class_id)
        client.async_book.assert_not_awaited()
        assert phone_notifications[-1].data["title"] == "Cancelled Alex Skier on Coacha"
        assert hass.states.get("select.coacha_alex_booking_to_cancel").attributes["options"] == []

    async def test_refuses_to_cancel_without_a_selection(self, hass, phone_notifications, freezer):
        freezer.move_to("2026-09-28 09:00:00+01:00")
        client = build_client([[build_booking(FRIDAY_ERSA.class_id)]])
        await set_up(hass, client)

        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                "button", "press", {"entity_id": "button.coacha_alex_cancel_booking"}, blocking=True
            )

        client.async_cancel.assert_not_awaited()

    async def test_shows_the_outstanding_total_with_a_pay_all_link(self, hass, phone_notifications, freezer):
        freezer.move_to("2026-09-28 09:00:00+01:00")
        await set_up(hass, build_client([[build_booking(FRIDAY_ERSA.class_id)]]))

        outstanding = hass.states.get("sensor.coacha_outstanding_payments")

        assert float(outstanding.state) == 30.0
        assert outstanding.attributes["count"] == 2
        assert (
            outstanding.attributes["pay_all_url"] == "https://my.coacha.app/member_payment?rc=R4FTD1494774,YEXBY1494775"
        )

    async def test_announces_one_pay_all_link_after_booking(self, hass, phone_notifications):
        client = build_client([[], [build_booking(FRIDAY_ERSA.class_id, paid=False)]])
        payment_due = async_capture_events(hass, "coacha_payment_due")

        await set_up(hass, client)

        assert len(payment_due) == 1
        assert payment_due[0].data["amount_formatted"] == "£30.00"
        assert payment_due[0].data["booked"] == [
            "Alex Skier: BOOK THIS FIRST if on WGCSRC ERSA members list! Fri 2 Oct 19:00"
        ]
        assert payment_due[0].data["pay_all_url"].endswith("rc=R4FTD1494774,YEXBY1494775")

    async def test_does_not_announce_payment_when_nothing_was_booked(self, hass, phone_notifications):
        payment_due = async_capture_events(hass, "coacha_payment_due")

        await set_up(hass, build_client([[build_booking(FRIDAY_ERSA.class_id)]]))

        assert payment_due == []
