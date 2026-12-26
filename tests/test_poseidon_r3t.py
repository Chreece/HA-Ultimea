"""Issue #72. V35 diagnostic values and simulated traffic, no captured writes."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_style import code, device_with_peer

REPORT = json.loads(
    (Path(__file__).parent / "fixtures/poseidon_r3t_v35_diagnostic.json").read_text()
)
MODEL = REPORT["model"]


def r3t(code):
    dev, peer = device_with_peer(code, model=MODEL, mode=3)
    dev.identity.firmware = REPORT["firmware"]
    dev.restore_capabilities(
        features=REPORT["readable_features"],
        raw_ability_flags=REPORT["raw_ability_flags"],
        standby_options=REPORT["standby_options"],
        transport=REPORT["transport"],
        protocol_version=REPORT["protocol_version"],
        profile="generic_common",
    )
    return dev, peer


def test_upgrade_from_generic_keeps_readings_without_adding_controls(code):
    dev, peer = r3t(code)
    p = code.profiles
    assert p.profile_for_model("  POSEIDON r3t ") is dev.model_profile
    assert dev.identity.profile == "poseidon_r3t"
    assert not dev.model_profile.verified
    assert set(dev.model_profile.confirmed_read_features) == set(REPORT["readable_features"])
    assert not p.writable_features_for_model(MODEL, list(code.const.Feature))
    assert not p.source_options_for_model(MODEL)
    assert not p.sound_modes_for_model(MODEL)
    assert not code.media_player.UltimeaMediaPlayer(dev, None).supported_features
    attrs = code.sensor.UltimeaCapabilitiesSensor(dev).extra_state_attributes
    assert attrs["writable_features"] == []
    assert attrs["readable_features"] == REPORT["readable_features"]
    assert attrs["raw_ability_flags"] == REPORT["raw_ability_flags"]
    assert "experimental_volume_step_available" not in attrs
    assert not peer.trace


def test_observed_entities_and_settings(code):
    async def run():
        dev, peer = r3t(code)
        c = code.const
        entry = SimpleNamespace(runtime_data=SimpleNamespace(device=dev))
        sensors, binary, controls = [], [], []
        await code.sensor.async_setup_entry(None, entry, sensors.extend)
        await code.binary_sensor.async_setup_entry(None, entry, binary.extend)
        for platform in (code.number, code.select, code.switch, code.button):
            await platform.async_setup_entry(None, entry, controls.extend)
        assert not controls
        assert len(binary) == 1
        assert len({s._attr_unique_id for s in sensors + binary}) == 9
        observed = {s._attr_translation_key: s for s in sensors
                    if s._attr_translation_key != "capabilities"}
        assert all(sensor.native_value is None for sensor in observed.values())
        assert binary[0].is_on is None
        # Simulate the shared INFO encoding of the diagnostic's decoded states.
        state = REPORT["observed_state"]
        for command, value in (
            (c.INFO_POWER, int(state["power"])), (c.INFO_MUTE, int(not state["muted"])),
            (c.INFO_SOURCE, state["raw_source"]), (c.INFO_SOUND_MODE, state["raw_sound_mode"]),
            (c.INFO_VOLUME, state["raw_volume"]), (c.INFO_BRIGHTNESS, 3),
            (c.INFO_SCREEN_TIMEOUT, 2), (c.INFO_PROMPT_SOUND, 2),
        ):
            peer.rx(c.GROUP_INFO, command, bytes([value]))
        peer.rx(c.GROUP_INFO, c.INFO_AUTO_STANDBY, state["standby_minutes"].to_bytes(2, "little"))
        assert {k: s.native_value for k, s in observed.items()} == {
            "observed_volume": 6, "observed_input_code": "0x00", "observed_mode_code": "0x03",
            "display_brightness": state["brightness"], "screen_timeout": state["screen_timeout"],
            "prompt_sound": state["prompt_sound"], "auto_standby": "15_minutes",
        }
        assert not getattr(observed["observed_volume"], "_attr_native_unit_of_measurement", None)
        assert binary[0].is_on is False
        player = code.media_player.UltimeaMediaPlayer(dev, None)
        assert player.state == "on"
        assert player.source is player.sound_mode is player.volume_level is None
        peer.rx(c.GROUP_CONTROL, c.CMD_SOURCE, bytes([5]))
        peer.rx(c.GROUP_CONTROL, c.CMD_SOUND_MODE, bytes([8]))
        peer.rx(c.GROUP_CONTROL, c.CMD_MUTE, bytes([0]))
        assert binary[0].is_on is True
        assert player.source is player.sound_mode is None
        assert observed["observed_input_code"].native_value == "0x05"
        assert observed["observed_mode_code"].native_value == "0x08"
        assert not peer.trace
    asyncio.run(run())


def test_probe_and_refresh_only_read_state(code):
    async def run():
        dev, peer = r3t(code)
        await dev.async_detect_capabilities()
        await dev.async_refresh_state()
        assert dev.capabilities.features == set(REPORT["readable_features"])
        assert dev.state.raw_source == 0 and dev.state.raw_sound_mode == 3
        assert dev.state.source is dev.state.sound_mode is None
        assert peer.trace and all(group != code.const.GROUP_CONTROL for group, _, _ in peer.trace)
    asyncio.run(run())


def test_no_direct_writes_even_with_cached_capabilities(code):
    async def run():
        dev, peer = r3t(code)
        c = code.const
        for method, value in (
            (dev.async_set_power, True), (dev.async_set_power, False),
            (dev.async_set_volume, 5), (dev.async_set_mute, True),
            (dev.async_set_source, c.Source.EARC), (dev.async_set_sound_mode, c.SoundMode.VOICE),
            (dev.async_set_brightness, c.Brightness.MEDIUM),
            (dev.async_set_screen_timeout, c.ScreenTimeout.SECONDS_30),
            (dev.async_set_prompt_sound, c.PromptSound.LOW),
            (dev.async_set_standby_minutes, 15),
        ):
            with pytest.raises(code.device.UltimeaCommandError):
                await method(value)
        assert not peer.trace
    asyncio.run(run())


def test_all_sensor_translations_cover_read_only_settings():
    root = Path(__file__).parents[1] / "custom_components" / "ultimea"
    for path in [root / "strings.json", *(root / "translations").glob("*.json")]:
        entities = json.loads(path.read_text())["entity"]
        for key in ("observed_input_code", "observed_mode_code"):
            assert entities["sensor"][key]["name"]
        for key in ("display_brightness", "screen_timeout", "prompt_sound", "auto_standby"):
            assert entities["sensor"][key] == entities["select"][key]
