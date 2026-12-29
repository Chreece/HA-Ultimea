"""Issue #72. V35 diagnostic values and official-app capture replay."""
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


def test_upgrade_from_generic_keeps_readings_and_exposes_only_captured_controls(code):
    dev, peer = r3t(code)
    p = code.profiles
    assert p.profile_for_model("  POSEIDON r3t ") is dev.model_profile
    assert dev.identity.profile == "poseidon_r3t"
    assert not dev.model_profile.verified
    assert set(dev.model_profile.confirmed_read_features) == set(REPORT["readable_features"])
    c = code.const
    assert p.writable_features_for_model(MODEL, list(c.Feature)) == p.R3T_FEATURES
    assert p.source_options_for_model(MODEL) == ("ARC", "Optical", "Bluetooth", "USB")
    assert len(p.sound_modes_for_model(MODEL)) == 6
    flags = code.media_player.MediaPlayerEntityFeature
    assert code.media_player.UltimeaMediaPlayer(dev, None).supported_features == (
        flags.VOLUME_STEP | flags.VOLUME_MUTE | flags.SELECT_SOURCE | flags.SELECT_SOUND_MODE
    )
    attrs = code.sensor.UltimeaCapabilitiesSensor(dev).extra_state_attributes
    assert attrs["writable_features"] == ["mute", "sound_mode", "source", "volume"]
    assert attrs["readable_features"] == REPORT["readable_features"]
    assert attrs["raw_ability_flags"] == REPORT["raw_ability_flags"]
    assert attrs["experimental_volume_step_available"] is True
    assert attrs["experimental_volume_step_range"] == [0, 100]
    assert attrs["reported_volume_scale_max"] == 100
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
        assert (player.source, player.sound_mode, player.volume_level) == ("ARC", "Voice", 0.06)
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
        assert dev.state.source is code.const.Source.EARC and dev.state.sound_mode is code.const.SoundMode.VOICE
        assert peer.trace and all(group != code.const.GROUP_CONTROL for group, _, _ in peer.trace)
    asyncio.run(run())


def test_no_direct_writes_even_with_cached_capabilities_on_other_firmware(code):
    async def run():
        dev, peer = r3t(code)
        dev.identity.firmware = "V36"
        c = code.const
        assert not code.media_player.UltimeaMediaPlayer(dev, None).supported_features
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

CAPTURE = Path(__file__).parent / "fixtures" / "poseidon_r3t_v35_app_capture.txt"
EVENTS = [
    (float(words[0][1:-1]), words[2], bytes.fromhex(" ".join(words[4:])))
    for line in CAPTURE.read_text().splitlines() if line and not line.startswith("#")
    for words in [line.split()]
]
TRANSACTIONS = {}
for i, (at, direction, frame) in enumerate(EVENTS):
    if direction == "APP->BAR" and frame[3] == 2:
        replies = []
        for rt, rd, raw in EVENTS[i+1:]:
            if rd == "APP->BAR":
                break
            replies.append((rt-at, raw))
        TRANSACTIONS[frame] = replies


def test_r3t_exact_capture_matches_profile_and_all_checksums(code):
    p, c = code.profiles, code.const
    assert len(EVENTS) == 65
    assert len([1 for _, d, x in EVENTS if d == "APP->BAR" and x[3] == 2]) == 20
    assert len(TRANSACTIONS) == 18  # two repeated volume commands
    by_feature = {c.Feature.VOLUME: set(), c.Feature.MUTE: set(),
                  c.Feature.SOURCE: set(), c.Feature.SOUND_MODE: set()}
    for _, _, raw in EVENTS:
        assert len(raw) == raw[1] + 6
        assert raw[-1] == code.protocol.checksum(raw[3], raw[4], raw[5:-1], raw[2])
    abilities = next(x[5:-1] for _, d, x in EVENTS
                     if d == "BAR->APP" and x[3:5] == b"\x00\x00")
    assert abilities == p.R3T_ABILITIES == bytes(REPORT["raw_ability_flags"])
    for tx, replies in TRANSACTIONS.items():
        feature = next(f for f in by_feature if p.R3T_PROFILE.wire_spec(f).write.command == tx[4])
        by_feature[feature].add(tx[5])
        assert code.protocol.build_command(tx[3], tx[4], tx[5:-1]) == tx
        assert sum(raw[3:] == tx[3:] for _, raw in replies) == 1
    assert by_feature[c.Feature.VOLUME] == set(range(9, 15))
    assert p.R3T_PROFILE.control.values[c.Feature.VOLUME] == frozenset(range(101))
    for feature in by_feature.keys() - {c.Feature.VOLUME}:
        assert by_feature[feature] == set(p.R3T_PROFILE.control.values[feature])
    arc = code.protocol.build_command(2, 2, b"\x00")
    delays = TRANSACTIONS[arc]
    assert len(delays) == 3 and delays[-1][0] == pytest.approx(1.121)


def r3t_replay(code, *, raw=9, existing=None, synthetic_volume=False):
    dev, peer = existing if existing is not None else r3t(code)
    state = {1:b"\x01\x00", 2:MODEL.encode(), 5:b"\x23\x00", 6:b"\x00",
             7:bytes([raw]), 8:b"\x01", 13:b"\x01", 14:b"\x01"}
    live = {"abilities": code.profiles.R3T_ABILITIES, "echo": True, "wrong_first": False, "delay": False}
    original = peer.write_gatt_char
    async def write(uuid, packet, response=False):
        group, cmd = packet[3:5]
        if (group, cmd) == (0, 0):
            peer.trace.append((group, cmd, b""))
            peer.rx(group, cmd, live["abilities"])
        elif group == 1 and cmd in state:
            peer.trace.append((group, cmd, b""))
            peer.rx(group, cmd, state[cmd])
        elif group == 2:
            packet = bytes(packet)
            peer.trace.append((group, cmd, packet[5:-1]))
            assert packet in TRANSACTIONS or (synthetic_volume and cmd == 3), f"uncaptured SET: {packet.hex()}"
            if live["wrong_first"]:
                peer.rx(group, cmd, b"\xff")
            if not live["echo"]:
                return
            replies = TRANSACTIONS.get(packet)
            if replies is None:
                # Simulated echo only; not a new physical capture.
                replies = [(0, b"\xbb" + packet[1:])]
            for delay, rx in replies:
                if live["delay"] and rx[3:] == packet[3:]:
                    await asyncio.sleep(delay)
                dev._notification(None, bytearray(rx))
                if rx[3:5] == b"\x02\x03":
                    state[7] = rx[5:-1]
            state[{2:6, 3:7, 4:8, 10:14}[cmd]] = packet[5:-1]
        else:
            await original(uuid, packet, response=response)
    peer.write_gatt_char = write
    return dev, peer, state, live


def test_r3t_media_player_replays_all_captured_controls(code):
    async def run():
        dev, peer, state, live = r3t_replay(code)
        player = code.media_player.UltimeaMediaPlayer(dev, 14)
        for _ in range(5):
            await player.async_volume_up()
        assert dev.state.raw_volume == 14
        await player.async_volume_up()  # ceiling; no SET
        assert dev.state.raw_volume == 14
        for _ in range(5):
            await player.async_volume_down()
        assert dev.state.raw_volume == 9
        await player.async_mute_volume(True)
        assert player.is_volume_muted
        await player.async_mute_volume(False)
        assert not player.is_volume_muted
        for mode in ("Music", "Voice", "Sport", "Game", "Night", "Movie"):
            await player.async_select_sound_mode(mode)
            assert player.sound_mode == mode
        assert dev.state.raw_volume == 9  # mode side effects, no compensating volume SET
        for source in ("Optical", "Bluetooth", "USB", "ARC"):
            live["delay"] = source == "ARC"  # captured 1.121 s echo after two other pushes
            await player.async_select_source(source)
            assert player.source == source
        sets = [(g, c, data) for g,c,data in peer.trace if g == 2]
        assert len(sets) == 22
        assert set(c for g,c,data in sets) == {2,3,4,10}
        assert player.volume_level == 0.09
        before = list(peer.trace)
        with pytest.raises(code.device.UltimeaCommandError, match="Absolute volume"):
            await dev.async_set_volume(10)
        assert peer.trace == before
    asyncio.run(run())


@pytest.mark.parametrize("cause", ["firmware", "protocol", "model", "abilities", "off"])
def test_r3t_requires_fresh_identity_and_awake_state(code, cause):
    async def run():
        dev, peer, state, live = r3t_replay(code)
        if cause == "firmware": state[5] = b"\x24\x00"
        elif cause == "protocol": state[1] = b"\x02\x00"
        elif cause == "model": state[2] = b"Poseidon D80"
        elif cause == "abilities": live["abilities"] = b"\x00" * 37
        else: state[13] = b"\x00"
        with pytest.raises(code.device.UltimeaCommandError):
            await dev.async_set_mute(True)
        assert not any(g == 2 for g,_,_ in peer.trace)
        if cause == "abilities":
            assert not dev.control_feature_available(code.const.Feature.MUTE)
    asyncio.run(run())


@pytest.mark.parametrize("cause", ["transport", "protocol", "firmware", "ability"])
def test_r3t_cached_mismatch_read_only(code, cause):
    dev, peer = r3t(code)
    if cause == "transport": dev._transport = code.const.TRANSPORT_CUSTOM
    elif cause == "protocol": dev.identity.protocol_version = 2
    elif cause == "firmware": dev.identity.firmware = "V36"
    else: dev.capabilities.raw_ability_flags = (0,) * 37
    assert not code.media_player.UltimeaMediaPlayer(dev, None).supported_features
    with pytest.raises(code.device.UltimeaCommandError):
        asyncio.run(dev.async_set_mute(True))
    assert not peer.trace


def test_r3t_wrong_or_missing_echo_never_succeeds_or_replays(code):
    async def run():
        dev, peer, state, live = r3t_replay(code)
        live["echo"] = False
        live["wrong_first"] = True
        c = code.const
        with pytest.raises(code.device.UltimeaCommandError, match="not acknowledged"):
            await dev._async_guarded_control(c.Feature.SOURCE, c.CMD_SOURCE, b"\x00", timeout=0.01)
        assert [(g,c,d) for g,c,d in peer.trace if g == 2] == [(2,2,b"\x00")]
        assert dev._guarded_unconfirmed_generation == dev._session_generation
        assert dev._pending is None
    asyncio.run(run())


def test_r3t_retired_subscription_cannot_update_next_session(code):
    async def run():
        dev, old = r3t(code)
        dev._notify_uuid = None
        await dev._async_activate_transport(code.const.TRANSPORT_COMMON)
        retired = old.start_notify.call_args.args[1]
        dev._disconnected(old)
        from test_style import Peer
        fresh = Peer(code, dev)
        dev._client = fresh
        await dev._async_activate_transport(code.const.TRANSPORT_COMMON)
        current = fresh.start_notify.call_args.args[1]
        future = asyncio.get_running_loop().create_future()
        dev._pending = (2, 2, b"\x00", future)
        response = bytearray(code.protocol.build_command(2,2,b"\x00"))
        response[0] = 0xbb
        retired(None, response)
        assert not future.done()
        current(None, response)
        assert future.done()
    asyncio.run(run())


def test_r3t_trial_volume_and_unsupported_writes(code):
    async def run():
        dev, peer, _, _ = r3t_replay(code, raw=9)
        c = code.const
        for method, value in (
            (dev.async_set_power, True), (dev.async_set_power, False),
            (dev.async_set_brightness, c.Brightness.MEDIUM),
            (dev.async_set_screen_timeout, c.ScreenTimeout.SECONDS_30),
            (dev.async_set_prompt_sound, c.PromptSound.LOW),
            (dev.async_set_standby_minutes, 15),
            (dev.async_set_source, c.Source.AUX),
            (dev.async_set_sound_mode, c.SoundMode.CUSTOM),
            (dev.async_set_sound_mode, c.SoundMode.STYLE),
        ):
            with pytest.raises(code.device.UltimeaCommandError):
                await method(value)
        assert not any(g==2 for g,_,_ in peer.trace)
    asyncio.run(run())


def test_r3t_timeout_retires_peer_before_next_explicit_command(code):
    async def run():
        dev, old, _, live = r3t_replay(code)
        c = code.const
        live["echo"] = False
        with pytest.raises(code.device.UltimeaCommandError, match="not acknowledged"):
            await dev._async_guarded_control(c.Feature.SOURCE, c.CMD_SOURCE, b"\x00", timeout=0.01)
        assert dev._guarded_unconfirmed_generation == dev._session_generation
        from test_style import Peer
        new = Peer(code, dev)
        r3t_replay(code, existing=(dev, new))
        async def reconnect():
            if not dev.connected:
                dev._client = new
                await dev._async_activate_transport(c.TRANSPORT_COMMON)
            return dev._client
        dev.async_ensure_connected = reconnect
        await dev.async_set_mute(True)
        assert not old.is_connected and dev._client is new
        assert [(g,c,d) for g,c,d in old.trace if g == 2] == [(2,2,b"\x00")]
        assert [(g,c,d) for g,c,d in new.trace if g == 2] == [(2,10,b"\x00")]
        assert dev.state.muted
    asyncio.run(run())


def test_r3t_wrong_value_before_correct_echo_and_lower_limit(code):
    async def run():
        dev, peer, state, live = r3t_replay(code, raw=10)
        live["wrong_first"] = True
        await dev.async_set_source(code.const.Source.BLUETOOTH)
        assert dev.state.source == code.const.Source.BLUETOOTH
        await dev.async_adjust_verified_volume(1, 10)
        assert state[7] == b"\x0a"
        assert [(g,c,d) for g,c,d in peer.trace if g == 2] == [(2,2,b"\x02")]
    asyncio.run(run())

@pytest.mark.parametrize("configured,start,delta,expected", [
    (None, 6, 1, 7), (None, 7, -1, 6),
    (20, 19, 1, 20), (20, 20, 1, None), (20, 24, 1, None),
    (20, 24, -1, 23), (255, 99, 1, 100), (255, 100, 1, None),
    (None, 0, -1, None), (None, 1, -1, 0),
])
def test_r3t_simulated_steps_with_reported_scale_and_cap(code, configured, start, delta, expected):
    async def run():
        dev, peer, state, _ = r3t_replay(code, raw=start, synthetic_volume=True)
        player = code.media_player.UltimeaMediaPlayer(dev, configured)
        await (player.async_volume_up() if delta == 1 else player.async_volume_down())
        assert player.volume_level == (start if expected is None else expected) / 100
        assert [(g,c,d) for g,c,d in peer.trace if g == 2] == (
            [] if expected is None else [(2,3,bytes([expected]))]
        )
        assert state[7] == bytes([start if expected is None else expected])
        assert player._volume_max == min(configured or 100, 100)
    asyncio.run(run())


@pytest.mark.parametrize("raw", [b"\x65", b"\xff", b"\x01\x00", b""])
def test_r3t_invalid_current_volume_never_writes(code, raw):
    async def run():
        dev, peer, state, _ = r3t_replay(code, synthetic_volume=True)
        state[7] = raw
        with pytest.raises(code.device.UltimeaCommandError):
            await dev.async_adjust_verified_volume(-1, 255)
        assert not any(g == 2 for g,_,_ in peer.trace)
    asyncio.run(run())


def test_r3t_display_scale_is_not_configured_cap_or_other_firmware(code):
    dev, peer = r3t(code)
    player = code.media_player.UltimeaMediaPlayer(dev, 20)
    dev.state.raw_volume = 10
    assert player.volume_level == 0.1
    dev.state.raw_volume = 101
    assert player.volume_level is None
    dev.state.raw_volume = 10
    dev.identity.firmware = "V36"
    assert player.volume_level is None
    assert not peer.trace
