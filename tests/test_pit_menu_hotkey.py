"""Hotkey pit_menu_set_refill: LMU pit menu refill set to the absolute refill of the Fuel or Virtual Energy
calculator (amount in the tank after the stop, whatever the widget shows), rounded up"""

import json
from types import SimpleNamespace

import pytest

from neopedal import game_rest, overlay_messages, race_live_data
from neopedal.api_control import api
from neopedal.const_api import API_LMU_NAME, API_LMULEGACY_NAME
from neopedal.hotkey import command
from neopedal.module_info import minfo
from neopedal.race_live_data import PMC_FUEL, PMC_VIRTUAL_ENERGY


def entry(pmc: int, name: str, texts: list[str], current: int = 0) -> dict:
    return {"PMC Value": pmc, "name": name, "currentSetting": current, "settings": [{"text": t} for t in texts],
            "default": 0}


FUEL_MENU = [entry(PMC_FUEL, "FUEL:", [f"{tenth / 10:.1f}L" for tenth in range(1001)], 300)]  # 0.1 L steps
ENERGY_MENU = [
    entry(PMC_VIRTUAL_ENERGY, "VIRTUAL ENERGY:", [f"{percent}%" for percent in range(101)], 40),
    entry(PMC_FUEL, "FUEL RATIO:", ["0.90", "0.95", "1.00"], 1),
]


class FakeGame:
    def __init__(self, menu, answered=True, accept=True):
        self.menu, self.answered, self.accept, self.sent = menu, answered, accept, []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def get(self, resource):
        return self.menu

    def send(self, method, resource, body=None):
        self.sent.append((method, resource, json.loads(body)))
        return self.accept


class SyncThread:
    """Thread running its target on start (no wait in tests)"""

    def __init__(self, target, args=(), **kwargs):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


@pytest.fixture
def lmu(monkeypatch):
    """LMU session, fuel module values set by each test, messages &amp; game recorded"""
    posted = []
    monkeypatch.setattr(api, "_api", SimpleNamespace(NAME=API_LMU_NAME))
    monkeypatch.setattr(api, "read", SimpleNamespace(state=SimpleNamespace(active=lambda: True)))
    monkeypatch.setattr(overlay_messages, "post", lambda title, detail, level="info": posted.append(
        (title, detail, level)))
    monkeypatch.setattr(command, "threading", SimpleNamespace(Thread=SyncThread))
    for name in ("neededAbsolute", "neededRelative"):
        monkeypatch.setattr(minfo.fuel, name, 0.0)
        monkeypatch.setattr(minfo.energy, name, 0.0)
    monkeypatch.setattr(minfo.energy, "available", False)
    games = []

    def connect(menu, **kwargs):
        game = FakeGame(menu, **kwargs)
        games.append(game)
        monkeypatch.setattr(game_rest, "GameConnection", lambda: game)
        return game

    return SimpleNamespace(posted=posted, connect=connect, games=games)


def written(game) -> tuple[str, str]:
    """Name &amp; setting text of the entry sent"""
    sent = game.sent[0][2][0]
    return sent["name"], sent["settings"][sent["currentSetting"]]["text"]


def test_fuel_car_absolute_refill_rounded_up(lmu):
    game = lmu.connect(FUEL_MENU)
    minfo.fuel.neededAbsolute = 78.8
    minfo.fuel.neededRelative = 20.0  # widget showing relative refill: absolute value still used
    command.hotkey_pit_menu_set_refill()
    assert written(game) == ("FUEL:", "79.0L")
    assert lmu.posted == [("Pit menu", "79.0L", "info")]


def test_whole_amount_not_rounded_further(lmu):
    game = lmu.connect(FUEL_MENU)
    minfo.fuel.neededAbsolute = 79.0000000001  # float noise of a whole amount
    command.hotkey_pit_menu_set_refill()
    assert written(game) == ("FUEL:", "79.0L")


def test_energy_car_sets_virtual_energy(lmu):
    game = lmu.connect(ENERGY_MENU)
    minfo.fuel.neededAbsolute = 70.0
    minfo.energy.available = True
    minfo.energy.neededAbsolute = 61.2
    command.hotkey_pit_menu_set_refill()
    assert written(game) == ("VIRTUAL ENERGY:", "62%")  # fuel ratio left as it is
    assert len(game.sent) == 1


def test_legacy_api_allowed(lmu, monkeypatch):
    monkeypatch.setattr(api, "_api", SimpleNamespace(NAME=API_LMULEGACY_NAME))
    game = lmu.connect(FUEL_MENU)
    minfo.fuel.neededAbsolute = 50.2
    command.hotkey_pit_menu_set_refill()
    assert written(game) == ("FUEL:", "51.0L")


@pytest.mark.parametrize("name, active", [("rFactor 2", True), (API_LMU_NAME, False)])
def test_not_lmu_session_nothing_written(lmu, monkeypatch, name, active):
    monkeypatch.setattr(api, "_api", SimpleNamespace(NAME=name))
    monkeypatch.setattr(api, "read", SimpleNamespace(state=SimpleNamespace(active=lambda: active)))
    game = lmu.connect(FUEL_MENU)
    minfo.fuel.neededAbsolute = 50.0
    command.hotkey_pit_menu_set_refill()
    assert not game.sent
    assert lmu.posted and lmu.posted[0][2] == "warning"


@pytest.mark.parametrize("menu, kwargs, needed", [
    (FUEL_MENU, {"accept": False}, 50.0),  # refused
    ("Invalid state", {}, 50.0),  # no pit menu
    (FUEL_MENU, {}, 0.0),  # no estimate yet
    (None, {"answered": False}, 50.0),  # game not answering
])
def test_failures_warn(lmu, menu, kwargs, needed):
    lmu.connect(menu, **kwargs)
    minfo.fuel.neededAbsolute = needed
    command.hotkey_pit_menu_set_refill()
    assert len(lmu.posted) == 1 and lmu.posted[0][2] == "warning"
    assert not command._pit_menu_busy.locked()  # next press can write again


def test_press_during_write_skipped(lmu, monkeypatch):
    calls = []
    monkeypatch.setattr(race_live_data, "write_pit_menu", lambda *args: calls.append(args) or ("missing", None))
    minfo.fuel.neededAbsolute = 50.0
    assert command._pit_menu_busy.acquire(blocking=False)  # write under way
    try:
        command.hotkey_pit_menu_set_refill()
    finally:
        command._pit_menu_busy.release()
    assert not calls
    command.hotkey_pit_menu_set_refill()
    assert calls == [(50, 0)]


def test_remote_control_needs_token():
    from neopedal.command_server import token_required

    assert token_required("pit_menu_set_refill")
