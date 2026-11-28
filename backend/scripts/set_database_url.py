"""Write DATABASE_URL into backend/.env from a Supabase/Postgres connection string.

    python scripts/set_database_url.py

Paste the URI from Supabase (with [YOUR-PASSWORD] in it), then type the password
(hidden). Special characters in the password are URL-encoded, the driver prefix is
fixed to postgresql+psycopg://, and the connection is tested.
"""
from __future__ import annotations

import getpass
import re
from pathlib import Path
from urllib.parse import quote

ENV = Path(__file__).resolve().parents[1] / ".env"


def main() -> None:
    uri = input("Paste the Supabase connection string: ").strip()
    password = getpass.getpass("Database password (hidden): ")
    uri = re.sub(r"^postgres(ql)?(\+\w+)?://", "postgresql+psycopg://", uri)
    uri = re.sub(r"\[YOUR-[A-Z-]*PASSWORD\]", quote(password, safe=""), uri)
    if "[" in uri or "]" in uri:
        raise SystemExit("The string still contains [ ]; paste the URI exactly as Supabase shows it.")

    lines = ENV.read_text(encoding="utf-8").splitlines() if ENV.exists() else []
    lines = [l for l in lines if not re.match(r"^\s*#?\s*DATABASE_URL=", l)]
    lines.append(f"DATABASE_URL={uri}")
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("Saved DATABASE_URL to backend/.env")

    try:
        from sqlalchemy import create_engine, text

        engine = create_engine(uri, connect_args={"prepare_threshold": None, "connect_timeout": 15})
        with engine.connect() as c:
            version = c.execute(text("select version()")).scalar()
        print("Connection OK:", version.split(",")[0])
    except Exception as exc:  # show the reason, never the password
        print("Connection FAILED:", str(exc).replace(quote(password, safe=""), "***").splitlines()[0])


if __name__ == "__main__":
    main()
