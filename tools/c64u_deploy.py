#!/usr/bin/env python3
"""Deploy and DMA-run icebridge.prg on a Commodore 64 Ultimate via FTP + REST API."""
import argparse
import ftplib
import json
import os
import socket
import urllib.parse
import urllib.request
from pathlib import Path

MODEM_CATEGORY = "Modem Settings"
DESIRED_MODEM = {
    "Modem Interface": ("ACIA / SwiftLink", ("acia", "swiftlink")),
    "ACIA (6551) Mapping": ("DE00/NMI", ("de00",)),
    "Hardware Mode": ("SwiftLink", ("swiftlink",)),
}


def detect_lan_ip(target_ip: str) -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((target_ip, 80))
        return s.getsockname()[0]


def api_request(host: str, method: str, path: str, password: str = ""):
    url = f"http://{host}{path}"
    req = urllib.request.Request(url, method=method)
    if password:
        req.add_header("X-Password", password)
    with urllib.request.urlopen(req, timeout=5) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, json.loads(raw) if raw.strip().startswith("{") else raw


def get_modem_config(host: str, password: str) -> dict:
    path = "/v1/configs/" + urllib.parse.quote(MODEM_CATEGORY)
    _, data = api_request(host, "GET", path, password)
    if isinstance(data, dict) and MODEM_CATEGORY in data:
        return data[MODEM_CATEGORY]
    return data if isinstance(data, dict) else {}


def _resolve_option(meta, preferred: str, hints: tuple[str, ...]) -> str:
    if isinstance(meta, dict) and isinstance(meta.get("values"), list):
        values = [str(v) for v in meta["values"]]
        if preferred in values:
            return preferred
        for v in values:
            low = v.lower()
            if all(h in low for h in hints):
                return v
    return preferred


def configure_modem(host: str, password: str, save_to_flash: bool = False):
    try:
        items = get_modem_config(host, password)
    except Exception as e:
        print(f"[WARN] Could not read {MODEM_CATEGORY} via REST ({e})")
        return

    changed = []
    for item_name, (preferred, hints) in DESIRED_MODEM.items():
        if item_name not in items:
            continue
        meta = items[item_name]
        current = meta.get("current") if isinstance(meta, dict) else meta
        target = _resolve_option(meta, preferred, hints)

        if str(current) == str(target):
            print(f"[C64U] {item_name}: already '{current}'")
            continue

        cat_q = urllib.parse.quote(MODEM_CATEGORY, safe="")
        item_q = urllib.parse.quote(item_name, safe="")
        val_q = urllib.parse.urlencode({"value": target})
        status, body = api_request(host, "PUT", f"/v1/configs/{cat_q}/{item_q}?{val_q}", password)
        print(f"[C64U] Set {item_name}: '{current}' -> '{target}' (HTTP {status})")
        if isinstance(body, dict) and body.get("errors"):
            print(f"[WARN] API errors: {body['errors']}")
        changed.append(item_name)

    if save_to_flash and changed:
        status, _ = api_request(host, "PUT", "/v1/configs:save_to_flash", password)
        print(f"[C64U] Saved config to flash (HTTP {status})")
    elif not changed:
        print("[C64U] Modem Settings already configured for SwiftLink @ $DE00.")


def check_modem_config(host: str, password: str):
    try:
        data = get_modem_config(host, password)
        print(f"[C64U] {MODEM_CATEGORY}:", json.dumps(data, indent=2))
    except Exception as e:
        print(f"[WARN] Could not read {MODEM_CATEGORY} via REST ({e})")


def ftp_upload(host: str, local_prg: Path, remote_dir: str, password: str = "") -> str:
    remote_path = f"{remote_dir.rstrip('/')}/{local_prg.name}"
    with ftplib.FTP(host, timeout=10) as ftp:
        ftp.login("anonymous", password or "ice-bridge")
        for part in [p for p in remote_dir.strip("/").split("/") if p]:
            try:
                ftp.cwd(part)
            except ftplib.error_perm:
                ftp.mkd(part)
                ftp.cwd(part)
        with local_prg.open("rb") as f:
            ftp.storbinary(f"STOR {local_prg.name}", f)
    print(f"[FTP] Uploaded {local_prg} -> {remote_path}")
    return remote_path


def run_prg(host: str, remote_path: str, password: str = ""):
    q = urllib.parse.urlencode({"file": remote_path})
    status, body = api_request(host, "PUT", f"/v1/runners:run_prg?{q}", password)
    print(f"[C64U] PUT /v1/runners:run_prg -> HTTP {status} {body}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--c64u", default=os.environ.get("C64U_IP", "10.0.0.89"))
    p.add_argument("--password", default=os.environ.get("C64U_PASSWORD", ""))
    p.add_argument("--prg", default="build/icebridge.prg")
    p.add_argument("--remote-dir", default="/SD/ice-bridge")
    p.add_argument("--print-lan-ip", action="store_true")
    p.add_argument("--check-modem", action="store_true")
    p.add_argument("--configure-modem", action="store_true")
    p.add_argument("--save-config", action="store_true")
    args = p.parse_args()

    if args.print_lan_ip:
        print(detect_lan_ip(args.c64u))
        return

    if args.configure_modem:
        configure_modem(args.c64u, args.password, save_to_flash=args.save_config)
    elif args.check_modem:
        check_modem_config(args.c64u, args.password)

    remote_path = ftp_upload(args.c64u, Path(args.prg), args.remote_dir, args.password)
    run_prg(args.c64u, remote_path, args.password)


if __name__ == "__main__":
    main()
