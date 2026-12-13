#!/usr/bin/env python3
"""HelmHub Termux VIP Server Bridge v3.3 (Join VIP from Script + Out-of-Game Rejoin)."""

import argparse, json, os, re, shutil, signal, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen

VERSION = "3.3"
PORT = 18492
DEBOUNCE_SEC = 18.0
DEFAULT_JOIN_DELAY_SEC = 3.0
WATCHDOG_DEFAULT_TIMEOUT = 120.0
WATCHDOG_RUN_MODE_TIMEOUT = 240.0
CRASH_CONFIRM_DELAY_SEC = 20.0
WATCHDOG_RETRY_GAP = 45.0
WATCHDOG_MAX_GAP = 600.0
WATCHDOG_MAX_FAILS = 8
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".vip_bridge_state.json")

STATE_LOCK = threading.Lock()
STATE = {
    "target_uri": "", "place_id": "", "link_code": "", "share_code": "",
    "armed": False, "in_game": None, "in_vip": False, "last_mode": "",
    "last_launch_at": 0.0, "last_heartbeat_at": 0.0, "last_watchdog_launch_at": 0.0,
    "package_name": "", "force_stop": False, "crash_only": False,
    "watchdog_fails": 0, "saw_process_alive": False, "alive_streak": 0,
}


def parse_bool_flag(raw: str):
    low = (raw or "").strip().lower()
    return True if low in ("1", "true", "yes") else (False if low in ("0", "false", "no") else None)


def is_android_app_running(package_name: str) -> bool:
    pkg = (package_name or "").strip() or "com.roblox.client"
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as fh:
                    argv0 = fh.read().split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()
                if argv0 == pkg or argv0.startswith(pkg + ":"):
                    return True
            except OSError:
                continue
    except OSError:
        pass
    my_pid = str(os.getpid())
    for cmd in (["pidof", pkg], ["pgrep", "-f", f"(^|/|:){re.escape(pkg)}(:|$)"]):
        exe = shutil.which(cmd[0])
        if exe:
            try:
                res = subprocess.run([exe] + cmd[1:], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3, text=True, errors="replace")
                if res.returncode == 0 and any(t.isdigit() and t != my_pid for t in (res.stdout or "").split()):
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
    m = re.search(r"[?&]code=([A-Za-z0-9_-]{8,64})", text)
    if m:
        return "", "", m.group(1)
    mp = re.search(r"(?:games/|placeId=)(\d{5,20})", text)
    ml = re.search(r"(?:privateServerLinkCode|linkCode)=([A-Za-z0-9_-]{6,64})", text)
    if mp and ml:
        return mp.group(1), ml.group(1), ""
    return ("", "", text) if re.match(r"^[A-Za-z0-9_-]{8,64}$", text) else ("", "", "")


def save_persisted_state(place_id: str, link_code: str, share_code: str, target_uri: str) -> None:
    if not target_uri:
        return
    tmp = STATE_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"place_id": place_id, "link_code": link_code, "share_code": share_code, "target_uri": target_uri}, fh)
        os.replace(tmp, STATE_FILE)
    except Exception:
        pass


def clear_persisted_state() -> None:
    for path in (STATE_FILE, STATE_FILE + ".tmp"):
        try:
            if os.path.exists(path):
                os.remove(path)
        except Exception:
            pass


def load_persisted_state() -> dict:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) and d.get("target_uri") else {}
    except Exception:
        return {}


def launch_android_uri(uri: str, delay_sec: float = 0.0, source: str = "join-vip", package_name: str = "", force_stop: bool = False) -> bool:
    if delay_sec > 0:
        time.sleep(delay_sec)
    pkg = (package_name or "").strip() or "com.roblox.client"
    if force_stop:
        for kcmd in (["am", "force-stop", pkg], ["rish", "-c", f"am force-stop {pkg}"], ["su", "-c", f"am force-stop {pkg}"]):
            if shutil.which(kcmd[0]):
                try:
                    subprocess.run(kcmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
                except Exception:
                    pass
        time.sleep(1.0)
    cmds = []
    if shutil.which("am"):
        if package_name:
            cmds.append(["am", "start", "--user", "0", "-a", "android.intent.action.VIEW", "-f", "0x14000000", "-p", package_name, "-d", uri])
        cmds.append(["am", "start", "--user", "0", "-a", "android.intent.action.VIEW", "-f", "0x14000000", "-d", uri])
        cmds.append(["am", "start", "-a", "android.intent.action.VIEW", "-f", "0x14000000", "-d", uri])
    if shutil.which("termux-open-url"):
        cmds.append(["termux-open-url", uri])
    for cmd in cmds:
        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8, text=True, errors="replace")
            low = ((res.stdout or "") + "\n" + (res.stderr or "")).lower()
            delivered = ("brought to the front" in low) or ("intent has been delivered" in low)
            if delivered or (res.returncode == 0 and "error:" not in low and "exception" not in low and "not started" not in low and "unable to resolve" not in low):
                print(f"[VIP Bridge] ({source}) -> {uri}")
                return True
        except Exception:
            continue
    print(f"[VIP Bridge] ({source}) ERROR: Khong mo duoc URI: {uri}")
    return False


class QuietServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError, BrokenPipeError)):
            print(f"[VIP Bridge] Connection error {client_address}: {sys.exc_info()[1]}")


class VipBridgeHandler(BaseHTTPRequestHandler):
    timeout = 10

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
        except OSError:
            pass

    def do_GET(self) -> None:
        try:
            host = (self.headers.get("Host") or "").split(":")[0].strip().lower()
            if self.headers.get("Origin") or host not in ("127.0.0.1", "localhost", ""):
                self.send_json(403, {"ok": False, "error": "Forbidden"})
                return
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query, keep_blank_values=True)
            first = lambda k: (qs.get(k, [""])[0] or "").strip()

            if parsed.path == "/health":
                self.send_json(200, {"ok": True, "status": "OK", "platform": "termux", "version": VERSION, "pid": os.getpid()})
                return

            if parsed.path == "/status":
                now = time.monotonic()
                with STATE_LOCK:
                    hb, la = STATE["last_heartbeat_at"], STATE["last_launch_at"]
                    snap = {
                        "ok": True, "version": VERSION, "pid": os.getpid(),
                        "armed": STATE["armed"], "in_game": STATE["in_game"], "in_vip": STATE["in_vip"],
                        "last_mode": STATE["last_mode"], "crash_only": STATE["crash_only"],
                        "target_uri": STATE["target_uri"],
                        "last_heartbeat_ago_sec": round(now - hb, 1) if hb > 0 else None,
                        "last_launch_ago_sec": round(now - la, 1) if la > 0 else None,
                        "watchdog_fails": STATE["watchdog_fails"],
                    }
                self.send_json(200, snap)
                return

            if parsed.path == "/heartbeat":
                if first("stop") == "1":
                    clear_vip = (first("clear") == "1")
                    with STATE_LOCK:
                        STATE.update(armed=False, in_game=None, in_vip=False, last_mode="", saw_process_alive=False, alive_streak=0, watchdog_fails=0)
                        if clear_vip:
                            STATE.update(target_uri="", place_id="", link_code="", share_code="")
                    if clear_vip:
                        clear_persisted_state()
                    print("[VIP Bridge] Disarmed (stop=1).")
                    self.send_json(200, {"ok": True, "status": "STOPPED"})
                    return
                pid, lcode, scode, mode = first("placeId"), first("linkCode"), first("shareCode"), first("mode").lower()
                in_vip, in_game = parse_bool_flag(first("inVip")), parse_bool_flag(first("inGame"))
                uri, now, saved_uri, armed_now = build_roblox_uri(pid, lcode, scode), time.monotonic(), "", False
                cleared_empty = (not uri) and ("linkCode" in qs or "shareCode" in qs)
                with STATE_LOCK:
                    STATE["watchdog_fails"] = 0
                    STATE["in_game"] = True if in_game is None else in_game
                    if in_vip is not None: STATE["in_vip"] = in_vip
                    if mode: STATE["last_mode"] = mode
                    if now > STATE["last_heartbeat_at"]: STATE["last_heartbeat_at"] = now
                    if uri:
                        armed_now = not STATE["armed"]
                        if uri != STATE["target_uri"]: saved_uri = uri
                        STATE.update(target_uri=uri, place_id=pid, link_code=lcode, share_code=scode, armed=True)
                    elif cleared_empty:
                        STATE.update(target_uri="", place_id="", link_code="", share_code="", armed=False)
                if cleared_empty:
                    clear_persisted_state()
                elif saved_uri:
                    save_persisted_state(pid, lcode, scode, saved_uri)
                if armed_now: print("[VIP Bridge] Da dong bo Link VIP tu Script.")
                self.send_json(200, {"ok": True, "status": "OK"})
                return

            if parsed.path == "/join-vip":
                if first("force") != "1":
                    if parse_bool_flag(first("inVip")) is True:
                        self.send_json(200, {"ok": False, "status": "SKIPPED_IN_VIP"})
                        return
                    with STATE_LOCK:
                        if STATE["crash_only"] and (first("mode").lower() or STATE["last_mode"]) not in ("", "overworld", "lobby"):
                            self.send_json(200, {"ok": False, "status": "SKIPPED_CRASH_ONLY"})
                            return
                pid, lcode, scode = first("placeId"), first("linkCode"), first("shareCode")
                try: delay_sec = max(0.0, min(10.0, float(first("delay")))) if first("delay") != "" else DEFAULT_JOIN_DELAY_SEC
                except ValueError: delay_sec = DEFAULT_JOIN_DELAY_SEC
                # Chỉ dùng đúng Link VIP do script gửi lên ở request này, tuyệt đối không tự bịa/lấy link cũ khác
                uri, now = build_roblox_uri(pid, lcode, scode), time.monotonic()
                if not uri:
                    self.send_json(400, {"ok": False, "error": "Missing or invalid VIP link (placeId+linkCode or shareCode) from script"})
                    return
                with STATE_LOCK:
                    STATE.update(target_uri=uri, place_id=pid, link_code=lcode, share_code=scode, armed=True, in_vip=False, in_game=None, last_mode="", last_heartbeat_at=now + delay_sec + 25.0, watchdog_fails=0)
                    pkg, fstop = STATE["package_name"], STATE["force_stop"]
                    debounced = (now - STATE["last_launch_at"]) < DEBOUNCE_SEC
                    if not debounced: STATE["last_launch_at"] = now
                if debounced:
                    self.send_json(200, {"ok": True, "status": "OK_DEBOUNCED", "uri": uri})
                    return
                save_persisted_state(pid, lcode, scode, uri)
                threading.Thread(target=launch_android_uri, args=(uri, delay_sec, "join-vip", pkg, fstop), daemon=True).start()
                self.send_json(200, {"ok": True, "status": "OK", "uri": uri, "delay": delay_sec})
                return

            self.send_json(404, {"ok": False, "error": "Not Found"})
        except OSError:
            return
        except Exception as exc:
            print(f"[VIP Bridge] Error {self.path!r}: {exc}")
            self.send_json(500, {"ok": False, "error": str(exc)})


def _watchdog_loop_inner(timeout_sec: float) -> None:
    while True:
        time.sleep(5.0)
        now = time.monotonic()
        with STATE_LOCK:
            if not STATE["armed"] or not STATE["target_uri"]:
                continue
            pkg = STATE["package_name"] or "com.roblox.client"
        app_alive = is_android_app_running(pkg)
        uri_to_launch, fstop, give_up, fails, trig_hb_at, reason_label = "", False, False, 0, 0.0, ""
        with STATE_LOCK:
            STATE["alive_streak"] = (STATE["alive_streak"] + 1) if app_alive else 0
            if STATE["alive_streak"] >= 2: STATE["saw_process_alive"] = True
            if not STATE["armed"] or not STATE["target_uri"]: continue
            active_timeout = max(timeout_sec, WATCHDOG_RUN_MODE_TIMEOUT) if STATE["last_mode"] not in ("", "overworld", "lobby") else timeout_sec
            hb_at = STATE["last_heartbeat_at"]
            retry_gap = min(WATCHDOG_MAX_GAP, WATCHDOG_RETRY_GAP * (2 ** min(STATE["watchdog_fails"], 5)))
            explicit_out = (hb_at > 0.0 and STATE["in_game"] is False and (now - STATE["last_launch_at"]) >= DEBOUNCE_SEC)
            process_crashed = STATE["saw_process_alive"] and (not app_alive)
            not_in_game = process_crashed or explicit_out or not (hb_at > 0.0 and (now - hb_at) < active_timeout)
            if not_in_game and (now - STATE["last_watchdog_launch_at"]) >= retry_gap:
                if STATE["watchdog_fails"] >= WATCHDOG_MAX_FAILS:
                    STATE["armed"], give_up = False, True
                else:
                    uri_to_launch, trig_hb_at = STATE["target_uri"], hb_at
                    reason_label = "Roblox crash" if process_crashed else ("Roi game" if explicit_out else f"Mat tin hieu > {int(active_timeout)}s")

        if give_up:
            print(f"[Watchdog] Thu lai {WATCHDOG_MAX_FAILS} lan khong thanh -> Tam dung.")
        elif uri_to_launch:
            print(f"[Watchdog] {reason_label} ({pkg}) -> Cho {int(CRASH_CONFIRM_DELAY_SEC)}s xac nhan...")
            time.sleep(CRASH_CONFIRM_DELAY_SEC)
            app_alive2 = is_android_app_running(pkg)
            still_out, still_armed = True, False
            with STATE_LOCK:
                still_armed, now2 = bool(STATE["armed"] and STATE["target_uri"]), time.monotonic()
                active_t2 = max(timeout_sec, WATCHDOG_RUN_MODE_TIMEOUT) if STATE["last_mode"] not in ("", "overworld", "lobby") else timeout_sec
                hb_at2 = STATE["last_heartbeat_at"]
                if (hb_at2 > trig_hb_at and STATE["in_game"] is not False) or ((now2 - hb_at2) < active_t2 and STATE["in_game"] is True and app_alive2):
                    still_out = False
                if still_out and still_armed:
                    STATE["watchdog_fails"] += 1
                    fails = STATE["watchdog_fails"]
                    fstop = bool(STATE["force_stop"]) and app_alive2
                    STATE.update(last_watchdog_launch_at=now2, last_launch_at=now2, last_heartbeat_at=now2 + 25.0, saw_process_alive=False, alive_streak=0, in_game=None, in_vip=False, last_mode="")
            if still_out and still_armed:
                print(f"[Watchdog] Xac nhan khong o trong game -> Mo lai VIP! ({fails}/{WATCHDOG_MAX_FAILS})")
                launch_android_uri(uri_to_launch, 0.0, "watchdog", pkg, fstop)


def watchdog_loop(timeout_sec: float) -> None:
    while True:
        try:
            _watchdog_loop_inner(timeout_sec)
        except Exception as exc:
            print(f"[Watchdog] Loi: {exc} -> Restart sau 5s")
            time.sleep(5.0)


def bind_server(port: int, allow_replace: bool) -> QuietServer:
    if allow_replace:
        try:
            with urlopen(f"http://127.0.0.1:{port}/health", timeout=1.0) as r:
                old_pid = (json.loads(r.read().decode("utf-8")) or {}).get("pid", 0)
            if isinstance(old_pid, int) and old_pid > 0 and old_pid != os.getpid():
                os.kill(old_pid, signal.SIGTERM)
                time.sleep(0.4)
        except Exception:
            pass
    for i in range(6):
        try:
            return QuietServer(("127.0.0.1", port), VipBridgeHandler)
        except OSError as exc:
            if i < 5: time.sleep(0.25); continue
            print(f"[VIP Bridge] ERROR: Cong {port} dang ban ({exc}). Chay: kill -9 $(pgrep -f vip_bridge)")
            raise SystemExit(1)


def main() -> None:
    p = argparse.ArgumentParser(description="HelmHub Termux VIP Bridge")
    p.add_argument("--port", type=int, default=PORT)
    p.add_argument("--timeout", type=float, default=WATCHDOG_DEFAULT_TIMEOUT)
    p.add_argument("--no-watchdog", action="store_true")
    p.add_argument("--vip", type=str, default="")
    p.add_argument("--auto-arm", action="store_true")
    p.add_argument("--package", type=str, default="")
    p.add_argument("--force-stop", action="store_true")
    p.add_argument("--crash-only", action="store_true")
    p.add_argument("--no-replace", action="store_true")
    args = p.parse_args()

    if shutil.which("termux-wake-lock"):
        try: subprocess.Popen(["termux-wake-lock"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception: pass

    now, status = time.monotonic(), "Cho dong bo Link VIP tu Script..."
    with STATE_LOCK:
        STATE.update(package_name=args.package.strip(), force_stop=bool(args.force_stop), crash_only=bool(args.crash_only))
        saved = {"place_id": "", "link_code": "", "share_code": "", "target_uri": ""}
        if args.vip:
            pid, lc, sc = parse_vip_input(args.vip)
            saved = {"place_id": pid, "link_code": lc, "share_code": sc, "target_uri": build_roblox_uri(pid, lc, sc)}
        elif args.auto_arm:
            saved = load_persisted_state() or saved
        if saved.get("target_uri"):
            STATE.update(place_id=saved.get("place_id", ""), link_code=saved.get("link_code", ""), share_code=saved.get("share_code", ""), target_uri=saved["target_uri"], armed=True, last_heartbeat_at=now)
            if args.vip: save_persisted_state(STATE["place_id"], STATE["link_code"], STATE["share_code"], STATE["target_uri"])
            status = f"ARMED: {STATE['target_uri']}"

    server = bind_server(args.port, not args.no_replace)
    if not args.no_watchdog and args.timeout > 0:
        threading.Thread(target=watchdog_loop, args=(args.timeout,), daemon=True).start()

    print(f"=== HelmHub Termux VIP Bridge v{VERSION} | http://127.0.0.1:{args.port} | {status} ===")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[VIP Bridge] Stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
