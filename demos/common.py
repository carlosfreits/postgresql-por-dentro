"""Helpers compartilhados pelas demonstrações D1–D6.

Cada demo usa `Demo(nome)` como context manager: tudo que é impresso com
`demo.say`/`demo.show` vai para o terminal e para outputs/<nome>.txt.
"""
from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import psycopg
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parent.parent
OUTPUTS = ROOT / "outputs"
COMPOSE_SERVICE = "db"


def _load_env() -> dict[str, str]:
    env_file = ROOT / ".env"
    if not env_file.exists():
        sys.exit("Arquivo .env não encontrado. Copie .env.example para .env.")
    values: dict[str, str] = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = _unquote(value.strip())
    return values


def _unquote(value: str) -> str:
    """Remove aspas simples ou duplas que envolvem o valor, como o Docker Compose faz."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


ENV = _load_env()
DB_USER = ENV.get("POSTGRES_USER", "lab")
DB_NAME = ENV.get("POSTGRES_DB", "engine")
if not ENV.get("POSTGRES_PASSWORD"):
    sys.exit("POSTGRES_PASSWORD não definido no .env.")
# make_conninfo escapa espaços, aspas e barras da senha.
DSN = make_conninfo(
    # IPv4 explícito: a porta só é publicada em 127.0.0.1, e "localhost" pode resolver para ::1.
    host="127.0.0.1",
    port=ENV.get("PG_PORT", "5440"),
    dbname=DB_NAME,
    user=DB_USER,
    password=ENV["POSTGRES_PASSWORD"],
    connect_timeout=10,
    # João Pessoa (estação A320) fica em UTC-3, mesmo fuso de Recife
    options="-c TimeZone=America/Recife",
)


def connect(autocommit: bool = True, name: str = "demo") -> psycopg.Connection:
    return psycopg.connect(DSN, autocommit=autocommit, application_name=f"demo_{name}")


def compose(*args: str, check: bool = True) -> str:
    """Roda `docker compose <args>` na raiz do projeto e devolve stdout+stderr."""
    result = subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = (result.stdout + result.stderr).strip()
    if check and result.returncode != 0:
        raise RuntimeError(f"docker compose {' '.join(args)} falhou:\n{output}")
    return output


def in_container(command: str, user: str = "postgres") -> str:
    """Executa um comando shell dentro do contêiner do PostgreSQL."""
    return compose("exec", "-T", "-u", user, COMPOSE_SERVICE, "bash", "-c", command)


def wait_ready(timeout_s: float = 60) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            with connect(name="probe") as conn:
                conn.execute("SELECT 1")
            return
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


def _fmt(value: object) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, (bytes, memoryview)):
        raw = bytes(value)
        text = "\\x" + raw.hex()
        return text if len(text) <= 60 else text[:57] + "..."
    return str(value)


def format_table(columns: list[str], rows: list[tuple]) -> str:
    cells = [[_fmt(v) for v in row] for row in rows]
    widths = [len(c) for c in columns]
    for row in cells:
        widths = [max(w, len(v)) for w, v in zip(widths, row)]
    line = " | ".join(c.ljust(w) for c, w in zip(columns, widths))
    sep = "-+-".join("-" * w for w in widths)
    body = [" | ".join(v.ljust(w) for v, w in zip(row, widths)) for row in cells]
    footer = f"({len(rows)} linha{'s' if len(rows) != 1 else ''})"
    return "\n".join([line, sep, *body, footer])


class Demo:
    """Registra a saída de uma demonstração no terminal e em outputs/<nome>.txt."""

    def __init__(self, name: str, title: str) -> None:
        self.name = name
        self.title = title
        self._lines: list[str] = []

    def __enter__(self) -> "Demo":
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        self.say(f"# {self.name} — {self.title}")
        self.say(f"# executado em {datetime.now().isoformat(timespec='seconds')}")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc is not None:
            self.say(f"\n!! demonstração interrompida por erro: {exc_type.__name__}: {exc}")
        OUTPUTS.mkdir(exist_ok=True)
        (OUTPUTS / f"{self.name}.txt").write_text("\n".join(self._lines) + "\n", encoding="utf-8")

    def say(self, text: str = "") -> None:
        print(text)
        self._lines.append(text)

    def section(self, text: str) -> None:
        self.say(f"\n## {text}")

    def show(self, conn: psycopg.Connection, sql: str, params: tuple | None = None,
             label: str | None = None) -> list[tuple]:
        """Executa SQL, imprime o comando e o resultado em forma de tabela."""
        prefix = f"[{label}] " if label else ""
        self.say(f"\n{prefix}=> {sql.strip()}")
        cur = conn.execute(sql, params)
        if cur.description is None:
            self.say(cur.statusmessage or "OK")
            return []
        rows = cur.fetchall()
        self.say(format_table([d.name for d in cur.description], rows))
        return rows

    def scalar(self, conn: psycopg.Connection, sql: str, params: tuple | None = None):
        row = conn.execute(sql, params).fetchone()
        return row[0] if row else None
