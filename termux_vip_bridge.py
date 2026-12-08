#!/usr/bin/env python3
"""
HelmHub ACX | Termux Local VIP Server Bridge + Crash Watchdog (Android)
Listens on http://127.0.0.1:18492 (zero external pip dependencies).
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PORT = 18492
DEBOUNCE_SEC = 18.0
DEFAULT_JOIN_DELAY_SEC = 3.0
WATCHDOG_DEFAULT_TIMEOUT = 60.0
WATCHDOG_RETRY_GAP = 45.0
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".vip_bridge_state.json")

STATE_LOCK = threading.Lock()
STATE = {
    "target_uri": "",
    "place_id": "",
    "link_code": "",
    "share_code": "",
    "armed": False,
    "last_launch_at": 0.0,
    "last_heartbeat_at": 0.0,
    "last_watchdog_launch_at": 0.0,
    "package_name": "",
    "force_stop": False,
}


def build_roblox_uri(place_id: str, link_code: str, share_code: str) -> str:
    if re.match(r"^[A-Za-z0-9_-]{8,64}$", share_code):
        return f"roblox://navigation/share_links?code={share_code}&type=Server"
    if re.match(r"^\d{5,20}$", place_id) and re.match(r"^[A-Za-z0-9_-]{6,64}$", link_code):
        return f"roblox://experiences/start?placeId={place_id}&linkCode={link_code}"
    return ""


def parse_vip_input(raw: str):
    text = (raw or "").strip()
    if not text:
        return "", "", ""
    m_share = re.search(r"[?&]code=([A-Za-z0-9_-]{8,64})", text)
    if m_share:
        return "", "", m_share.group(1)
    m_place = re.search(r"(?:games/|placeId=)(\d{5,20})", text)
    m_link = re.search(r"(?:privateServerLinkCode|linkCode)=([A-Za-z0-9_-]{6,64})", text)
    if m_place and m_link:
        return m_place.group(1), m_link.group(1), ""
    if re.match(r"^[A-Za-z0-9_-]{8,64}$", text):
        return "", "", text
    return "", "", ""


def save_persisted_state(place_id: str, link_code: str, share_code: str, target_uri: str) -> None:
    if not target_uri:
        return
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "place_id": place_id,
                    "link_code": link_code,
                    "share_code": share_code,
                    "target_uri": target_uri,
                },
                fh,
                ensure_ascii=False,
            )
    except Exception:
        pass


def load_persisted_state() -> dict:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and data.get("target_uri"):
            return data
    except Exception:
        pass
    return {}


def acquire_termux_wakelock() -> None:
    if shutil.which("termux-wake-lock"):
        try:
            subprocess.Popen(
                ["termux-wake-lock"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            print("[VIP Bridge] Acquired termux-wake-lock (chong ngu ngam Android).")
        except Exception as exc:
            print(f"[VIP Bridge] Wake-lock warning: {exc}")


def launch_android_uri(
    uri: str,
    delay_sec: float = 0.0,
    source: str = "join-vip",
    package_name: str = "",
    force_stop: bool = False,
) -> bool:
    if delay_sec > 0:
        print(f"[VIP Bridge] ({source}) Cho {delay_sec:.1f}s de Roblox dong phien cu an toan (tranh crash)...")
        time.sleep(delay_sec)

    has_am = shutil.which("am") is not None
    if force_stop and has_am and package_name:
        try:
            subprocess.run(
                ["am", "force-stop", package_name],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=5,
                text=True,
            )
            time.sleep(0.8)
        except Exception:
            pass

    commands = []
    if has_am:
        if package_name:
            commands.append([
                "am", "start", "--user", "0",
                "-a", "android.intent.action.VIEW",
                "-f", "0x14000000",
                "-p", package_name,
                "-d", uri,
            ])
        commands.append([
            "am", "start", "--user", "0",
            "-a", "android.intent.action.VIEW",
            "-f", "0x14000000",
            "-d", uri,
        ])
        commands.append([
            "am", "start",
            "-a", "android.intent.action.VIEW",
            "-f", "0x14000000",
            "-d", uri,
        ])
    if shutil.which("termux-open-url"):
        commands.append(["termux-open-url", uri])
    if shutil.which("xdg-open"):
        commands.append(["xdg-open", uri])

    blocked_hint = False
    for cmd in commands:
        try:
            res = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=8,
                text=True,
            )
            combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
            low = combined.lower()
            if "background" in low or "not started" in low or "permission" in low:
                blocked_hint = True
            failed = (
                res.returncode != 0
                or "error:" in low
                or "exception" in low
                or "activity not started" in low
                or "background activity launch" in low
                or "unable to resolve intent" in low
            )
            if not failed:
                print(f"[VIP Bridge] ({source}) Launched via {cmd[0]} -> {uri}")
                return True
        except Exception:
            continue

    print(f"[VIP Bridge] ({source}) ERROR: Khong mo duoc URI tren thiet bi nay: {uri}")
    if blocked_hint:
        print(
            "[VIP Bridge] GOI Y: Android chan mo app tu nen! Hay bat quyen "
            "'Hien thi tren ung dung khac' (Display over other apps) & Tat toi uu pin cho Termux."
        )
    return False


class VipBridgeHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def send_json(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        try:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            first = lambda key: (qs.get(key, [""])[0] or "").strip()

            if parsed.path == "/health":
                self.send_json(200, {"ok": True, "status": "OK", "platform": "termux"})
                return

            if parsed.path == "/status":
                now = time.monotonic()
                with STATE_LOCK:
                    hb_at = STATE["last_heartbeat_at"]
                    launch_at = STATE["last_launch_at"]
                    snap = {
                        "ok": True,
                        "armed": STATE["armed"],
                        "target_uri": STATE["target_uri"],
                        "last_heartbeat_ago_sec": round(now - hb_at, 1) if hb_at > 0 else None,
                        "last_launch_ago_sec": round(now - launch_at, 1) if launch_at > 0 else None,
                    }
                self.send_json(200, snap)
                return

            if parsed.path == "/heartbeat":
                if first("stop") == "1":
                    with STATE_LOCK:
                        STATE["armed"] = False
                    print("[VIP Bridge] Heartbeat disarmed (Script Unloaded).")
                    self.send_json(200, {"ok": True, "status": "STOPPED"})
                    return

                place_id = first("placeId")
                link_code = first("linkCode")
                share_code = first("shareCode")
                uri = build_roblox_uri(place_id, link_code, share_code)
                now = time.monotonic()

                saved_uri = ""
                with STATE_LOCK:
                    if now > STATE["last_heartbeat_at"]:
                        STATE["last_heartbeat_at"] = now
                    if uri:
                        was_armed = STATE["armed"]
                        changed = uri != STATE["target_uri"]
                        STATE["target_uri"] = uri
                        STATE["place_id"] = place_id
                        STATE["link_code"] = link_code
                        STATE["share_code"] = share_code
                        STATE["armed"] = True
                        if changed:
                            saved_uri = uri
                        if not was_armed:
                            print("[VIP Bridge] Da dong bo Link VIP tu Script -> san sang bao ve AFK!")

                if saved_uri:
                    save_persisted_state(place_id, link_code, share_code, saved_uri)

                self.send_json(200, {"ok": True, "status": "OK"})
                return

            if parsed.path == "/join-vip":
                place_id = first("placeId")
                link_code = first("linkCode")
                share_code = first("shareCode")
                delay_raw = first("delay")
                try:
                    delay_sec = max(0.0, min(10.0, float(delay_raw))) if delay_raw != "" else DEFAULT_JOIN_DELAY_SEC
                except ValueError:
                    delay_sec = DEFAULT_JOIN_DELAY_SEC

                uri = build_roblox_uri(place_id, link_code, share_code)
                if not uri:
                    self.send_json(400, {"ok": False, "error": "Invalid placeId, linkCode, or shareCode"})
                    return

                now = time.monotonic()
                pkg = ""
                fstop = False
                with STATE_LOCK:
                    STATE["target_uri"] = uri
                    STATE["place_id"] = place_id
                    STATE["link_code"] = link_code
                    STATE["share_code"] = share_code
                    STATE["armed"] = True
                    STATE["last_heartbeat_at"] = now + delay_sec + 15.0
                    pkg = STATE["package_name"]
                    fstop = STATE["force_stop"]
                    if (now - STATE["last_launch_at"]) < DEBOUNCE_SEC:
                        self.send_json(200, {"ok": True, "status": "OK_DEBOUNCED", "uri": uri})
                        return
                    STATE["last_launch_at"] = now

                save_persisted_state(place_id, link_code, share_code, uri)
                threading.Thread(
                    target=launch_android_uri,
                    args=(uri, delay_sec, "join-vip", pkg, fstop),
                    daemon=True,
                ).start()
                self.send_json(200, {"ok": True, "status": "OK", "uri": uri, "delay": delay_sec})
                return

            self.send_json(404, {"ok": False, "error": "Not Found"})
        except Exception as exc:
            self.send_json(500, {"ok": False, "error": str(exc)})


def watchdog_loop(timeout_sec: float) -> None:
    while True:
        time.sleep(5.0)
        now = time.monotonic()
        uri_to_launch = ""
        pkg = ""
        fstop = False
        with STATE_LOCK:
            if not STATE["armed"] or not STATE["target_uri"]:
                continue
            elapsed = now - STATE["last_heartbeat_at"]
            since_wd = now - STATE["last_watchdog_launch_at"]
            if elapsed >= timeout_sec and since_wd >= WATCHDOG_RETRY_GAP:
                uri_to_launch = STATE["target_uri"]
                STATE["last_watchdog_launch_at"] = now
                STATE["last_launch_at"] = now
                pkg = STATE["package_name"]
                fstop = STATE["force_stop"]

        if uri_to_launch:
            print(f"[Watchdog] Khong nhan heartbeat > {int(timeout_sec)}s (Vang game / Crash) -> Mo lai VIP!")
            launch_android_uri(uri_to_launch, 0.0, "watchdog", pkg, fstop)


def main() -> None:
    parser = argparse.ArgumentParser(description="HelmHub ACX Termux VIP Bridge")
    parser.add_argument("--port", type=int, default=PORT, help="Local port (default: 18492)")
    parser.add_argument("--timeout", type=float, default=WATCHDOG_DEFAULT_TIMEOUT, help="Heartbeat timeout sec (default: 60)")
    parser.add_argument("--no-watchdog", action="store_true", help="Disable auto-relaunch on missed heartbeat")
    parser.add_argument("--vip", type=str, default="", help="Roblox VIP link or share code to arm immediately at startup")
    parser.add_argument("--auto-arm", action="store_true", help="Auto-arm last saved VIP link on startup")
    parser.add_argument("--package", type=str, default="", help="Optional Android package name (e.g. com.roblox.client)")
    parser.add_argument("--force-stop", action="store_true", help="Run am force-stop on --package before relaunch (root/Shizuku)")
    args = parser.parse_args()

    acquire_termux_wakelock()

    now = time.monotonic()
    startup_status = "Cho dong bo Link VIP tu Script..."
    with STATE_LOCK:
        STATE["package_name"] = (args.package or "").strip()
        STATE["force_stop"] = bool(args.force_stop)
        if args.vip:
            pid, lcode, scode = parse_vip_input(args.vip)
            uri = build_roblox_uri(pid, lcode, scode)
            if uri:
                STATE["place_id"] = pid
                STATE["link_code"] = lcode
                STATE["share_code"] = scode
                STATE["target_uri"] = uri
                STATE["armed"] = True
                STATE["last_heartbeat_at"] = now
                save_persisted_state(pid, lcode, scode, uri)
                startup_status = f"Da nap & ARMED Link VIP tu --vip: {uri}"
            else:
                startup_status = "Canh bao: --vip khong hop le, cho dong bo tu Script."
        elif args.auto_arm:
            saved = load_persisted_state()
            if saved:
                STATE["place_id"] = saved.get("place_id", "")
                STATE["link_code"] = saved.get("link_code", "")
                STATE["share_code"] = saved.get("share_code", "")
                STATE["target_uri"] = saved["target_uri"]
                STATE["armed"] = True
                STATE["last_heartbeat_at"] = now
                startup_status = f"Da khoi phuc & ARMED Link VIP cu: {saved['target_uri']}"

    if not args.no_watchdog and args.timeout > 0:
        threading.Thread(target=watchdog_loop, args=(args.timeout,), daemon=True).start()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), VipBridgeHandler)
    print("==============================================================")
    print("  HelmHub ACX | Termux VIP Server Bridge v2.1 (Anti-Crash)")
    print(f"  Listening on http://127.0.0.1:{args.port}")
    if not args.no_watchdog:
        print(f"  Crash/Disconnect Watchdog: ON (timeout {int(args.timeout)}s, retry {int(WATCHDOG_RETRY_GAP)}s)")
    else:
        print("  Crash/Disconnect Watchdog: OFF")
    print(f"  Status: {startup_status}")
    print("  Nho cap quyen 'Hien thi tren ung dung khac' + Tat toi uu pin cho Termux!")
    print("==============================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[VIP Bridge] Stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
