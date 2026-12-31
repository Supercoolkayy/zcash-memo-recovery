"""A loopback-only, disposable Zebra + Zallet regtest. Uses the stock command-line interfaces."""

import base64
import hmac
import http.client
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import time
from pathlib import Path

import pexpect

# Public BIP-39 test vector, never a user-supplied seed.
TEST_MNEMONIC = " ".join(["abandon"] * 23 + ["art"])
BRANCH_IDS = [
    "5ba81b19",
    "76b809bb",
    "2bb40e60",
    "f5b9230b",
    "e9ff75a6",
    "c2d6d0b4",
    "c8e71055",
    "4dec4df0",
    "5437f330",
]
_password = secrets.token_hex(32)
_salt = secrets.token_hex(16)
_password_hash = (
    _salt + "$" + hmac.digest(_salt.encode(), _password.encode(), "sha256").hex()
)
AUTH = "Basic " + base64.b64encode(("fixture:" + _password).encode()).decode("ascii")


class RpcError(Exception):
    pass


def rpc(port, wallet, method, *params):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=150)
    headers = {"Content-Type": "application/json"}
    if wallet:
        headers["Authorization"] = AUTH
    try:
        conn.request(
            "POST",
            "/",
            json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}
            ),
            headers,
        )
        resp = conn.getresponse()
        body = resp.read()
        if not body:
            raise RpcError(f"{method}: HTTP {resp.status} empty response")
        try:
            payload = json.loads(body)
        except ValueError:
            raise RpcError(f"{method}: HTTP {resp.status}: {body[:180]!r}") from None
        if payload.get("error") is not None:
            raise RpcError(f"{method}: {payload['error']}")
        return payload["result"]
    finally:
        conn.close()


def wait_for(label, check, timeout=120, interval=0.6):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            result = check()
            if result:
                return result
        except (OSError, RpcError, http.client.HTTPException) as exc:
            last = str(exc)
        time.sleep(interval)
    raise RuntimeError(f"Timed out waiting for {label}. Last RPC error: {last}")


def unused_ports(count):
    sockets = []
    try:
        for _ in range(count):
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            sockets.append(sock)
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


class Stack:
    def __init__(self, binary_dir, work, upgrade="nu6.2"):
        self.bin = Path(binary_dir).resolve()
        if upgrade not in ("nu6.2", "nu7"):
            raise ValueError("Unsupported regtest fixture schedule")
        self.upgrade = upgrade
        self.branch_ids = BRANCH_IDS + (
            ["37a5165b", "77190ad9"] if upgrade == "nu7" else []
        )
        self.upgrade_names = [
            "Overwinter",
            "Sapling",
            "Blossom",
            "Heartwood",
            "Canopy",
            "NU5",
            "NU6",
            "NU6.1",
            "NU6.2",
        ]
        if upgrade == "nu7":
            self.upgrade_names.extend(["NU6.3", "NU7"])
        self.work = Path(work).resolve()
        self.work.mkdir(mode=0o700, parents=True, exist_ok=False)
        self.node_dir = self.work / "node"
        self.node_dir.mkdir()
        self.node_port, self.index_port, self.p2p_port, self.wallet_port = unused_ports(
            4
        )
        self.node_process = self.wallet_process = None
        self.original = self.work / "original"
        self.restored = self.work / "restored"
        self.env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(self.work),
            "NO_COLOR": "1",
            "RAYON_NUM_THREADS": "2",
            "TOKIO_WORKER_THREADS": "4",
        }

    def node(self, method, *params):
        return rpc(self.node_port, False, method, *params)

    def wallet(self, method, *params):
        return rpc(self.wallet_port, True, method, *params)

    def wallet_config(self, directory):
        directory.mkdir(mode=0o700)
        settings = f'''backend = "zebra"
[builder.limits]
orchard_actions = 250
[consensus]
network = "regtest"
regtest_nuparams = {json.dumps([b + ":1" for b in self.branch_ids])}
[database]
[external]
[features]
as_of_version = "0.0.0"
[features.deprecated]
[features.experimental]
[keystore]
[note_management]
[indexer]
validator_address = "127.0.0.1:{self.node_port}"
validator_user = ".."
validator_password = ".."
[indexer.read_state_service]
grpc_address = "127.0.0.1:{self.index_port}"
zebra_state_path = {json.dumps(str(self.node_dir))}
[rpc]
bind = ["127.0.0.1:{self.wallet_port}"]
[[rpc.auth]]
user = "fixture"
pwhash = "{_password_hash}"
'''
        (directory / "zallet.toml").write_text(settings)

    def cli(self, directory, *args):
        command = [str(self.bin / "zallet"), "-d", str(directory), *args]
        result = subprocess.run(
            command,
            text=True,
            capture_output=True,
            cwd=self.work,
            env=self.env,
            timeout=90,
            check=False,
        )
        if result.returncode:
            raise RuntimeError(f"zallet {' '.join(args)}: {result.stderr[-1300:]}")
        return result.stdout

    def prepare(self, directory):
        self.wallet_config(directory)
        self.cli(directory, "generate-encryption-identity")
        self.cli(directory, "init-wallet-encryption")
        proc = pexpect.spawn(
            str(self.bin / "zallet"),
            ["-d", str(directory), "import-mnemonic"],
            encoding="utf-8",
            timeout=40,
            cwd=str(self.work),
            env=self.env,
            echo=False,
        )
        try:
            proc.expect(re.compile(r"(?i)enter mnemonic[^\n]*:"))
            proc.sendline(TEST_MNEMONIC)
            proc.expect(pexpect.EOF)
            receipt = proc.before
        finally:
            proc.close(force=True)
        m = re.search(r"zip32seedfp1[023456789acdefghjklmnpqrstuvwxyz]+", receipt)
        if proc.exitstatus != 0 or not m:
            raise RuntimeError("Fixture mnemonic import failed")
        return m.group()

    def spawn(self, cmd, logfile):
        with logfile.open("ab") as log:
            return subprocess.Popen(
                cmd,
                stdout=log,
                stderr=subprocess.STDOUT,
                cwd=self.work,
                env=self.env,
                start_new_session=True,
            )

    def ready(self, proc, logfile, label, probe):
        def running():
            if proc.poll() is not None:
                tail = logfile.read_text(errors="replace")[-1800:]
                raise RuntimeError(f"{label} exited ({proc.returncode}): {tail}")
            return probe()

        wait_for(label, running)

    def start_node(self, miner):
        heights = ", ".join(f'"{name}" = 1' for name in self.upgrade_names[5:])
        settings = f"""[mining]
miner_address = {json.dumps(miner)}
[network]
network = "Regtest"
listen_addr = "127.0.0.1:{self.p2p_port}"
cache_dir = false
initial_mainnet_peers = []
initial_testnet_peers = []
[network.testnet_parameters]
funding_streams = []
lockbox_disbursements = []
activation_heights = {{ {heights} }}
[rpc]
listen_addr = "127.0.0.1:{self.node_port}"
indexer_listen_addr = "127.0.0.1:{self.index_port}"
enable_cookie_auth = false
[state]
cache_dir = {json.dumps(str(self.node_dir))}
"""
        config = self.node_dir / "zebrad.toml"
        config.write_text(settings)
        log = self.node_dir / "zebrad.log"
        self.node_process = self.spawn(
            [str(self.bin / "zebrad"), "-c", str(config), "start"], log
        )
        self.ready(
            self.node_process, log, "Zebra", lambda: self.node("getblockcount") >= 0
        )

    def start_wallet(self, directory):
        log = directory / "zallet.log"
        self.wallet_process = self.spawn(
            [str(self.bin / "zallet"), "-d", str(directory), "start"], log
        )
        self.ready(
            self.wallet_process,
            log,
            "Zallet",
            lambda: self.wallet("getwalletstatus") is not None,
        )

    @staticmethod
    def stop(proc):
        if proc is None or proc.poll() is not None:
            return
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=14)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)

    def stop_wallet(self):
        self.stop(self.wallet_process)
        self.wallet_process = None

    def close(self):
        self.stop_wallet()
        self.stop(self.node_process)

    def synced(self):
        """Require a stable, fully scanned block hash and height at both RPCs."""

        def same_tip():
            raw = self.wallet("getwalletstatus")
            tip = self.node("getbestblockhash")
            height = self.node("getblockcount")
            return (
                raw.get("locked") is False
                and raw.get("fully_synced_height") == height
                and raw.get("node_tip", {}).get("blockhash") == tip
                and raw.get("wallet_tip", {}).get("blockhash") == tip
                and self.node("getbestblockhash") == tip
            ) and {"height": height, "hash": tip}

        return wait_for("matching fully scanned tips", same_tip, timeout=195)
