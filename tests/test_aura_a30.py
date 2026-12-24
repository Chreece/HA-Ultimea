"""Aura A30 (U2501, V49, common-v1): hardware-tested scope and runtime guards."""
from __future__ import annotations

import asyncio

import pytest

from test_style import code, device_with_peer

A30 = "Aura A30"
SET = 2  # GROUP_CONTROL


def a30_device(code, *, firmware="V49", protocol_version=1, transport="common"):
    dev, peer = device_with_peer(code, model=A30)
    c = code.const
    dev.identity.firmware = firmware
    dev.identity.protocol_version = protocol_version
    dev._transport = {"common": c.TRANSPORT_COMMON, "custom": c.TRANSPORT_CUSTOM, None: None}[transport]
    dev.capabilities.features = set(code.profiles.A30_FEATURES)
    dev._async_create_runtime_task = lambda target, name, **kwargs: target.close()
    peer.trace.clear()
    return dev, peer


def sets(peer):
    return [entry for entry in peer.trace if entry[0] == SET]


# --- Static profile scope -------------------------------------------------

def test_a30_maps_to_its_own_profile(code):
    profile = code.profiles.profile_for_model(A30)
    assert profile.key == "aura_a30"
    assert profile.verified and profile.power_on_supported
    assert profile.model_number == "U2501"


def test_a30_exposes_only_hardware_tested_values(code):
    c, profile = code.const, code.profiles.A30_PROFILE
    assert set(profile.verified_features) == {
        c.Feature.POWER, c.Feature.MUTE, c.Feature.VOLUME, c.Feature.SOURCE, c.Feature.SOUND_MODE,
    }
    assert set(profile.source_control_values) == {
        c.Source.OPTICAL, c.Source.BLUETOOTH, c.Source.AUX, c.Source.USB,
    }
    assert c.Source.EARC not in profile.source_control_values  # The A30 has no ARC.
    assert set(profile.sound_mode_values) == {
        c.SoundMode.MOVIE, c.SoundMode.MUSIC, c.SoundMode.VOICE,
        c.SoundMode.SPORT, c.SoundMode.NIGHT, c.SoundMode.GAME,
    }
    # Custom EQ (0x07) and Style (0x08) selection were not acknowledged.
    assert c.SoundMode.CUSTOM not in profile.sound_mode_values
    assert c.SoundMode.STYLE not in profile.sound_mode_values
    assert not profile.style_presets


# --- Volume: confirmed 0-100 in both the entity and the write path ----------

def test_a30_volume_is_capped_at_100_for_large_configured_maximum(code):
    async def run():
        dev, peer = a30_device(code)
        player = code.media_player.UltimeaMediaPlayer(dev, 200)
        assert player._volume_max == 100
        await player.async_set_volume_level(0.75)
        assert sets(peer)[-1] == (SET, code.const.CMD_VOLUME, bytes([75]))
        await player.async_set_volume_level(1.0)
        assert sets(peer)[-1] == (SET, code.const.CMD_VOLUME, bytes([100]))
    asyncio.run(run())


def test_a30_lower_user_volume_limit_is_preserved(code):
    async def run():
        dev, peer = a30_device(code)
        player = code.media_player.UltimeaMediaPlayer(dev, 60)
        assert player._volume_max == 60
        await player.async_set_volume_level(0.5)
        assert sets(peer)[-1] == (SET, code.const.CMD_VOLUME, bytes([30]))
    asyncio.run(run())


@pytest.mark.parametrize("raw", [101, 150, 255, -1])
def test_a30_out_of_range_direct_volume_is_rejected_before_ble_io(code, raw):
    dev, peer = a30_device(code)
    with pytest.raises(code.device.UltimeaCommandError, match="0–100"):
        asyncio.run(dev.async_set_volume(raw))
    assert not peer.trace


# --- Writes are scoped to the tested V49 / common / protocol v1 identity ----

def direct_writes(code, dev):
    c = code.const
    return [
        lambda: dev.async_set_volume(10),
        lambda: dev.async_set_mute(True),
        lambda: dev.async_set_source(c.Source.OPTICAL),
        lambda: dev.async_set_sound_mode(c.SoundMode.MUSIC),
        lambda: dev.async_set_power(False),
        lambda: dev.async_set_power(True),
    ]


def test_a30_matching_identity_allows_each_tested_write(code):
    dev, peer = a30_device(code)
    for feature in code.profiles.A30_FEATURES:
        assert dev.control_feature_available(feature)
    for write in direct_writes(code, dev):
        asyncio.run(write())
    assert len(sets(peer)) == 6


@pytest.mark.parametrize("identity", [
    {"firmware": "V50"},
    {"firmware": None},
    {"protocol_version": 2},
    {"protocol_version": None},
    {"transport": "custom"},
    {"transport": None},
])
def test_a30_mismatched_identity_is_read_only_and_sends_no_set(code, identity):
    dev, peer = a30_device(code, **identity)
    for feature in code.profiles.A30_FEATURES:
        assert not dev.control_feature_available(feature)
    player = code.media_player.UltimeaMediaPlayer(dev, None)
    assert not player.supported_features
    for write in direct_writes(code, dev):
        with pytest.raises(code.device.UltimeaCommandError):
            asyncio.run(write())
    assert not sets(peer)


# --- Pushed inputs: unknown clears the decoded source, raw is kept ---------

def test_a30_source_push_known_unknown_known(code):
    dev, peer = a30_device(code)
    c = code.const
    peer.rx(SET, c.CMD_SOURCE, b"\x01")
    assert (dev.state.source, dev.state.raw_source) == (c.Source.OPTICAL, 0x01)
    peer.rx(SET, c.CMD_SOURCE, b"\x10")  # Unmapped value (eARC code; no ARC on A30).
    assert (dev.state.source, dev.state.raw_source) == (None, 0x10)
    peer.rx(SET, c.CMD_SOURCE, b"\x03")
    assert (dev.state.source, dev.state.raw_source) == (c.Source.AUX, 0x03)
    peer.rx(SET, c.CMD_SOURCE, b"\x05")  # HDMI code: not an A30 input.
    assert (dev.state.source, dev.state.raw_source) == (None, 0x05)
    peer.rx(SET, c.CMD_SOURCE, b"\x02")
    assert (dev.state.source, dev.state.raw_source) == (c.Source.BLUETOOTH, 0x02)


# --- Nickname resolution -----------------------------------------------------

def resolve(code, model, advertised=None, transport="common", version=1, serial=None):
    c = code.const
    transport = {"common": c.TRANSPORT_COMMON, "custom": c.TRANSPORT_CUSTOM}[transport]
    return code.profiles.resolve_reported_model(model, advertised, transport, version, serial)


@pytest.mark.parametrize("nickname", ["Living Room Soundbar", "Aura Bedroom", "aura a30 kitchen"])
def test_a30_nickname_resolves_from_serial_prefix(code, nickname):
    # While connected the advertisement carries only the address.
    assert resolve(code, nickname, "D3:B1:EE:F5:42:01", serial="U2501ABC123") == A30
    assert resolve(code, nickname, None, serial="u2501abc123") == A30


def test_a30_nickname_resolves_from_advertisement(code):
    assert resolve(code, "Living Room Soundbar", "Aura A30 BLE") == A30


@pytest.mark.parametrize("kwargs", [
    {"serial": "U2501ABC123", "transport": "custom"},
    {"serial": "U2501ABC123", "version": 2},
    {"serial": "U9999ABC123"},
    {"serial": None},
    {"advertised": "Aura A30 BLE", "transport": "custom"},
])
def test_a30_nickname_alone_or_untrusted_identity_is_never_promoted(code, kwargs):
    assert resolve(code, "Aura Bedroom", **kwargs) == "Aura Bedroom"
    assert code.profiles.profile_for_model("Aura Bedroom").key == "generic_common"


def test_a30_explicit_identity_is_preserved(code):
    assert resolve(code, "Aura A30", serial="U2501ABC123") == A30
    assert resolve(code, "Aura A30", serial=None) == A30
    assert resolve(code, "Poseidon D80 Boom", serial="U2623ABC123") == "Poseidon D80 Boom"


@pytest.mark.parametrize("model,kwargs", [
    # Another explicit product, but the serial says A30.
    ("Poseidon D50", {"serial": "U2501ABC123"}),
    ("Poseidon D80 Boom", {"serial": "U2501ABC123"}),
    # Nickname with an A30 serial but a D50 advertisement.
    ("Aura Bedroom", {"serial": "U2501ABC123", "advertised": "Poseidon D50 BLE"}),
])
def test_conflicting_identities_resolve_read_only(code, model, kwargs):
    resolved = resolve(code, model, **kwargs)
    assert resolved.endswith(code.profiles.IDENTITY_CONFLICT_SUFFIX)
    profile = code.profiles.profile_for_model(resolved)
    assert profile.key == "generic_common"
    assert not code.profiles.writable_features_for_model(resolved, list(code.const.Feature))


def test_d50_nickname_resolution_unchanged(code):
    assert resolve(code, "My Bar", "Poseidon D50 BLE") == "Poseidon D50"
    assert resolve(code, "My Bar", "Poseidon D50 BLE", transport="custom") == "My Bar"


@pytest.mark.parametrize("reported,advertised,serial", [
    ("Aura A30", "Poseidon D50 BLE", "U2501ABC123"),
    ("Aura A30", "Poseidon D50 BLE", None),
    ("Aura Bedroom", "Poseidon D80 Boom BLE", "U2501ABC123"),
    ("Aura A30", "  skywave X40 ble  ", "U2501ABC123"),
    ("Aura A30", "Nova S50 BLE", "U2501ABC123"),
    ("Poseidon D50", "Aura A30 BLE", None),
    ("Living Room", "Aura A30 BLE", "U2623ABC123"),
    ("Aura A30", None, "U3301ABC123"),
])
def test_a30_conflicting_identity_blocks_cached_and_direct_controls(
    code, reported, advertised, serial
):
    """Refresh a previously writable device without relying on cache eviction."""
    from types import SimpleNamespace

    async def run():
        dev, peer = a30_device(code)
        c = code.const
        player = code.media_player.UltimeaMediaPlayer(dev, None)
        assert player.supported_features
        code.bluetooth.async_last_service_info = lambda *a, **k: SimpleNamespace(
            name=advertised, rssi=-50
        )
        replies = {
            c.INFO_MODEL: reported.encode(),
            c.INFO_PROTOCOL: b"\x01\x00",
            c.INFO_FIRMWARE: b"\x31\x00",
            c.INFO_SERIAL: (serial or "").encode(),
        }
        original = dev.async_query

        async def query(group, command, **kwargs):
            if group == c.GROUP_INFO and command in replies:
                return replies[command]
            return await original(group, command, **kwargs)

        dev.async_query = query
        identity = await dev.async_refresh_identity()
        assert identity.model.endswith(code.profiles.IDENTITY_CONFLICT_SUFFIX)
        assert identity.profile == "generic_common"
        assert not player.supported_features
        for write in direct_writes(code, dev):
            with pytest.raises(code.device.UltimeaCommandError):
                await write()
        assert not sets(peer)

        # Consistent evidence on a subsequent refresh restores the normal profile.
        replies[c.INFO_MODEL] = b"Aura Bedroom"
        replies[c.INFO_SERIAL] = b"U2501ABC123"
        code.bluetooth.async_last_service_info = lambda *a, **k: SimpleNamespace(
            name="Aura A30 BLE", rssi=-50
        )
        assert (await dev.async_refresh_identity()).profile == "aura_a30"
        assert player.supported_features
        assert not sets(peer)

    asyncio.run(run())


def test_other_advertisements_can_veto_but_never_promote_nicknames(code):
    for name in code.profiles.MODEL_PROFILES:
        if name in ("poseidon d50", "aura a30"):
            continue
        assert resolve(code, "Office", name + " BLE") == "Office"
        conflict = resolve(code, "Office", name + " BLE", serial="U2501ABC123")
        assert conflict.endswith(code.profiles.IDENTITY_CONFLICT_SUFFIX)
    assert resolve(code, "Office", serial="U2623ABC123") == "Office"
    assert resolve(code, "Aura A30", "  AURA A30 ble ", serial="U2501ABC123") == A30
