"""D3 — Concorrência e versões: sessões A e B, 27.9 -> 28.4 (seções 2.2 e 6.2)."""
import threading
import time

import psycopg

from common import Demo, connect

WHERE = "estacao = 'A320' AND ts = '2026-11-12 10:00-03'"
READ_ROW = f"SELECT ctid, xmin, xmax, temp FROM inmet WHERE {WHERE}"
PAGE = """
SELECT lp, lp_flags, t_xmin, t_xmax, t_ctid,
       (t_infomask2 & 16384) > 0 AS hot_updated,
       (t_infomask2 & 32768) > 0 AS heap_only
  FROM heap_page_items(get_raw_page('inmet', 0))"""


def reset(conn) -> None:
    conn.execute("""
        DROP TABLE IF EXISTS inmet;
        CREATE TABLE inmet (estacao text NOT NULL, ts timestamptz NOT NULL,
                            temp numeric(4,1), umid smallint);
        CREATE INDEX inmet_estacao_ts_idx ON inmet (estacao, ts);
        ALTER TABLE inmet SET (autovacuum_enabled = false);
        INSERT INTO inmet VALUES ('A320', '2026-11-12 10:00-03', 27.9, 74);""")


def two_sessions(demo: Demo, admin) -> None:
    demo.section("Roteiro da aula: A escreve, B lê em REPEATABLE READ")
    a = connect(autocommit=False, name="A")
    b = connect(autocommit=False, name="B")
    try:
        demo.show(admin, READ_ROW, label="estado inicial")
        demo.show(a, "SELECT pg_current_xact_id() AS xid_de_A", label="T1 A: BEGIN")
        b.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        demo.show(b, "SELECT pg_current_snapshot() AS snapshot_de_B", label="T2 B: BEGIN RR")
        demo.show(a, f"UPDATE inmet SET temp = 28.4 WHERE {WHERE}", label="T3 A")
        demo.show(b, READ_ROW, label="T4 B")
        demo.say("B vê a versão antiga: o xmax já é o XID de A, mas para o snapshot de B esse XID "
                 "ainda não terminou (está no xip, ou é >= xmax do snapshot = último XID "
                 "concluído + 1). B não esperou nada.")
        demo.show(admin, PAGE, label="página 0 agora")
        a.commit()
        demo.say("\n[T5 A] COMMIT")
        demo.show(b, READ_ROW, label="T6 B (mesmo snapshot)")
        b.commit()
        demo.say("\n[T7 B] COMMIT")
        demo.show(b, READ_ROW, label="T7 B (novo snapshot)")
        b.commit()
    finally:
        a.close()
        b.close()


def hot_chain(demo: Demo, admin) -> None:
    demo.section("As duas versões na página e a cadeia HOT")
    demo.show(admin, PAGE)
    demo.say("lp 1 = versão antiga (xmax preenchido, t_ctid aponta para a nova, HOT_UPDATED).\n"
             "lp 2 = versão nova (heap_only: nenhum índice aponta direto para ela).")
    demo.show(admin, "SELECT itemoffset, ctid AS tid_no_heap FROM bt_page_items('inmet_estacao_ts_idx', 1)")
    demo.say("O índice continua apontando para (0,1): foi um HOT update, o índice não foi tocado.")
    demo.show(admin, "SELECT pg_stat_force_next_flush()")
    demo.show(admin, "SELECT n_tup_upd, n_tup_hot_upd, n_live_tup, n_dead_tup "
                     "FROM pg_stat_user_tables WHERE relname = 'inmet'")


def read_committed_and_rollback(demo: Demo, admin) -> None:
    demo.section("Variações: READ COMMITTED e ROLLBACK")
    a = connect(autocommit=False, name="A")
    b = connect(autocommit=False, name="B")
    try:
        demo.show(b, READ_ROW, label="B em READ COMMITTED, antes")
        demo.show(a, f"UPDATE inmet SET temp = 28.6 WHERE {WHERE} RETURNING pg_current_xact_id() AS xid_a",
                  label="A")
        a.commit()
        demo.show(b, READ_ROW, label="B na mesma transação, depois do COMMIT de A")
        demo.say("Em READ COMMITTED cada comando tira um snapshot novo, então B já vê 28.6.")
        b.commit()

        xid = demo.show(a, f"UPDATE inmet SET temp = 99.9 WHERE {WHERE} "
                           "RETURNING pg_current_xact_id()::text AS xid_a", label="A")[0][0]
        a.rollback()
        demo.say("\n[A] ROLLBACK")
        demo.show(admin, "SELECT pg_xact_status(%s::xid8) AS status_no_pg_xact", (xid,))
        demo.show(admin, READ_ROW)
        demo.show(admin, PAGE)
        demo.say("A versão 99.9 continua fisicamente na página (xmin abortado): o rollback não "
                 "desfaz nada, só marca a transação como abortada. Sobra resíduo para o VACUUM.")
    finally:
        a.close()
        b.close()


def two_writers(demo: Demo, admin, isolation: str, new_value: str) -> None:
    demo.section(f"Dois escritores: B em {isolation}")
    a = connect(autocommit=False, name="A")
    b = connect(autocommit=False, name="B")
    outcome: dict[str, str] = {}

    def writer_b() -> None:
        started = time.monotonic()
        try:
            cur = b.execute(f"UPDATE inmet SET temp = {new_value} WHERE {WHERE} RETURNING temp")
            outcome["b"] = f"UPDATE concluído, temp = {cur.fetchone()[0]}"
            b.commit()
        except psycopg.Error as exc:
            outcome["b"] = f"ERRO {exc.sqlstate}: {exc.diag.message_primary}"
            b.rollback()
        outcome["espera"] = f"{time.monotonic() - started:.2f} s"

    try:
        b.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}")
        demo.show(b, READ_ROW, label=f"B ({isolation}) lê primeiro")
        demo.show(a, f"UPDATE inmet SET temp = 28.4 WHERE {WHERE} RETURNING pg_backend_pid() AS pid_a",
                  label="A atualiza, sem COMMIT")
        thread = threading.Thread(target=writer_b)
        thread.start()
        time.sleep(1.5)
        demo.say(f"\n[B] UPDATE inmet SET temp = {new_value} ...  (disparado em paralelo)")
        demo.show(admin, "SELECT application_name, state, wait_event_type, wait_event, "
                         "pg_blocking_pids(pid) AS bloqueado_por FROM pg_stat_activity "
                         "WHERE application_name IN ('demo_A', 'demo_B') ORDER BY 1",
                  label="enquanto B espera")
        a.commit()
        demo.say("\n[A] COMMIT")
        thread.join()
        demo.say(f"[B] {outcome['b']} (esperou {outcome['espera']})")
        demo.show(admin, READ_ROW, label="resultado final")
    finally:
        a.close()
        b.close()


def main() -> None:
    with Demo("D3", "Concorrência e versões (MVCC no heap)") as demo, connect(name="admin") as admin:
        reset(admin)
        two_sessions(demo, admin)
        hot_chain(demo, admin)
        read_committed_and_rollback(demo, admin)
        reset(admin)
        two_writers(demo, admin, "READ COMMITTED", "30.0")
        reset(admin)
        two_writers(demo, admin, "REPEATABLE READ", "30.0")
        demo.say("\nNo PostgreSQL o segundo escritor ESPERA o lock de linha. Em READ COMMITTED ele "
                 "reaplica o UPDATE na versão nova; em REPEATABLE READ recebe erro de serialização "
                 "e a aplicação precisa repetir a transação.")


if __name__ == "__main__":
    main()
