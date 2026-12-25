"""Generate fresh local or hosted CI credentials without echoing them or replacing existing files."""
import argparse
from pathlib import Path
from secrets import token_hex

parser = argparse.ArgumentParser()
mode = parser.add_mutually_exclusive_group()
mode.add_argument("--ci", action="store_true")
mode.add_argument("--demo", action="store_true")
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
target = root / (".env" if args.ci else ".env.demo" if args.demo else ".env.verify")
content = (root / ".env.example").read_text(encoding="utf-8")
for name in ("POSTGRES_PASSWORD", "REDIS_PASSWORD", "S3_ACCESS_KEY", "S3_SECRET_KEY"):
    content = content.replace(name + "=\n", name + "=" + token_hex(32) + "\n")
with target.open("x", encoding="utf-8") as output:
    output.write(content + "\nAPP_ENV=test\n")
    if not args.ci:
        port = 18190 if args.demo else 18089
        output.write(f"APP_ORIGIN=http://127.0.0.1:{port}\nWEB_PORT={port}\n")
