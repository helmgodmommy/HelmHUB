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
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen

VERSION = "2.9"
PORT = 18492
DEBOUNCE_SEC = 18.0
DEFAULT_JOIN_DELAY_SEC = 3.0
WATCHDOG_DEFAULT_TIMEOUT = 120.0
WATCHDOG_RUN_MODE_TIMEOUT = 240.0
CRASH_CONFIRM_DELAY_SEC = 20.0
WATCHDOG_RETRY_GAP = 45.0
WATCHDOG_MAX_GAP = 600.0
WATCHDOG_MAX_FAILS = 8
ALLOWED_HOSTS = ("127.0.0.1", "localhost")
SUCCESS_HINTS = ("brought to the front", "intent has been delivered")
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".vip_bridge_state.json")
PID_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".vip_bridge.pid")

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
    "watchdog_fails": 0,
    "last_mode": "",
    "crash_only": False,
    "saw_process_alive": False,
}


def is_android_app_running(package_name: str):
    pkg = (package_name or "").strip() or "com.roblox.client"
    for tool_cmd in (["pidof", pkg], ["pgrep", "-f", pkg]):
        exe = shutil.which(tool_cmd[0])
        if not exe:
            continue
        try:
            res = subprocess.run(
                [exe] + tool_cmd[1:],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=3,
                text=True,
                errors="replace",
            )
            out = (res.stdout or "").strip()
            if res.returncode == 0 and any(tok.isdigit() for tok in out.split()):
                return True
        except Exception:
            pass
    return False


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
    tmp_path = STATE_FILE + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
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
        os.replace(tmp_path, STATE_FILE)
    except Exception:
        try:
            os.remove(tmp_path)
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


def force_stop_roblox(package_name: str) -> None:
    pkg = (package_name or "").strip() or "com.roblox.client"
    kill_cmds = []
    if shutil.which("am"):
        kill_cmds.append(["am", "force-stop", pkg])
        kill_cmds.append(["am", "kill", pkg])
    if shutil.which("rish"):
        kill_cmds.append(["rish", "-c", f"am force-stop {pkg}"])
    if shutil.which("su"):
        kill_cmds.append(["su", "-c", f"am force-stop {pkg}"])
    if shutil.which("pkill"):
        kill_cmds.append(["pkill", "-KILL", "-f", pkg])
    for kcmd in kill_cmds:
        try:
            subprocess.run(
                kcmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=4,
                text=True,
                errors="replace",
            )
        except Exception:
            pass
    print(f"[VIP Bridge] Da gui lenh kill Roblox ({pkg}).")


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
    if force_stop:
        force_stop_roblox(package_name)
        time.sleep(1.0)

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
                errors="replace",
            )
            combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
            low = combined.lower()
            delivered = any(hint in low for hint in SUCCESS_HINTS)
            if not delivered and ("background" in low or "not started" in low or "permission" in low):
                blocked_hint = True
            failed = (not delivered) and (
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


class QuietServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        # Mặc định socketserver in nguyên traceback khi client đứt kết nối giữa chừng -> rất ồn trong Termux.
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError, BrokenPipeError)):
            return
        print(f"[VIP Bridge] Loi ket noi {client_address}: {type(exc).__name__}: {exc}")


class VipBridgeHandler(BaseHTTPRequestHandler):
    timeout = 10  # Giải phóng thread nếu client treo giữa chừng

    def log_message(self, fmt: str, *args) -> None:
        return

    def send_json(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
            # Executor đóng kết nối sớm (HttpGet timeout/đổi server) -> bỏ qua, không in traceback.
            pass

    def request_allowed(self) -> bool:
        # Executor (HttpGet/request) không gửi Origin; chặn trang web trong trình duyệt & DNS-rebinding.
        if self.headers.get("Origin"):
            return False
        host = (self.headers.get("Host") or "").split(":")[0].strip().lower()
        return host in ALLOWED_HOSTS or host == ""

    def do_GET(self) -> None:
        try:
            if not self.request_allowed():
                self.send_json(403, {"ok": False, "error": "Forbidden"})
                return
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            first = lambda key: (qs.get(key, [""])[0] or "").strip()

            if parsed.path == "/health":
                self.send_json(200, {"ok": True, "status": "OK", "platform": "termux", "version": VERSION, "pid": os.getpid()})
                return

            if parsed.path == "/status":
                now = time.monotonic()
                with STATE_LOCK:
                    hb_at = STATE["last_heartbeat_at"]
                    launch_at = STATE["last_launch_at"]
                    snap = {
                        "ok": True,
                        "version": VERSION,
                        "pid": os.getpid(),
                        "armed": STATE["armed"],
                        "last_mode": STATE["last_mode"],
                        "target_uri": STATE["target_uri"],
                        "last_heartbeat_ago_sec": round(now - hb_at, 1) if hb_at > 0 else None,
                        "last_launch_ago_sec": round(now - launch_at, 1) if launch_at > 0 else None,
                        "watchdog_fails": STATE["watchdog_fails"],
                    }
                self.send_json(200, snap)
                return

            if parsed.path == "/heartbeat":
                if first("stop") == "1":
                    with STATE_LOCK:
                        STATE["armed"] = False
                        STATE["last_mode"] = ""
                    print("[VIP Bridge] Heartbeat disarmed (Auto-Return OFF / Script Unloaded).")
                    self.send_json(200, {"ok": True, "status": "STOPPED"})
                    return

                place_id = first("placeId")
                link_code = first("linkCode")
                share_code = first("shareCode")
                mode_str = first("mode").lower()
                uri = build_roblox_uri(place_id, link_code, share_code)
                now = time.monotonic()

                saved_uri = ""
                with STATE_LOCK:
                    STATE["watchdog_fails"] = 0
                    if mode_str:
                        STATE["last_mode"] = mode_str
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
                with STATE_LOCK:
                    crash_only = bool(STATE.get("crash_only"))
                    last_mode = str(STATE.get("last_mode") or "")
                is_force = (first("force") == "1")
                if crash_only and not is_force and last_mode not in ("", "overworld", "lobby"):
                    self.send_json(200, {"ok": False, "status": "SKIPPED_CRASH_ONLY"})
                    return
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
                debounced = False
                with STATE_LOCK:
                    STATE["target_uri"] = uri
                    STATE["place_id"] = place_id
                    STATE["link_code"] = link_code
                    STATE["share_code"] = share_code
                    STATE["armed"] = True
                    STATE["last_heartbeat_at"] = now + delay_sec + 15.0
                    STATE["watchdog_fails"] = 0
                    pkg = STATE["package_name"]
                    fstop = STATE["force_stop"]
                    if (now - STATE["last_launch_at"]) < DEBOUNCE_SEC:
                        debounced = True
                    else:
                        STATE["last_launch_at"] = now
                if debounced:
                    self.send_json(200, {"ok": True, "status": "OK_DEBOUNCED", "uri": uri})
                    return

                save_persisted_state(place_id, link_code, share_code, uri)
                threading.Thread(
                    target=launch_android_uri,
                    args=(uri, delay_sec, "join-vip", pkg, fstop),
                    daemon=True,
                ).start()
                self.send_json(200, {"ok": True, "status": "OK", "uri": uri, "delay": delay_sec})
                return

            self.send_json(404, {"ok": False, "error": "Not Found"})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            return
        except Exception as exc:
            print(f"[VIP Bridge] Loi xu ly request {self.path!r}: {type(exc).__name__}: {exc}")
            self.send_json(500, {"ok": False, "error": str(exc)})


def watchdog_loop(timeout_sec: float) -> None:
    # Supervisor: nếu vòng watchdog nội bộ ném lỗi bất ngờ thì in ra rồi chạy lại, không để thread chết im lặng.
    while True:
        try:
            _watchdog_loop_inner(timeout_sec)
        except Exception as exc:
            print(f"[Watchdog] Loi bat ngo: {type(exc).__name__}: {exc} -> khoi dong lai watchdog sau 5s")
            time.sleep(5.0)


def _watchdog_loop_inner(timeout_sec: float) -> None:
    while True:
        time.sleep(5.0)
        now = time.monotonic()
        uri_to_launch = ""
        pkg = ""
        fstop = False
        give_up = False
        fails = 0
        with STATE_LOCK:
            if not STATE["armed"] or not STATE["target_uri"]:
                continue
            pkg = STATE["package_name"] or "com.roblox.client"
        app_alive = is_android_app_running(pkg)
        with STATE_LOCK:
            if app_alive:
                STATE["saw_process_alive"] = True
            if not STATE["armed"] or not STATE["target_uri"]:
                continue
            since_wd = now - STATE["last_watchdog_launch_at"]
            retry_gap = min(WATCHDOG_MAX_GAP, WATCHDOG_RETRY_GAP * (2 ** min(STATE["watchdog_fails"], 5)))
            last_mode = str(STATE.get("last_mode") or "")
            active_timeout = WATCHDOG_RUN_MODE_TIMEOUT if last_mode not in ("", "overworld", "lobby") else timeout_sec
            hb_at = float(STATE.get("last_heartbeat_at") or 0.0)
            heartbeat_fresh = (hb_at > 0.0 and (now - hb_at) < active_timeout)
            crashed_now = (not heartbeat_fresh) and bool(STATE.get("saw_process_alive")) and (not app_alive)
            if crashed_now and since_wd >= retry_gap:
                if STATE["watchdog_fails"] >= WATCHDOG_MAX_FAILS:
                    STATE["armed"] = False
                    give_up = True
                else:
                    uri_to_launch = STATE["target_uri"]
                    pkg = STATE["package_name"] or "com.roblox.client"
                    fstop = True

        if give_up:
            print(f"[Watchdog] Da mo lai {WATCHDOG_MAX_FAILS} lan ma Roblox van crash -> TAM DUNG watchdog.")
        elif uri_to_launch:
            print(f"[Watchdog] Phat hien crash Roblox ({pkg}) -> Cho {int(CRASH_CONFIRM_DELAY_SEC)}s xac nhan roi kill & mo lai VIP...")
            time.sleep(CRASH_CONFIRM_DELAY_SEC)
            still_crashed = not is_android_app_running(pkg)
            still_armed = False
            with STATE_LOCK:
                still_armed = bool(STATE["armed"] and STATE["target_uri"])
                now2 = time.monotonic()
                last_mode2 = str(STATE.get("last_mode") or "")
                active_timeout2 = WATCHDOG_RUN_MODE_TIMEOUT if last_mode2 not in ("", "overworld", "lobby") else timeout_sec
                hb_at2 = float(STATE.get("last_heartbeat_at") or 0.0)
                hb_fresh2 = (hb_at2 > 0.0 and (now2 - hb_at2) < active_timeout2)
                if hb_fresh2:
                    still_crashed = False
                if still_crashed and still_armed:
                    STATE["watchdog_fails"] += 1
                    fails = STATE["watchdog_fails"]
                    STATE["last_watchdog_launch_at"] = now2
                    STATE["last_launch_at"] = STATE["last_watchdog_launch_at"]
                    STATE["saw_process_alive"] = False
            if still_crashed and still_armed:
                print(f"[Watchdog] Xac nhan sau {int(CRASH_CONFIRM_DELAY_SEC)}s van chua mo lai -> Kill Roblox, mo lai & vao VIP! (lan {fails}/{WATCHDOG_MAX_FAILS})")
                launch_android_uri(uri_to_launch, 0.0, "watchdog", pkg, fstop)
            else:
                print("[Watchdog] Roblox da chay lai / con heartbeat trong luc cho 20s -> Huy kill Roblox.")


def read_pid_file() -> int:
    try:
        with open(PID_FILE, "r", encoding="utf-8") as fh:
            return int(fh.read().strip())
    except Exception:
        return 0


def write_pid_file() -> None:
    try:
        tmp = f"{PID_FILE}.tmp.{os.getpid()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
        os.replace(tmp, PID_FILE)
    except Exception:
        pass


def remove_pid_file() -> None:
    try:
        if read_pid_file() == os.getpid():
            os.remove(PID_FILE)
    except Exception:
        pass


def probe_existing_bridge(port: int) -> dict:
    try:
        with urlopen(f"http://127.0.0.1:{port}/health", timeout=1.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def terminate_old_pid(pid: int) -> bool:
    if pid <= 0 or pid == os.getpid():
        return False
    killed = False
    try:
        os.kill(pid, signal.SIGTERM)
        killed = True
    except Exception:
        return False
    time.sleep(0.4)
    sigkill = getattr(signal, "SIGKILL", None)
    if sigkill is not None:
        try:
            os.kill(pid, sigkill)
        except Exception:
            pass
    return killed


def bind_server_with_replace(port: int, allow_replace: bool) -> QuietServer:
    if allow_replace:
        candidates = []
        health = probe_existing_bridge(port)
        if isinstance(health.get("pid"), int) and health["pid"] > 0:
            candidates.append(health["pid"])
        file_pid = read_pid_file()
        if file_pid > 0 and file_pid not in candidates:
            candidates.append(file_pid)
        any_killed = False
        for old_pid in candidates:
            if terminate_old_pid(old_pid):
                print(f"[VIP Bridge] Da tat Bridge cu (PID {old_pid}) de thay bang phien ban moi...")
                any_killed = True
        if any_killed:
            time.sleep(0.35)

    for attempt in range(8):
        try:
            return QuietServer(("127.0.0.1", port), VipBridgeHandler)
        except OSError as exc:
            if attempt < 7:
                time.sleep(0.25)
                continue
            health = probe_existing_bridge(port)
            if health.get("ok"):
                old_ver = health.get("version", "?")
                print(f"[VIP Bridge] ERROR: Cong {port} dang duoc Bridge v{old_ver} su dung ({exc}).")
                print("[VIP Bridge] Chay lenh sau trong Termux de tat han ban cu roi chay lai:")
                print("  kill -9 $(pgrep -f vip_bridge)")
            else:
                print(f"[VIP Bridge] ERROR: Khong mo duoc cong {port} ({exc}). Chay: kill -9 $(pgrep -f vip_bridge)")
            raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="HelmHub ACX Termux VIP Bridge")
    parser.add_argument("--port", type=int, default=PORT, help="Local port (default: 18492)")
    parser.add_argument("--timeout", type=float, default=WATCHDOG_DEFAULT_TIMEOUT, help="Heartbeat timeout sec (default: 120)")
    parser.add_argument("--no-watchdog", action="store_true", help="Disable auto-relaunch on missed heartbeat")
    parser.add_argument("--vip", type=str, default="", help="Roblox VIP link or share code to arm immediately at startup")
    parser.add_argument("--auto-arm", action="store_true", help="Auto-arm last saved VIP link on startup")
    parser.add_argument("--package", type=str, default="", help="Optional Android package name (e.g. com.roblox.client)")
    parser.add_argument("--force-stop", action="store_true", help="Run am force-stop on --package before relaunch (root/Shizuku)")
    parser.add_argument("--crash-only", action="store_true", help="Only relaunch when Roblox crashes; ignore /join-vip requests while in-game")
    parser.add_argument("--no-replace", action="store_true", help="Do not auto-terminate an older bridge holding the port")
    args = parser.parse_args()

    acquire_termux_wakelock()

    now = time.monotonic()
    startup_status = "Cho dong bo Link VIP tu Script..."
    with STATE_LOCK:
        STATE["package_name"] = (args.package or "").strip()
        STATE["force_stop"] = bool(args.force_stop)
        STATE["crash_only"] = bool(args.crash_only)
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

    server = bind_server_with_replace(args.port, allow_replace=not args.no_replace)
    write_pid_file()

    if not args.no_watchdog and args.timeout > 0:
        threading.Thread(target=watchdog_loop, args=(args.timeout,), daemon=True).start()

    print("==============================================================")
    print(f"  HelmHub ACX | Termux VIP Server Bridge v{VERSION} (Anti-Crash)")
    print(f"  Listening on http://127.0.0.1:{args.port} (PID {os.getpid()})")
    if not args.no_watchdog:
        print(f"  Crash/Disconnect Watchdog: ON (timeout {int(args.timeout)}s, run {int(WATCHDOG_RUN_MODE_TIMEOUT)}s, retry {int(WATCHDOG_RETRY_GAP)}s x2, toi da {WATCHDOG_MAX_FAILS} lan)")
    else:
        print("  Crash/Disconnect Watchdog: OFF")
    if args.crash_only:
        print("  Mode: CRASH-ONLY (Chi mo lai khi vang Roblox, bo qua /join-vip khi dang choi)")
    print(f"  Status: {startup_status}")
    print("  Nho cap quyen 'Hien thi tren ung dung khac' + Tat toi uu pin cho Termux!")
    print("==============================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[VIP Bridge] Stopped.")
    finally:
        remove_pid_file()
        server.server_close()


if __name__ == "__main__":
    main()
