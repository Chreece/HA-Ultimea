"""Aura A30 (U2501, V49) hardware-tested contract."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types

ROOT = Path(__file__).parents[1]
INTEGRATION = ROOT / "custom_components" / "ultimea"
PACKAGE = "_aura_a30_contract"


def _load_module(name: str):
    full_name = f"{PACKAGE}.{name}"
    if full_name in sys.modules:
        return sys.modules[full_name]
    if PACKAGE not in sys.modules:
        package = types.ModuleType(PACKAGE)
        package.__path__ = [str(INTEGRATION)]
        sys.modules[PACKAGE] = package
    spec = importlib.util.spec_from_file_location(full_name, INTEGRATION / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = module
    spec.loader.exec_module(module)
    return module


const = _load_module("const")
profiles = _load_module("profiles")


def test_a30_maps_to_its_own_profile() -> None:
    profile = profiles.profile_for_model("Aura A30")
    assert profile.key == "aura_a30"
    assert profile.verified
    assert profile.power_on_supported


def test_a30_only_exposes_tested_features() -> None:
    profile = profiles.A30_PROFILE
    assert set(profile.verified_features) == {
        const.Feature.POWER, const.Feature.MUTE, const.Feature.VOLUME,
        const.Feature.SOURCE, const.Feature.SOUND_MODE,
    }
    assert set(profile.source_control_values) == {const.Source.OPTICAL, const.Source.BLUETOOTH}
    assert set(profile.sound_mode_values) == {const.SoundMode.MOVIE, const.SoundMode.MUSIC}
    assert not profile.style_presets


def test_a30_nickname_resolves_from_advertisement() -> None:
    assert profiles.resolve_reported_model(
        "Living Room Soundbar", "Aura A30 BLE", const.TRANSPORT_COMMON, 1
    ) == "Aura A30"
    # A nickname alone, or another transport, is never promoted.
    assert profiles.resolve_reported_model(
        "Living Room Soundbar", None, const.TRANSPORT_COMMON, 1
    ) == "Living Room Soundbar"
    assert profiles.resolve_reported_model(
        "Living Room Soundbar", "Aura A30 BLE", const.TRANSPORT_CUSTOM, 1
    ) == "Living Room Soundbar"


def test_d50_nickname_resolution_unchanged() -> None:
    assert profiles.resolve_reported_model(
        "My Bar", "Poseidon D50 BLE", const.TRANSPORT_COMMON, 1
    ) == "Poseidon D50"


def test_a30_nickname_resolves_from_serial_prefix() -> None:
    # While connected the advertisement carries only the address.
    assert profiles.resolve_reported_model(
        "Living Room Soundbar", "D3:B1:EE:F5:42:01", const.TRANSPORT_COMMON, 1, "U2501ABC123"
    ) == "Aura A30"
    assert profiles.resolve_reported_model(
        "Living Room Soundbar", None, const.TRANSPORT_CUSTOM, 1, "U2501ABC123"
    ) == "Living Room Soundbar"
    assert profiles.resolve_reported_model(
        "Living Room Soundbar", None, const.TRANSPORT_COMMON, 1, "U9999ABC123"
    ) == "Living Room Soundbar"
