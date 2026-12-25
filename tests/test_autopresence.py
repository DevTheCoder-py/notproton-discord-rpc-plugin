#!/usr/bin/env python3
"""
Test Auto-Presence functionality:
Verifies that when a game without native Discord RPC is launched,
the plugin detects the AppID, resolves the game title, connects to Discord IPC,
and transmits a SET_ACTIVITY frame with game title, elapsed timer, and Steam CDN art.
"""

import os
import shutil
import signal
import socket
import struct
import json
import subprocess
import tempfile
import time
import sys

def test_game(appid, expected_title, extra_env=None, expected_state=None, expected_art_substr="library_600x900.jpg", hashed_assets=()):
    with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
        sock_path = os.path.join(tmpdir, "discord-ipc-0")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock_path)
        server.listen(1)

        # Create hermetic mock Steam environment
        steam_apps = os.path.join(tmpdir, "Library", "Application Support", "Steam", "steamapps")
        os.makedirs(steam_apps, exist_ok=True)
        target_id = appid or (extra_env.get("NOTPROTON_DISCORD_APPID") if extra_env else None)
        if target_id:
            manifest_path = os.path.join(steam_apps, f"appmanifest_{target_id}.acf")
            base_name = expected_title.split(" (")[0]
            with open(manifest_path, "w") as f:
                f.write(f'"AppState"\n{{\n\t"appid"\t\t"{target_id}"\n\t"name"\t\t"{base_name}"\n}}\n')

            cache_dir = os.path.join(tmpdir, "Library", "Application Support", "Steam", "appcache", "librarycache", target_id)
            os.makedirs(cache_dir, exist_ok=True)
            with open(os.path.join(cache_dir, "0123456789abcdef0123456789abcdef01234567.jpg"), "w") as f:
                f.write("mock")
            # Newer apps: Steam caches art as librarycache/<appid>/<sha1>/<file>
            for rel in hashed_assets:
                os.makedirs(os.path.join(cache_dir, os.path.dirname(rel)), exist_ok=True)
                with open(os.path.join(cache_dir, rel), "w") as f:
                    f.write("mock")

        # Set up environment pointing to fake discord socket and hermetic HOME
        env = dict(os.environ)
        env["HOME"] = tmpdir
        env["NOTPROTON_DISCORD_SOCKET_DIR"] = tmpdir
        if appid:
            env["STEAM_COMPAT_APP_ID"] = appid
        env["DYLD_INSERT_LIBRARIES"] = os.path.abspath("build/discord_bridge.dylib")
        if extra_env:
            env.update(extra_env)

        # Compile a tiny Mach-O binary named 'wine' to trigger dylib constructor
        fake_wine = os.path.join(tmpdir, "wine")
        subprocess.run(["cc", "-x", "c", "-o", fake_wine, "-"], input=b"#include <unistd.h>\nint main(){ sleep(10); return 0; }\n", check=True)

        proc = subprocess.Popen([fake_wine], env=env)

        try:
            server.settimeout(6.0)
            client, _ = server.accept()
            client.settimeout(5.0)

            # Receive Handshake
            hdr = client.recv(8)
            assert len(hdr) == 8, f"Expected 8 bytes header, got {len(hdr)}"
            op, length = struct.unpack("<II", hdr)
            assert op == 0, f"Expected handshake opcode 0, got {op}"
            payload = json.loads(client.recv(length).decode("utf-8"))
            assert "client_id" in payload, "Missing client_id in handshake"

            # Reply to Handshake with READY frame
            ready = json.dumps({"cmd": "DISPATCH", "evt": "READY", "data": {}}).encode("utf-8")
            client.sendall(struct.pack("<II", 1, len(ready)) + ready)

            # Receive SET_ACTIVITY frame
            hdr = client.recv(8)
            assert len(hdr) == 8, f"Expected 8 bytes header, got {len(hdr)}"
            op, length = struct.unpack("<II", hdr)
            assert op == 1, f"Expected frame opcode 1, got {op}"
            act_payload = json.loads(client.recv(length).decode("utf-8"))
            
            assert act_payload.get("cmd") == "SET_ACTIVITY"
            activity = act_payload["args"]["activity"]
            assert activity["name"] == expected_title, f"Expected '{expected_title}', got {activity['name']}"
            if expected_state is not None:
                assert activity.get("state") == expected_state, f"Expected state '{expected_state}', got '{activity.get('state')}'"
            check_id = appid or (extra_env.get("NOTPROTON_DISCORD_APPID") if extra_env else None)
            if check_id:
                assert check_id in activity["assets"]["large_image"], f"Expected AppID in image URL, got {activity['assets']['large_image']}"
            if expected_art_substr:
                assert expected_art_substr in activity["assets"]["large_image"], f"Expected '{expected_art_substr}' in {activity['assets']['large_image']}"
            print(f"  ok    Auto-Presence verified for {expected_title}")

        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
            server.close()

def test_disabled(extra_env):
    with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
        sock_path = os.path.join(tmpdir, "discord-ipc-0")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock_path)
        server.listen(1)

        # Create hermetic mock Steam manifest
        steam_apps = os.path.join(tmpdir, "Library", "Application Support", "Steam", "steamapps")
        os.makedirs(steam_apps, exist_ok=True)
        manifest_path = os.path.join(steam_apps, "appmanifest_205100.acf")
        with open(manifest_path, "w") as f:
            f.write('"AppState"\n{\n\t"appid"\t\t"205100"\n\t"name"\t\t"Dishonored"\n}\n')

        env = dict(os.environ)
        env["HOME"] = tmpdir
        env["NOTPROTON_DISCORD_SOCKET_DIR"] = tmpdir
        env["STEAM_COMPAT_APP_ID"] = "205100"
        env["DYLD_INSERT_LIBRARIES"] = os.path.abspath("build/discord_bridge.dylib")
        env.update(extra_env)

        fake_wine = os.path.join(tmpdir, "wine")
        subprocess.run(["cc", "-x", "c", "-o", fake_wine, "-"], input=b"#include <unistd.h>\nint main(){ sleep(2); return 0; }\n", check=True)

        proc = subprocess.Popen([fake_wine], env=env)
        server.settimeout(1.5)
        connected = False
        try:
            client, _ = server.accept()
            connected = True
            client.close()
        except socket.timeout:
            connected = False
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except Exception:
                proc.kill()
            server.close()

        assert not connected, f"Expected no connection when {extra_env} is set, but socket connected"
        print(f"  ok    Disabled flag verified for {extra_env}")

def test_details_fallback():
    with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
        sock_path = os.path.join(tmpdir, "discord-ipc-0")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock_path)
        server.listen(1)

        steam_apps = os.path.join(tmpdir, "Library", "Application Support", "Steam", "steamapps")
        os.makedirs(steam_apps, exist_ok=True)
        with open(os.path.join(steam_apps, "appmanifest_205100.acf"), "w") as f:
            f.write('"AppState"\n{\n\t"appid"\t\t"205100"\n\t"name"\t\t"Dishonored"\n}\n')

        env = dict(os.environ)
        env["HOME"] = tmpdir
        env["DISCORD_RPC_SOCKET_DIR"] = tmpdir
        env["STEAM_COMPAT_APP_ID"] = "205100"
        env["DISCORD_RPC_MODE"] = "fallback"
        env["DYLD_INSERT_LIBRARIES"] = os.path.abspath("build/discord_bridge.dylib")

        fake_wine = os.path.join(tmpdir, "wine")
        subprocess.run(["cc", "-x", "c", "-o", fake_wine, "-"], input=b"#include <unistd.h>\nint main(){ sleep(10); return 0; }\n", check=True)
        proc = subprocess.Popen([fake_wine], env=env)
        try:
            server.settimeout(4.0)
            client, _ = server.accept()
            client.settimeout(4.0)

            op, length = struct.unpack("<II", client.recv(8))
            assert op == 0
            client.recv(length)
            ready = json.dumps({"cmd": "DISPATCH", "evt": "READY", "data": {}}).encode("utf-8")
            client.sendall(struct.pack("<II", 1, len(ready)) + ready)

            # First SET_ACTIVITY has name + status_display_type -> reject with ERROR
            op, length = struct.unpack("<II", client.recv(8))
            assert op == 1
            first = json.loads(client.recv(length).decode("utf-8"))
            assert first["args"]["activity"].get("name") == "Dishonored"
            err = json.dumps({"cmd": "SET_ACTIVITY", "evt": "ERROR", "data": {"code": 4000}}).encode("utf-8")
            client.sendall(struct.pack("<II", 1, len(err)) + err)

            # Retry should omit name & status_display_type and keep details
            op, length = struct.unpack("<II", client.recv(8))
            assert op == 1
            retry = json.loads(client.recv(length).decode("utf-8"))
            act = retry["args"]["activity"]
            assert "name" not in act, f"Expected name omitted on retry, got {act}"
            assert "status_display_type" not in act
            assert act["details"] == "Playing Dishonored"
            print("  ok    Discord details fallback verified when name override is rejected")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
            server.close()

def test_config_conf(config_text, extra_env=None, expected_state="__UNSET__", expected_art_substr="library_600x900.jpg", expected_small_image="__UNSET__", expected_timer="__UNSET__"):
    with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
        sock_path = os.path.join(tmpdir, "discord-ipc-0")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock_path)
        server.listen(1)

        # Stage dylib, helper, and config.conf together in tmpdir
        plugin_dir = os.path.join(tmpdir, "plugin")
        os.makedirs(plugin_dir, exist_ok=True)
        dylib_copy = os.path.join(plugin_dir, "discord_bridge.dylib")
        shutil.copy2("build/discord_bridge.dylib", dylib_copy)
        shutil.copy2("build/notproton-discord.exe", os.path.join(plugin_dir, "notproton-discord.exe"))
        with open(os.path.join(plugin_dir, "config.conf"), "w") as f:
            f.write(config_text)

        steam_apps = os.path.join(tmpdir, "Library", "Application Support", "Steam", "steamapps")
        os.makedirs(steam_apps, exist_ok=True)
        with open(os.path.join(steam_apps, "appmanifest_205100.acf"), "w") as f:
            f.write('"AppState"\n{\n\t"appid"\t\t"205100"\n\t"name"\t\t"Dishonored"\n}\n')

        env = dict(os.environ)
        env["HOME"] = tmpdir
        env["NOTPROTON_DISCORD_SOCKET_DIR"] = tmpdir
        env["STEAM_COMPAT_APP_ID"] = "205100"
        env["DYLD_INSERT_LIBRARIES"] = dylib_copy
        if extra_env:
            env.update(extra_env)

        fake_wine = os.path.join(tmpdir, "wine")
        subprocess.run(["cc", "-x", "c", "-o", fake_wine, "-"], input=b"#include <unistd.h>\nint main(){ sleep(10); return 0; }\n", check=True)

        proc = subprocess.Popen([fake_wine], env=env)
        try:
            server.settimeout(3.0)
            client, _ = server.accept()
            client.settimeout(3.0)

            hdr = client.recv(8)
            op, length = struct.unpack("<II", hdr)
            assert op == 0
            client.recv(length)

            ready = json.dumps({"cmd": "DISPATCH", "evt": "READY", "data": {}}).encode("utf-8")
            client.sendall(struct.pack("<II", 1, len(ready)) + ready)

            hdr = client.recv(8)
            op, length = struct.unpack("<II", hdr)
            assert op == 1
            act_payload = json.loads(client.recv(length).decode("utf-8"))
            activity = act_payload["args"]["activity"]
            assert "details" not in activity, f"Expected redundant details omitted, got {activity.get('details')}"

            if expected_state is None:
                assert "state" not in activity, f"Expected state omitted, got {activity.get('state')}"
            elif expected_state != "__UNSET__":
                assert activity.get("state") == expected_state, f"Expected state '{expected_state}', got {activity.get('state')}"
            if expected_art_substr:
                assert expected_art_substr in activity["assets"]["large_image"], f"Expected '{expected_art_substr}' in {activity['assets']['large_image']}"
            if expected_small_image is None:
                assert "small_image" not in activity.get("assets", {}), f"Expected small_image omitted, got {activity.get('assets')}"
            elif expected_small_image != "__UNSET__":
                assert activity.get("assets", {}).get("small_image") == expected_small_image, f"Expected small_image '{expected_small_image}', got {activity.get('assets')}"
            if extra_env and extra_env.get("DISCORD_RPC_SHOW_TIMER") in ("0", "false"):
                assert "timestamps" not in activity, f"Expected timestamps omitted, got {activity.get('timestamps')}"
            if expected_timer != "__UNSET__":
                if expected_timer:
                    assert "timestamps" in activity, f"Expected timestamps, got {activity.get('timestamps')}"
                else:
                    assert "timestamps" not in activity, f"Expected timestamps omitted, got {activity.get('timestamps')}"
            if extra_env and extra_env.get("DISCORD_RPC_SMALL_TEXT"):
                assert activity.get("assets", {}).get("small_text") == extra_env["DISCORD_RPC_SMALL_TEXT"]
            if extra_env and extra_env.get("DISCORD_RPC_LARGE_TEXT"):
                assert activity.get("assets", {}).get("large_text") == extra_env["DISCORD_RPC_LARGE_TEXT"]
            print(f"  ok    config.conf verified (expected_state={expected_state}, art={expected_art_substr}, small_image={expected_small_image})")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
            server.close()

def test_external_library_and_shortcuts():
    # 1. External Steam library via libraryfolders.vdf
    with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
        sock_path = os.path.join(tmpdir, "discord-ipc-0")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock_path)
        server.listen(1)

        steam_root = os.path.join(tmpdir, "Library", "Application Support", "Steam")
        primary_apps = os.path.join(steam_root, "steamapps")
        ext_apps = os.path.join(tmpdir, "ExternalSSD", "SteamLibrary", "steamapps")
        os.makedirs(primary_apps, exist_ok=True)
        os.makedirs(ext_apps, exist_ok=True)
        with open(os.path.join(primary_apps, "libraryfolders.vdf"), "w") as f:
            f.write(f'"libraryfolders"\n{{\n\t"1"\n\t{{\n\t\t"path"\t\t"{os.path.join(tmpdir, "ExternalSSD", "SteamLibrary")}"\n\t}}\n}}\n')
        with open(os.path.join(ext_apps, "appmanifest_999111.acf"), "w") as f:
            f.write('"AppState"\n{\n\t"appid"\t\t"999111"\n\t"name"\t\t"External Drive Game"\n}\n')

        env = dict(os.environ)
        env["HOME"] = tmpdir
        env["DISCORD_RPC_SOCKET_DIR"] = tmpdir
        env["STEAM_COMPAT_APP_ID"] = "999111"
        env["DISCORD_RPC_MODE"] = "fallback"
        env["DISCORD_RPC_CLIENT_ID"] = "999888777666555444"
        env["DYLD_INSERT_LIBRARIES"] = os.path.abspath("build/discord_bridge.dylib")

        fake_wine = os.path.join(tmpdir, "wine")
        subprocess.run(["cc", "-x", "c", "-o", fake_wine, "-"], input=b"#include <unistd.h>\nint main(){ sleep(10); return 0; }\n", check=True)
        proc = subprocess.Popen([fake_wine], env=env)
        try:
            server.settimeout(4.0)
            client, _ = server.accept()
            client.settimeout(4.0)
            op, length = struct.unpack("<II", client.recv(8))
            assert op == 0
            hs = json.loads(client.recv(length).decode("utf-8"))
            assert hs["client_id"] == "999888777666555444", f"Expected custom client_id, got {hs}"
            ready = json.dumps({"cmd": "DISPATCH", "evt": "READY", "data": {}}).encode("utf-8")
            client.sendall(struct.pack("<II", 1, len(ready)) + ready)
            op, length = struct.unpack("<II", client.recv(8))
            assert op == 1
            act = json.loads(client.recv(length).decode("utf-8"))["args"]["activity"]
            assert act["name"] == "External Drive Game", f"Got {act}"
            print("  ok    libraryfolders.vdf external drive + custom client_id verified")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
            server.close()

    # 2. Non-Steam shortcut via binary userdata/*/config/shortcuts.vdf
    with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
        sock_path = os.path.join(tmpdir, "discord-ipc-0")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock_path)
        server.listen(1)

        cfg_dir = os.path.join(tmpdir, "Library", "Application Support", "Steam", "userdata", "12345", "config")
        os.makedirs(cfg_dir, exist_ok=True)
        shortcut_id = 0x12345678
        steam_game_id = str((shortcut_id << 32) | 0x02000000)
        # Binary VDF: \x00shortcuts\x00 \x000\x00 \x02appid\x00<4B> \x01AppName\x00Shortcut Game\x00 \x08 \x08 \x08
        vdf = (
            b"\x00shortcuts\x00"
            b"\x000\x00"
            b"\x02appid\x00" + struct.pack("<I", shortcut_id) +
            b"\x01AppName\x00Shortcut Game\x00"
            b"\x08\x08\x08"
        )
        with open(os.path.join(cfg_dir, "shortcuts.vdf"), "wb") as f:
            f.write(vdf)

        env = dict(os.environ)
        env["HOME"] = tmpdir
        env["DISCORD_RPC_SOCKET_DIR"] = tmpdir
        env["SteamGameId"] = steam_game_id
        env["DISCORD_RPC_MODE"] = "fallback"
        env["DYLD_INSERT_LIBRARIES"] = os.path.abspath("build/discord_bridge.dylib")

        fake_wine = os.path.join(tmpdir, "wine")
        subprocess.run(["cc", "-x", "c", "-o", fake_wine, "-"], input=b"#include <unistd.h>\nint main(){ sleep(10); return 0; }\n", check=True)
        proc = subprocess.Popen([fake_wine], env=env)
        try:
            server.settimeout(4.0)
            client, _ = server.accept()
            client.settimeout(4.0)
            op, length = struct.unpack("<II", client.recv(8))
            assert op == 0
            client.recv(length)
            ready = json.dumps({"cmd": "DISPATCH", "evt": "READY", "data": {}}).encode("utf-8")
            client.sendall(struct.pack("<II", 1, len(ready)) + ready)
            op, length = struct.unpack("<II", client.recv(8))
            assert op == 1
            act = json.loads(client.recv(length).decode("utf-8"))["args"]["activity"]
            assert act["name"] == "Shortcut Game", f"Expected 'Shortcut Game', got {act}"
            assert "assets" not in act, f"Expected no Steam assets for non-Steam shortcut, got {act}"
            print("  ok    shortcuts.vdf binary non-Steam shortcut title verified")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
            server.close()

def test_native_rpc_handoff_resume():
    def recv_exact(sock, size):
        data = bytearray()
        while len(data) < size:
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise EOFError("peer closed before all bytes arrived")
            data.extend(chunk)
        return bytes(data)

    def read_frame(sock):
        op, length = struct.unpack("<II", recv_exact(sock, 8))
        return op, json.loads(recv_exact(sock, length).decode("utf-8"))

    with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
        sock_path = os.path.join(tmpdir, "discord-ipc-0")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock_path)
        server.listen(5)
        server.settimeout(6.0)

        steam_apps = os.path.join(tmpdir, "Library", "Application Support", "Steam", "steamapps")
        os.makedirs(steam_apps, exist_ok=True)
        with open(os.path.join(steam_apps, "appmanifest_205100.acf"), "w") as f:
            f.write('"AppState"\n{\n\t"appid"\t\t"205100"\n\t"name"\t\t"Dishonored"\n}\n')
        os.makedirs(os.path.join(tmpdir, "Library", "Application Support", "notproton"), exist_ok=True)

        plugin_dir = os.path.join(tmpdir, "plugin")
        os.makedirs(plugin_dir, exist_ok=True)
        dylib_copy = os.path.join(plugin_dir, "discord_bridge.dylib")
        shutil.copy2("build/discord_bridge.dylib", dylib_copy)

        ctl_dir = os.path.join(tmpdir, "native-ctl")
        os.makedirs(ctl_dir, exist_ok=True)
        helper_path = os.path.join(plugin_dir, "notproton-discord.exe")
        helper = f'''#!{sys.executable}
import os, socket, time
from pathlib import Path
assert "CX_ROOT" not in os.environ, "CX_ROOT leaked into helper environment"
port = int(os.environ["NOTPROTON_DISCORD_PORT"])
token = os.environ["NOTPROTON_DISCORD_TOKEN"].encode()
ctl = Path({ctl_dir!r})
(ctl / "helper.pid").write_text(str(os.getpid()))
control = socket.create_connection(("127.0.0.1", port))
control.sendall(token + bytes([0]))
stream = None
deadline = time.time() + 15
while time.time() < deadline:
    if stream is None and (ctl / "start").exists():
        stream = socket.create_connection(("127.0.0.1", port))
        stream.sendall(token + bytes([1]))
        stream.sendall(b"native-rpc-traffic")
        (ctl / "started").write_text("1")
    if stream is not None and (ctl / "stop").exists():
        stream.close()
        stream = None
        (ctl / "stopped").write_text("1")
        break
    time.sleep(0.05)
time.sleep(10)
'''
        with open(helper_path, "w") as f:
            f.write(helper)
        os.chmod(helper_path, 0o755)

        fake_wine = os.path.join(tmpdir, "wine")
        wine_src = b'''#include <unistd.h>
int main(int argc, char **argv) {
    if (argc > 1) {
        execv(argv[1], &argv[1]);
        return 1;
    }
    sleep(20);
    return 0;
}
'''
        subprocess.run(["cc", "-x", "c", "-o", fake_wine, "-"], input=wine_src, check=True)

        env = dict(os.environ)
        env["HOME"] = tmpdir
        env["NOTPROTON_DISCORD_SOCKET_DIR"] = tmpdir
        env["STEAM_COMPAT_APP_ID"] = "205100"
        env["DISCORD_RPC_FALLBACK_DELAY"] = "0"
        env["DYLD_INSERT_LIBRARIES"] = dylib_copy
        env["CX_ROOT"] = "/tmp/fake-cross-over-root"
        env.pop("NOTPROTON_DISCORD_ACTIVE", None)

        proc = subprocess.Popen([fake_wine], env=env)
        clients = []
        try:
            # Fallback presence connects and broadcasts first.
            fallback, _ = server.accept()
            clients.append(fallback)
            fallback.settimeout(6.0)
            op, hs = read_frame(fallback)
            assert op == 0 and "client_id" in hs
            ready = json.dumps({"cmd": "DISPATCH", "evt": "READY", "data": {}}).encode("utf-8")
            fallback.sendall(struct.pack("<II", 1, len(ready)) + ready)
            op, payload = read_frame(fallback)
            assert op == 1 and payload["args"]["activity"]["name"] == "Dishonored"
            response = json.dumps({"cmd": "SET_ACTIVITY", "evt": None, "data": {}}).encode("utf-8")
            fallback.sendall(struct.pack("<II", 1, len(response)) + response)

            # Native game traffic takes over and pauses fallback presence.
            with open(os.path.join(ctl_dir, "start"), "w") as f:
                f.write("1")
            native, _ = server.accept()
            clients.append(native)
            native.settimeout(6.0)
            assert recv_exact(native, len(b"native-rpc-traffic")) == b"native-rpc-traffic"

            op, clear = read_frame(fallback)
            assert op == 1, f"Expected clear frame, got {clear}"
            assert clear.get("cmd") == "SET_ACTIVITY"
            assert clear["args"]["activity"] is None, f"Expected activity cleared, got {clear}"
            fallback.sendall(struct.pack("<II", 1, len(response)) + response)

            # When the native connection drops, fallback reconnects and broadcasts again.
            with open(os.path.join(ctl_dir, "stop"), "w") as f:
                f.write("1")
            resumed, _ = server.accept()
            clients.append(resumed)
            resumed.settimeout(6.0)
            op, hs = read_frame(resumed)
            assert op == 0 and "client_id" in hs
            resumed.sendall(struct.pack("<II", 1, len(ready)) + ready)
            op, payload = read_frame(resumed)
            assert op == 1 and payload["args"]["activity"]["name"] == "Dishonored"
            resumed.sendall(struct.pack("<II", 1, len(response)) + response)

            log_path = os.path.join(tmpdir, "Library", "Application Support", "notproton", "discord-rpc.log")
            with open(log_path) as f:
                logs = f.read()
            assert "Native game RPC disconnected. Resuming fallback presence." in logs, logs
            print("  ok    Native RPC handoff pauses and resumes fallback presence")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
            pid_path = os.path.join(ctl_dir, "helper.pid")
            if os.path.exists(pid_path):
                try:
                    os.kill(int(open(pid_path).read().strip()), signal.SIGTERM)
                except OSError:
                    pass
            for client in clients:
                try:
                    client.close()
                except OSError:
                    pass
            server.close()

def test_oversized_frame_keeps_stream_aligned():
    with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
        sock_path = os.path.join(tmpdir, "discord-ipc-0")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock_path)
        server.listen(1)
        server.settimeout(6.0)

        steam_apps = os.path.join(tmpdir, "Library", "Application Support", "Steam", "steamapps")
        os.makedirs(steam_apps, exist_ok=True)
        with open(os.path.join(steam_apps, "appmanifest_205100.acf"), "w") as f:
            f.write('"AppState"\n{\n\t"appid"\t\t"205100"\n\t"name"\t\t"Dishonored"\n}\n')

        env = dict(os.environ)
        env["HOME"] = tmpdir
        env["NOTPROTON_DISCORD_SOCKET_DIR"] = tmpdir
        env["STEAM_COMPAT_APP_ID"] = "205100"
        env["DISCORD_RPC_MODE"] = "fallback"
        env["DISCORD_RPC_FALLBACK_DELAY"] = "0"
        env["DYLD_INSERT_LIBRARIES"] = os.path.abspath("build/discord_bridge.dylib")

        fake_wine = os.path.join(tmpdir, "wine")
        subprocess.run(["cc", "-x", "c", "-o", fake_wine, "-"], input=b"#include <unistd.h>\nint main(){ sleep(10); return 0; }\n", check=True)
        proc = subprocess.Popen([fake_wine], env=env)
        try:
            client, _ = server.accept()
            client.settimeout(6.0)

            op, length = struct.unpack("<II", client.recv(8))
            assert op == 0
            client.recv(length)

            # Larger than the bridge's 4095-byte response buffer.
            oversized = b"x" * 6000
            client.sendall(struct.pack("<II", 1, len(oversized)) + oversized)

            op, length = struct.unpack("<II", client.recv(8))
            assert op == 1, f"Expected SET_ACTIVITY after oversized frame, got opcode {op}"
            activity = json.loads(client.recv(length).decode("utf-8"))
            assert activity.get("cmd") == "SET_ACTIVITY"

            response = json.dumps({"cmd": "SET_ACTIVITY", "evt": None, "data": {}}).encode("utf-8")
            client.sendall(struct.pack("<II", 1, len(response)) + response)

            # Leftover payload bytes used to be read as the next header, which
            # closed the connection. It should now stay open and idle.
            client.settimeout(2.0)
            try:
                trailing = client.recv(1)
            except socket.timeout:
                trailing = None
            assert trailing is None, "connection closed after an oversized frame"
            print("  ok    oversized frame drained, stream stays aligned")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
            server.close()

def test_invalid_ids_fall_back():
    def read_n(sock, size):
        data = b""
        while len(data) < size:
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise EOFError("peer closed early")
            data += chunk
        return data

    with tempfile.TemporaryDirectory(dir="/tmp") as tmpdir:
        sock_path = os.path.join(tmpdir, "discord-ipc-0")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock_path)
        server.listen(1)
        server.settimeout(6.0)

        steam_apps = os.path.join(tmpdir, "Library", "Application Support", "Steam", "steamapps")
        os.makedirs(steam_apps, exist_ok=True)
        with open(os.path.join(steam_apps, "appmanifest_205100.acf"), "w") as f:
            f.write('"AppState"\n{\n\t"appid"\t\t"205100"\n\t"name"\t\t"Dishonored"\n}\n')

        env = dict(os.environ)
        env["HOME"] = tmpdir
        env["NOTPROTON_DISCORD_SOCKET_DIR"] = tmpdir
        env["STEAM_COMPAT_APP_ID"] = "205100"
        env["DISCORD_RPC_MODE"] = "fallback"
        env["DISCORD_RPC_FALLBACK_DELAY"] = "0"
        env["DISCORD_RPC_STEAM_APPID"] = "../evil"
        env["DISCORD_RPC_CLIENT_ID"] = '123"bad'
        env["DYLD_INSERT_LIBRARIES"] = os.path.abspath("build/discord_bridge.dylib")

        fake_wine = os.path.join(tmpdir, "wine")
        subprocess.run(["cc", "-x", "c", "-o", fake_wine, "-"], input=b"#include <unistd.h>\nint main(){ sleep(10); return 0; }\n", check=True)
        proc = subprocess.Popen([fake_wine], env=env)
        try:
            client, _ = server.accept()
            client.settimeout(6.0)

            op, length = struct.unpack("<II", read_n(client, 8))
            assert op == 0
            handshake = json.loads(read_n(client, length).decode("utf-8"))
            assert handshake["client_id"] == "1508914471433928824", handshake

            ready = json.dumps({"cmd": "DISPATCH", "evt": "READY", "data": {}}).encode("utf-8")
            client.sendall(struct.pack("<II", 1, len(ready)) + ready)

            op, length = struct.unpack("<II", read_n(client, 8))
            assert op == 1
            activity = json.loads(read_n(client, length).decode("utf-8"))["args"]["activity"]
            assert activity["name"] == "Dishonored", activity
            assert "/205100/" in activity["assets"]["large_image"], activity
            print("  ok    invalid AppID and client ID fall back to safe values")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
            server.close()

def main():
    test_game("205100", "Dishonored")
    test_game("312520", "Rain World")
    test_game("632360", "Risk of Rain 2")
    # Test overrides
    test_game("205100", "Dishonored (Custom Mod)", extra_env={"NOTPROTON_DISCORD_TITLE": "Dishonored (Custom Mod)", "NOTPROTON_DISCORD_FORCE_AUTO": "1"})
    test_game("205100", "Dishonored", extra_env={"NOTPROTON_DISCORD_STATE": "Stealth Run", "NOTPROTON_DISCORD_FORCE_AUTO": "1"}, expected_state="Stealth Run")
    test_game(None, "Dishonored", extra_env={"NOTPROTON_DISCORD_APPID": "205100", "NOTPROTON_DISCORD_FORCE_AUTO": "1"})
    # Test art options
    test_game("205100", "Dishonored", extra_env={"NOTPROTON_DISCORD_ART": "header", "NOTPROTON_DISCORD_FORCE_AUTO": "1"}, expected_art_substr="header.jpg")
    test_game("205100", "Dishonored", extra_env={"NOTPROTON_DISCORD_ART": "logo", "NOTPROTON_DISCORD_FORCE_AUTO": "1"}, expected_art_substr="logo.png")
    test_game("205100", "Dishonored", extra_env={"NOTPROTON_DISCORD_ART": "icon", "NOTPROTON_DISCORD_FORCE_AUTO": "1"}, expected_art_substr="steamcommunity/public/images/apps/205100/")
    # Test hashed library assets (newer apps 404 on the legacy flat URL)
    H1, H2, H3 = "46dde62ef4c7f12193b0fbb56d7a5a553ec68ec2", "2115f81764d926edd8bf36ad837495c2adce1f10", "7d4ab50bd6073a912094cb2b17d0617415e002d3"
    hashed = (f"{H1}/logo.png", f"{H2}/library_capsule.jpg", f"{H3}/library_header.jpg")
    test_game("4150720", "Hashed Game", extra_env={"DISCORD_RPC_ARTWORK": "logo", "DISCORD_RPC_MODE": "fallback"}, expected_art_substr=f"/4150720/{H1}/logo.png", hashed_assets=hashed)
    test_game("4150720", "Hashed Game", extra_env={"DISCORD_RPC_MODE": "fallback"}, expected_art_substr=f"/4150720/{H2}/library_capsule_2x.jpg", hashed_assets=hashed)
    test_game("4150720", "Hashed Game", extra_env={"DISCORD_RPC_ARTWORK": "header", "DISCORD_RPC_MODE": "fallback"}, expected_art_substr=f"/4150720/{H3}/library_header.jpg", hashed_assets=hashed)
    test_game("4150720", "Hashed Game", extra_env={"DISCORD_RPC_ARTWORK": "hero", "DISCORD_RPC_MODE": "fallback"}, expected_art_substr="/4150720/library_hero.jpg", hashed_assets=hashed)
    test_game("4150720", "Hashed Game", extra_env={"DISCORD_RPC_MODE": "fallback"}, expected_art_substr=f"/4150720/{H1}/library_600x900_2x.jpg", hashed_assets=(f"{H1}/library_600x900.jpg", f"{H2}/library_capsule.jpg"))
    # Test new direct DISCORD_RPC_* names & install folder fallback
    test_game("205100", "Dishonored (Mod)", extra_env={"DISCORD_RPC_GAME_NAME": "Dishonored (Mod)", "DISCORD_RPC_MODE": "fallback", "DISCORD_RPC_SUBTITLE": "Co-op", "DISCORD_RPC_ARTWORK": "logo"}, expected_state="Co-op", expected_art_substr="logo.png")
    test_game(None, "My Non-Steam Game", extra_env={"STEAM_COMPAT_INSTALL_PATH": "/Users/test/Games/My Non-Steam Game", "DISCORD_RPC_MODE": "fallback"}, expected_art_substr=None)
    # Test details fallback on ERROR response
    test_details_fallback()
    # Test external libraryfolders.vdf, custom client_id, and binary shortcuts.vdf
    test_external_library_and_shortcuts()
    # Test small_image in config.conf, empty omission, and DISCORD_RPC_SMALL_IMAGE override
    test_config_conf('small_image =\nmode = fallback\n', expected_small_image=None)
    test_config_conf('small_image = https://example.com/badge.png\nmode = fallback\n', expected_small_image="https://example.com/badge.png")
    test_config_conf('small_image = https://example.com/badge.png\nmode = fallback\n', extra_env={"DISCORD_RPC_SMALL_IMAGE": "custom_asset_key"}, expected_small_image="custom_asset_key")
    test_config_conf('small_image = https://example.com/badge.png\nmode = fallback\n', extra_env={"DISCORD_RPC_SMALL_IMAGE": ""}, expected_small_image=None)
    # Test large_image_override in config.conf and DISCORD_RPC_LARGE_IMAGE_OVERRIDE override
    test_config_conf('large_image_override = https://example.com/cover.png\nmode = fallback\n', expected_art_substr="https://example.com/cover.png")
    test_config_conf('large_image_override = https://example.com/cover.png\nmode = fallback\n', extra_env={"DISCORD_RPC_LARGE_IMAGE_OVERRIDE": "custom_large_key"}, expected_art_substr="custom_large_key")
    test_config_conf('large_image_override = https://example.com/cover.png\nmode = fallback\n', extra_env={"DISCORD_RPC_LARGE_IMAGE_OVERRIDE": ""}, expected_art_substr="library_600x900.jpg")
    # Test power-user options: small_text, large_text, show_timer=false
    test_config_conf('small_image = badge\nmode = fallback\nshow_timer = false\n', extra_env={"DISCORD_RPC_SMALL_TEXT": "NotProton", "DISCORD_RPC_LARGE_TEXT": "Custom Tooltip", "DISCORD_RPC_SHOW_TIMER": "false"}, expected_small_image="badge")
    # Test config.conf defaults, empty subtitle omission, and env override
    test_config_conf('subtitle = "Gaming on Mac"\nartwork = header\nmode = fallback\n', expected_state="Gaming on Mac", expected_art_substr="header.jpg")
    test_config_conf('subtitle =\nmode = fallback\n', expected_state=None)
    test_config_conf('subtitle = Global Subtext\nmode = fallback\n', extra_env={"DISCORD_RPC_SUBTITLE": "Per-Game Override"}, expected_state="Per-Game Override")
    # Test boolean spellings are case-insensitive in config.conf and env
    test_config_conf('mode = fallback\nshow_timer = FALSE\n', expected_timer=False)
    test_config_conf('mode = fallback\nshow_timer = TRUE\n', expected_timer=True)
    test_config_conf('mode = fallback\n', extra_env={"DISCORD_RPC_SHOW_TIMER": "FALSE"}, expected_timer=False)
    # Test native RPC handoff pauses fallback and resumes when the native connection drops
    test_native_rpc_handoff_resume()
    # Test oversized responses do not desync the frame stream
    test_oversized_frame_keeps_stream_aligned()
    # Test invalid AppID / client ID overrides are ignored
    test_invalid_ids_fall_back()
    # Test non-ASCII titles survive JSON escaping
    test_game("999777", "Pokémon Café", extra_env={"DISCORD_RPC_MODE": "fallback"})
    # Test disabled flags (both new and legacy)
    test_disabled({"DISCORD_RPC_DISABLE": "1"})
    test_disabled({"DISCORD_RPC_MODE": "native_only"})
    test_disabled({"NOTPROTON_DISCORD_DISABLE": "1"})
    test_disabled({"NOTPROTON_DISCORD_DISABLE_AUTO": "1"})
    print("==> Auto-Presence test suite passed successfully!")

if __name__ == "__main__":
    main()
