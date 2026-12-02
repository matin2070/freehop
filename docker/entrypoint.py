#!/usr/bin/env python3
"""Run the proxy and periodic watcher without host systemd or privileges."""
import json
import os
import signal
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
APP = ROOT
CONFIG = os.environ.get("FREEHOP_CONFIG", "/etc/freehop/config")


def load_config(path):
    values = {}
    with open(path, encoding="utf-8") as config:
        for line in config:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip("\"'")
    return values


def wait_for_proxy(port, process):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"proxy exited during startup (status {process.returncode})")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.25)
    raise RuntimeError(f"proxy did not listen on port {port} within 30 seconds")


def ensure_initial_upstream(pool, state_dir):
    entries = []
    for entry in pool.split(","):
        entry = entry.strip()
        if not entry:
            continue
        scheme, separator, rest = entry.partition("://")
        if not separator or scheme not in ("http", "socks5") or not rest:
            raise SystemExit(f"invalid PROXY_POOL entry: {entry}")
        host, _, port = rest.rpartition(":")
        try:
            port = int(port or "80")
            if not host or not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            raise SystemExit(f"invalid PROXY_POOL address: {entry}")
        entries.append({"type": scheme, "host": host, "port": port})
    if not entries:
        raise SystemExit("PROXY_POOL has no usable entries")

    os.makedirs(state_dir, exist_ok=True)
    pool_state_file = os.path.join(state_dir, "pool-state.json")
    try:
        with open(pool_state_file, encoding="utf-8") as pool_state:
            index = int(json.load(pool_state).get("index", 0))
    except (OSError, ValueError, TypeError, AttributeError, json.JSONDecodeError):
        index = 0
    index %= len(entries)
    with open(os.path.join(state_dir, "upstream.json"), "w", encoding="utf-8") as upstream:
        json.dump(entries[index], upstream)
    with open(pool_state_file, "w", encoding="utf-8") as pool_state:
        json.dump({"index": index}, pool_state)


def main():
    config = load_config(CONFIG)
    if config.get("EGRESS_METHOD", "proton") != "proxy-pool":
        raise SystemExit("Docker Compose supports EGRESS_METHOD=proxy-pool only")
    if not config.get("PROXY_POOL", "").strip():
        raise SystemExit("PROXY_POOL is empty; set it in freehop.docker.conf")

    try:
        port = int(config.get("PROXY_PORT", "18080"))
        if port != 18080:
            raise ValueError
    except ValueError:
        raise SystemExit("Docker Compose requires PROXY_PORT=18080")
    try:
        interval = int(os.environ.get("FREEHOP_WATCH_INTERVAL", "300"))
        if interval < 1:
            raise ValueError
    except ValueError:
        raise SystemExit("FREEHOP_WATCH_INTERVAL must be a positive integer")

    env = os.environ.copy()
    state_dir = os.path.expandvars(os.path.expanduser(config.get("STATE_DIR", "/var/lib/freehop")))
    ensure_initial_upstream(config["PROXY_POOL"], state_dir)
    env.update({
        "FREEHOP_CONFIG": CONFIG,
        "STATE_DIR": state_dir,
        "FREEHOP_PROXY_HOST": "0.0.0.0",
        "FREEHOP_PROXY_PORT": str(port),
    })
    stopping = False
    children = set()

    def stop(signum, frame):
        nonlocal stopping
        stopping = True
        for child in children:
            if child.poll() is None:
                child.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    proxy = None
    try:
        while not stopping:
            if proxy is None or proxy.poll() is not None:
                if proxy is not None:
                    print(f"proxy exited (status {proxy.returncode}); restarting", flush=True)
                    children.discard(proxy)
                proxy = subprocess.Popen(
                    [sys.executable, os.path.join(APP, "src", "freehop-proxy.py"), "0.0.0.0", str(port)],
                    env=env,
                )
                children.add(proxy)
                wait_for_proxy(port, proxy)

            print("running FreeHop watcher", flush=True)
            watcher = subprocess.Popen(
                [sys.executable, os.path.join(APP, "src", "freehop-watch.py")],
                env=env,
            )
            children.add(watcher)
            while watcher.poll() is None and not stopping and proxy.poll() is None:
                time.sleep(1)
            if watcher.poll() is None:
                watcher.terminate()
            try:
                watcher_status = watcher.wait(timeout=10)
            except subprocess.TimeoutExpired:
                watcher.kill()
                watcher_status = watcher.wait()
            children.discard(watcher)
            if watcher_status:
                print(f"watcher exited with status {watcher_status}", flush=True)

            deadline = time.monotonic() + interval
            while not stopping and time.monotonic() < deadline:
                if proxy.poll() is not None:
                    break
                time.sleep(min(1, deadline - time.monotonic()))
    finally:
        if proxy is not None and proxy.poll() is None:
            proxy.terminate()
            try:
                proxy.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proxy.kill()
                proxy.wait()


if __name__ == "__main__":
    main()
