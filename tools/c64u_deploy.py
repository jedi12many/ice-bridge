#!/usr/bin/env python3
"""Deploy and DMA-run icebridge.prg on a Commodore 64 Ultimate via FTP + REST API."""
import argparse
import ftplib
import getpass
import json
import os
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MODEM_CATEGORY = "Modem Settings"
DESIRED_MODEM = {
    "Modem Interface": ("ACIA / SwiftLink", ("acia", "swiftlink")),
    "ACIA (6551) Mapping": ("DE00/NMI", ("de00",)),
    "Hardware Mode": ("SwiftLink", ("swiftlink",)),
}


def load_dotenv(path: Path | None = None) -> None:
    """Load KEY=VALUE pairs from .env without overriding existing env vars."""
    candidates = [path] if path else [
        Path.cwd() / ".env",
        Path(__file__).resolve().parent.parent / ".env",
    ]
    env_file = next((p for p in candidates if p and p.is_file()), None)
    if not env_file:
        return
    for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            os.environ.setdefault(key, val)


def resolve_password(cli_password: str, password_file: str) -> str:
    if cli_password:
        return cli_password.strip()
    env_pw = os.environ.get("C64U_PASSWORD", "").strip()
    if env_pw:
        return env_pw
    if password_file:
        p = Path(password_file).expanduser()
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="replace").strip()
        print(f"[WARN] Password file not found: {p}", file=sys.stderr)
    return ""


def detect_lan_ip(target_ip: str) -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((target_ip, 80))
        return s.getsockname()[0]


class C64UClient:
    def __init__(self, host: str, password: str = ""):
        self.host = host
        self.password = password
        self._prompted = False

    def api_request(self, method: str, path: str):
        url = f"http://{self.host}{path}"
        for attempt in range(2):
            req = urllib.request.Request(url, method=method)
            if self.password:
                req.add_header("X-Password", self.password)
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                    return resp.status, json.loads(raw) if raw.strip().startswith("{") else raw
            except urllib.error.HTTPError as e:
                if e.code == 403 and attempt == 0 and not self._prompted and sys.stdin.isatty():
                    self._prompted = True
                    self.password = getpass.getpass(f"[C64U] Password for {self.host}: ").strip()
                    continue
                raise

    def get_modem_config(self) -> dict:
        path = "/v1/configs/" + urllib.parse.quote(MODEM_CATEGORY)
        _, data = self.api_request("GET", path)
        if isinstance(data, dict) and MODEM_CATEGORY in data:
            return data[MODEM_CATEGORY]
        return data if isinstance(data, dict) else {}

    @staticmethod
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

    def configure_modem(self, save_to_flash: bool = False):
        try:
            items = self.get_modem_config()
        except urllib.error.HTTPError as e:
            if e.code == 403:
                print(
                    "[ERROR] C64U rejected credentials (HTTP 403). "
                    "Set C64U_PASSWORD or C64U_PASSWORD_FILE in .env.",
                    file=sys.stderr,
                )
                sys.exit(1)
            print(f"[WARN] Could not read {MODEM_CATEGORY} via REST ({e})")
            return
        except Exception as e:
            print(f"[WARN] Could not read {MODEM_CATEGORY} via REST ({e})")
            return

        changed = []
        for item_name, (preferred, hints) in DESIRED_MODEM.items():
            if item_name not in items:
                continue
            meta = items[item_name]
            current = meta.get("current") if isinstance(meta, dict) else meta
            target = self._resolve_option(meta, preferred, hints)

            if str(current) == str(target):
                print(f"[C64U] {item_name}: already '{current}'")
                continue

            cat_q = urllib.parse.quote(MODEM_CATEGORY, safe="")
            item_q = urllib.parse.quote(item_name, safe="")
            val_q = urllib.parse.urlencode({"value": target})
            status, body = self.api_request("PUT", f"/v1/configs/{cat_q}/{item_q}?{val_q}")
            print(f"[C64U] Set {item_name}: '{current}' -> '{target}' (HTTP {status})")
            if isinstance(body, dict) and body.get("errors"):
                print(f"[WARN] API errors: {body['errors']}")
            changed.append(item_name)

        if save_to_flash and changed:
            status, _ = self.api_request("PUT", "/v1/configs:save_to_flash")
            print(f"[C64U] Saved config to flash (HTTP {status})")
        elif not changed:
            print("[C64U] Modem Settings already configured for SwiftLink @ $DE00.")

    def check_modem_config(self):
        try:
            data = self.get_modem_config()
            print(f"[C64U] {MODEM_CATEGORY}:", json.dumps(data, indent=2))
        except Exception as e:
            print(f"[WARN] Could not read {MODEM_CATEGORY} via REST ({e})")

    def ftp_upload(self, local_prg: Path, remote_dir: str) -> str:
        remote_path = f"{remote_dir.rstrip('/')}/{local_prg.name}"
        with ftplib.FTP(self.host, timeout=10) as ftp:
            ftp.login("anonymous", self.password or "ice-bridge")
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

    def run_prg(self, remote_path: str):
        q = urllib.parse.urlencode({"file": remote_path})
        status, body = self.api_request("PUT", f"/v1/runners:run_prg?{q}")
        print(f"[C64U] PUT /v1/runners:run_prg -> HTTP {status} {body}")


def main():
    load_dotenv()

    p = argparse.ArgumentParser()
    p.add_argument("--c64u", default=os.environ.get("C64U_IP", ""))
    p.add_argument("--password", default="")
    p.add_argument("--password-file", default=os.environ.get("C64U_PASSWORD_FILE", ""))
    p.add_argument("--prg", default="build/icebridge.prg")
    p.add_argument("--remote-dir", default="/SD/ice-bridge")
    p.add_argument("--print-lan-ip", action="store_true")
    p.add_argument("--check-modem", action="store_true")
    p.add_argument("--configure-modem", action="store_true")
    p.add_argument("--save-config", action="store_true")
    args = p.parse_args()

    if not args.c64u:
        print(
            "Error: C64U_IP is not set. Add C64U_IP=<ip> to .env or pass --c64u <ip> "
            "(e.g. make c64u C64U_IP=192.168.1.50).",
            file=sys.stderr,
        )
        sys.exit(2)

    if args.print_lan_ip:
        print(detect_lan_ip(args.c64u))
        return

    password = resolve_password(args.password, args.password_file)
    client = C64UClient(args.c64u, password)

    if args.configure_modem:
        client.configure_modem(save_to_flash=args.save_config)
    elif args.check_modem:
        client.check_modem_config()

    remote_path = client.ftp_upload(Path(args.prg), args.remote_dir)
    client.run_prg(remote_path)


if __name__ == "__main__":
    main()
