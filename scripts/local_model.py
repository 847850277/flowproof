"""Run an isolated CPU-only Qwen3 server for one CLI invocation (Linux x86-64)."""

import argparse
import hashlib
import os
import socket
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / ".local/inference"
SERVER = HOME / "llama-b13435/llama-server"
MODEL = HOME / "Qwen3-0.6B-Q8_0.gguf"
ARCHIVE = HOME / "server.tar.gz"
ASSETS = {
    ARCHIVE: (
        "https://github.com/ggml-org/llama.cpp/releases/download/b13435/llama-b13435-bin-ubuntu-x64.tar.gz",
        "019514439e3397a7c83686c3529132bfe75787e6fd9893214a1416b84763f045",
    ),
    MODEL: (
        "https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/resolve/23749fefcc72300e3a2ad315e1317431b06b590a/Qwen3-0.6B-Q8_0.gguf",
        "9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031",
    ),
}


def verify(path, digest):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise SystemExit("Local model asset failed SHA-256 verification.")


def prepare(fetch):
    HOME.mkdir(parents=True, exist_ok=True)
    for path, (url, digest) in ASSETS.items():
        if not path.exists():
            if not fetch:
                raise SystemExit(
                    "Missing model assets. Use --fetch to download the pinned public files."
                )
            temp = path.with_suffix(".partial")
            try:
                with httpx.stream("GET", url, timeout=90, follow_redirects=True) as resp:
                    if resp.status_code != 200:
                        raise SystemExit(f"Asset transfer failed with HTTP {resp.status_code}")
                    with temp.open("xb") as f:
                        for chunk in resp.iter_bytes(512 * 1024):
                            f.write(chunk)
                verify(temp, digest)
                temp.rename(path)
            finally:
                temp.unlink(missing_ok=True)
        else:
            verify(path, digest)
    if not SERVER.exists():
        with tarfile.open(ARCHIVE) as tar:
            tar.extractall(HOME, filter="data")
    verify(SERVER, "1fceb1ff1999b344d356af686602b5469d0ebaf991042626be91452290dfc886")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("action", choices=["health", "demo", "eval", "test"])
    parser.add_argument("args", nargs=argparse.REMAINDER)
    opts = parser.parse_args()
    announce = opts.action == "demo" and sys.stdout.isatty()
    if announce:
        print(f"     Checking model and runtime hashes    /    {MODEL.stem}", flush=True)
    prepare(opts.fetch)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    command = [
        str(SERVER),
        "--offline",
        "-m",
        str(MODEL),
        "-a",
        MODEL.stem,
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--no-ui",
        "--no-slots",
        "--reasoning",
        "off",
        "-ngl",
        "0",
        "-t",
        "4",
        "-np",
        "1",
        "-c",
        "4096",
    ]
    with subprocess.Popen(
        command,
        cwd=HOME,
        env={
            "LD_LIBRARY_PATH": str(SERVER.parent),
            "HOME": str(HOME),
            "TMPDIR": str(HOME),
            "PATH": "/usr/bin:/bin",
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as server:
        try:
            with httpx.Client(trust_env=False, timeout=1) as client:
                for _ in range(200):
                    if server.poll() is not None:
                        raise SystemExit("llama-server exited during startup")
                    try:
                        if client.get(origin + "/health").is_success:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.2)
                else:
                    raise SystemExit("llama-server did not become ready")
            if announce:
                print(
                    "     llama.cpp ready    /    CPU inference    /    local process", flush=True
                )
            env = {
                **os.environ,
                "FLOWPROOF_LLM_PROVIDER": "llamacpp",
                "FLOWPROOF_LLM_BASE_URL": origin + "/v1",
                "FLOWPROOF_LLM_API_KEY": "",
                "FLOWPROOF_LLM_MODEL": MODEL.stem,
            }
            if opts.action == "test":
                env.update(FLOWPROOF_LIVE_TEST="1", SENTRY_DSN="")
                args = ["pytest", "-q"]
            else:
                args = ["flowproof.cli", opts.action]
            return subprocess.run(
                [sys.executable, "-m", *args, *opts.args], check=False, cwd=ROOT, env=env
            ).returncode
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()


if __name__ == "__main__":
    sys.exit(main())
