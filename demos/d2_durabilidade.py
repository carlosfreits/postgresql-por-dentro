"""D2 — Escrita e durabilidade: o WAL protege a escrita; kill -9 e crash recovery."""
from datetime import datetime, timezone

import psycopg

from common import Demo, compose, connect, in_container, wait_ready

PG_BIN = "/usr/lib/postgresql/18/bin"


def wal_record_of_one_insert(demo: Demo, conn) -> None:
    demo.section("Uma escrita = registros no WAL (pg_waldump)")
    conn.execute("DROP TABLE IF EXISTS inmet_wal")
    conn.execute("CREATE TABLE inmet_wal (estacao text, ts timestamptz, temp numeric(4,1))")
    conn.execute("CREATE INDEX ON inmet_wal (estacao, ts)")
    demo.show(conn, "SELECT pg_relation_filenode('inmet_wal') AS filenode, "
                    "pg_relation_filepath('inmet_wal') AS arquivo")

    start = demo.scalar(conn, "SELECT pg_current_wal_lsn()")
    demo.say(f"\nLSN antes do INSERT: {start}")
    demo.show(conn, "INSERT INTO inmet_wal VALUES ('A320', '2026-11-12 10:00-03', 27.9) "
                    "RETURNING ctid, xmin")
    end = demo.scalar(conn, "SELECT pg_current_wal_lsn()")
    demo.show(conn, "SELECT %s::pg_lsn AS antes, %s::pg_lsn AS depois, "
                    "pg_wal_lsn_diff(%s, %s) AS bytes_de_wal, pg_walfile_name(%s) AS segmento",
              (start, end, end, start, end))
    demo.say(f"\n$ pg_waldump -s {start} -e {end}")
    demo.say(in_container(f'{PG_BIN}/pg_waldump -p "$PGDATA/pg_wal" -s {start} -e {end} 2>&1'))
    demo.say("Heap/INSERT = a tupla; Btree/INSERT_LEAF = a entrada do índice; "
             "Transaction/COMMIT = o que o fsync do COMMIT torna durável.")


def wal_growing(demo: Demo, conn) -> None:
    demo.section("O log crescendo com uma carga de 200 mil leituras")
    waldir = ("SELECT count(*) AS segmentos, pg_size_pretty(sum(size)) AS tamanho_pg_wal, "
              "pg_current_wal_lsn() AS lsn, pg_walfile_name(pg_current_wal_lsn()) AS segmento_atual "
              "FROM pg_ls_waldir()")
    start = demo.show(conn, waldir, label="antes")[0][2]
    conn.execute("""
        INSERT INTO inmet_wal
        SELECT 'A' || (300 + g % 100), '2020-01-01'::timestamptz + g * interval '1 hour',
               round((20 + random() * 15)::numeric, 1)
          FROM generate_series(1, 200000) g""")
    end = demo.show(conn, waldir, label="depois")[0][2]
    demo.show(conn, "SELECT pg_size_pretty(pg_wal_lsn_diff(%s, %s)) AS wal_gerado, "
                    "pg_size_pretty(pg_relation_size('inmet_wal')) AS tamanho_da_tabela",
              (end, start))
    demo.say("O LSN só anda para a frente: o WAL é um log sequencial, só se acrescenta no fim.")


RECOVERY_START = "database system was interrupted"
RECOVERY_KEYWORDS = ("interrupted", "redo", "recovery", "checkpoint", "ready to accept")


def recovery_log(logs: str) -> str:
    """Linhas relevantes do log a partir do início do crash recovery (nada de antes do kill)."""
    lines = logs.splitlines()
    start = next((i for i, line in enumerate(lines) if RECOVERY_START in line), None)
    if start is None:
        return f"(linha '{RECOVERY_START}' não encontrada no log)"
    return "\n".join(line for line in lines[start:] if any(k in line for k in RECOVERY_KEYWORDS))


def crash_and_recover(demo: Demo) -> None:
    demo.section("kill -9 no meio do trabalho e crash recovery")
    committed = connect(name="committed")
    open_tx = connect(autocommit=False, name="open_tx")

    demo.show(committed, "INSERT INTO inmet_wal VALUES ('A320', '2026-11-12 12:00-03', 31.2) "
                         "RETURNING 'CONFIRMADA (COMMIT)' AS situacao, xmin",
              label="sessão 1")
    demo.show(open_tx, "INSERT INTO inmet_wal VALUES ('A320', '2026-11-12 13:00-03', 99.9) "
                       "RETURNING 'SEM COMMIT' AS situacao, xmin",
              label="sessão 2, transação aberta")
    demo.show(committed, "SELECT checkpoint_lsn, redo_lsn, checkpoint_time "
                         "FROM pg_control_checkpoint()", label="último checkpoint")
    demo.show(committed, "SELECT pg_current_wal_lsn() AS lsn_atual", label="agora")
    demo.say("O LSN atual está à frente do redo_lsn: as páginas novas ainda não foram gravadas "
             "pelo checkpointer, só o WAL.")

    killed_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    demo.say("\n$ docker compose kill -s SIGKILL db")
    try:
        demo.say(compose("kill", "-s", "SIGKILL", "db"))
    finally:
        for conn in (committed, open_tx):
            try:
                conn.close()
            except psycopg.Error:
                pass
        # Sobe o servidor de novo mesmo se algo acima falhar, para não deixar o banco parado.
        demo.say("$ docker compose start db")
        demo.say(compose("start", "db"))
        wait_ready()

    logs = compose("logs", "--no-color", "--since", killed_at, "db")
    demo.say("\nLog do servidor ao subir de novo:")
    demo.say(recovery_log(logs))

    with connect(name="after") as conn:
        demo.show(conn, "SELECT estacao, ts, temp, xmin FROM inmet_wal WHERE estacao = 'A320' "
                        "AND ts IN ('2026-11-12 12:00-03', '2026-11-12 13:00-03') ORDER BY ts", label="após recovery")
        demo.say("A leitura confirmada (31.2) sobreviveu; a de 99.9, sem COMMIT, não existe.")


def main() -> None:
    with Demo("D2", "Escrita e durabilidade (WAL + crash recovery)") as demo:
        with connect() as conn:
            wal_record_of_one_insert(demo, conn)
            wal_growing(demo, conn)
        crash_and_recover(demo)


if __name__ == "__main__":
    main()
