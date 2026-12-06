#!/usr/bin/env python3
"""
HelmHub ACX | Termux Local VIP Server Bridge + Crash Watchdog (Android)
Listens on http://127.0.0.1:18492 (zero external pip dependencies).
"""

import argparse
import json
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
WATCHDOG_DEFAULT_TIMEOUT = 120.0
WATCHDOG_RETRY_GAP = 75.0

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
}


def build_roblox_uri(place_id: str, link_code: str, share_code: str) -> str:
    if re.match(r"^[A-Za-z0-9_-]{8,64}$", share_code):
        return f"roblox://navigation/share_links?code={share_code}&type=Server"
    if re.match(r"^\d{5,20}$", place_id) and re.match(r"^[A-Za-z0-9_-]{6,64}$", link_code):
        return f"roblox://experiences/start?placeId={place_id}&linkCode={link_code}"
    return ""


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


def launch_android_uri(uri: str, delay_sec: float = 0.0, source: str = "join-vip") -> bool:
    if delay_sec > 0:
        print(f"[VIP Bridge] ({source}) Cho {delay_sec:.1f}s de Roblox dong phien cu an toan (tranh crash)...")
        time.sleep(delay_sec)

    commands = []
    if shutil.which("termux-open-url"):
        commands.append(["termux-open-url", uri])
    if shutil.which("am"):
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
    if shutil.which("xdg-open"):
        commands.append(["xdg-open", uri])

    for cmd in commands:
        try:
            res = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=8,
                text=True,
            )
            err_txt = (res.stderr or "").strip()
            if res.returncode == 0 and "Error:" not in err_txt and "Exception" not in err_txt:
                print(f"[VIP Bridge] ({source}) Launched via {cmd[0]} -> {uri}")
                return True
        except Exception:
            continue

    print(f"[VIP Bridge] ({source}) ERROR: Khong mo duoc URI tren thiet bi nay: {uri}")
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

                with STATE_LOCK:
                    if now > STATE["last_heartbeat_at"]:
                        STATE["last_heartbeat_at"] = now
                    if uri:
                        was_armed = STATE["armed"]
                        STATE["target_uri"] = uri
                        STATE["place_id"] = place_id
                        STATE["link_code"] = link_code
                        STATE["share_code"] = share_code
                        STATE["armed"] = True
                        if not was_armed:
                            print("[VIP Bridge] Da dong bo Link VIP tu Script -> san sang bao ve AFK!")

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
                with STATE_LOCK:
                    STATE["target_uri"] = uri
                    STATE["place_id"] = place_id
                    STATE["link_code"] = link_code
                    STATE["share_code"] = share_code
                    STATE["armed"] = True
                    STATE["last_heartbeat_at"] = now + delay_sec + 30.0
                    if (now - STATE["last_launch_at"]) < DEBOUNCE_SEC:
                        self.send_json(200, {"ok": True, "status": "OK_DEBOUNCED", "uri": uri})
                        return
                    STATE["last_launch_at"] = now

                threading.Thread(
                    target=launch_android_uri,
                    args=(uri, delay_sec, "join-vip"),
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
        with STATE_LOCK:
            if not STATE["armed"] or not STATE["target_uri"]:
                continue
            elapsed = now - STATE["last_heartbeat_at"]
            since_wd = now - STATE["last_watchdog_launch_at"]
            if elapsed >= timeout_sec and since_wd >= WATCHDOG_RETRY_GAP:
                uri_to_launch = STATE["target_uri"]
                STATE["last_heartbeat_at"] = now + 30.0
                STATE["last_watchdog_launch_at"] = now
                STATE["last_launch_at"] = now

        if uri_to_launch:
            print(f"[Watchdog] Khong nhan heartbeat > {int(timeout_sec)}s (Vang game / Disconnect) -> Mo lai VIP!")
            launch_android_uri(uri_to_launch, 0.0, "watchdog")


def main() -> None:
    parser = argparse.ArgumentParser(description="HelmHub ACX Termux VIP Bridge")
    parser.add_argument("--port", type=int, default=PORT, help="Local port (default: 18492)")
    parser.add_argument("--timeout", type=float, default=WATCHDOG_DEFAULT_TIMEOUT, help="Heartbeat timeout sec (default: 120)")
    parser.add_argument("--no-watchdog", action="store_true", help="Disable auto-relaunch on missed heartbeat")
    args = parser.parse_args()

    acquire_termux_wakelock()

    if not args.no_watchdog and args.timeout > 0:
        threading.Thread(target=watchdog_loop, args=(args.timeout,), daemon=True).start()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), VipBridgeHandler)
    print("==============================================================")
    print("  HelmHub ACX | Termux VIP Server Bridge v2 (Anti-Crash)")
    print(f"  Listening on http://127.0.0.1:{args.port}")
    if not args.no_watchdog:
        print(f"  Crash/Disconnect Watchdog: ON (timeout {int(args.timeout)}s)")
    else:
        print("  Crash/Disconnect Watchdog: OFF")
    print("  Giu Termux chay ngam khi treo Delta Mobile 1 Acc VIP trong.")
    print("==============================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[VIP Bridge] Stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
