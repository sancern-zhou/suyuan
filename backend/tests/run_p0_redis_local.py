"""Run P0 integration tests against a disposable Redis for local verification."""
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import redis


def main():
    binary = os.environ.get("PYTEST_REDIS_SERVER") or shutil.which("redis-server")
    if not binary and os.name == "nt":
        binary = r"C:\Program Files\Redis\redis-server.exe"
    if not binary or not Path(binary).is_file():
        raise SystemExit("Set PYTEST_REDIS_SERVER to the Redis executable path")
    binary = str(Path(binary).resolve())
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    password = secrets.token_hex(16)
    url = f"redis://:{password}@127.0.0.1:{port}/0"
    with tempfile.TemporaryDirectory(prefix="syp0-redis-") as directory:
        config = Path(directory) / "redis.conf"
        config.write_text(
            f'bind 127.0.0.1\nport {port}\nrequirepass {password}\nsave ""\nappendonly no\n',
            encoding="ascii",
        )
        with (Path(directory) / "redis.log").open("wb") as log:
            server = subprocess.Popen([binary, str(config)], cwd=directory, stdout=log, stderr=log)
            try:
                with redis.Redis.from_url(url, socket_connect_timeout=0.2, socket_timeout=1) as client:
                    for _ in range(100):
                        if server.poll() is not None:
                            raise RuntimeError("Isolated Redis exited during startup")
                        try:
                            if client.info("server")["process_id"] == server.pid:
                                break
                        except (redis.ConnectionError, redis.TimeoutError):
                            pass
                        time.sleep(0.05)
                    else:
                        raise RuntimeError("Isolated Redis did not become ready")
                env = dict(os.environ, TEST_QUESTION_REDIS_URL=url, PYTEST_REDIS_SERVER=binary)
                return subprocess.call([sys.executable, "-X", "utf8", "-m", "pytest", *sys.argv[1:]], env=env)
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
