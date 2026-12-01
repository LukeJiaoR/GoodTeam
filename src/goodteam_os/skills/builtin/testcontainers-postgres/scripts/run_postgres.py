"""Run a test command with the URL of a fresh PostgreSQL container."""
import argparse
import os
import secrets
import subprocess

from testcontainers.community.postgres import PostgresContainer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="PostgreSQL-compatible test image")
    parser.add_argument("--url-env", required=True, help="Connection variable read by the test suite")
    parser.add_argument("command", nargs="+", help="Test command after --")
    args = parser.parse_args()

    identity = "test_" + secrets.token_hex(6)
    with PostgresContainer(
        args.image, driver=None, username=identity, dbname=identity, password=secrets.token_hex(24)
    ) as database:
        env = {**os.environ, args.url_env: database.get_connection_url()}
        code = subprocess.run(args.command, env=env).returncode
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    raise SystemExit(main())
