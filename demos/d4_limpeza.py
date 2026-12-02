"""D4 — Limpeza: versões mortas, VACUUM, horizonte segurado por transação longa e freeze."""
from common import Demo, connect

ROWS = 20_000
STATS = """
SELECT n_live_tup, n_dead_tup,
       pg_size_pretty(pg_relation_size('inmet_bloat')) AS tabela,
       pg_size_pretty(pg_relation_size('inmet_bloat_idx')) AS indice
  FROM pg_stat_user_tables WHERE relname = 'inmet_bloat'"""
TUPLES = """
SELECT table_len, tuple_count, dead_tuple_count, dead_tuple_percent, free_percent
  FROM pgstattuple('inmet_bloat')"""


def capture_notices(conn, demo: Demo) -> None:
    conn.add_notice_handler(lambda diag: demo.say(f"  {diag.severity}: {diag.message_primary}"
                                                  + (f"\n  {diag.message_detail}" if diag.message_detail else "")))


def snapshot(demo: Demo, conn, label: str) -> None:
    conn.execute("SELECT pg_stat_force_next_flush()")
    demo.show(conn, STATS, label=label)
    demo.show(conn, TUPLES, label=label)


def bloat_and_vacuum(demo: Demo, conn) -> None:
    demo.section(f"{ROWS} leituras, autovacuum desligado nesta tabela")
    conn.execute(f"""
        DROP TABLE IF EXISTS inmet_bloat;
        CREATE TABLE inmet_bloat (estacao text, ts timestamptz, temp numeric(4,1))
          WITH (autovacuum_enabled = false);
        INSERT INTO inmet_bloat
        SELECT 'A' || (300 + g % 100), '2026-01-01'::timestamptz + g * interval '1 hour',
               round((20 + random() * 15)::numeric, 1) FROM generate_series(1, {ROWS}) g;
        CREATE INDEX inmet_bloat_idx ON inmet_bloat (estacao, ts);""")
    snapshot(demo, conn, "recém-carregada")

    demo.section("Três rodadas de UPDATE em todas as linhas (correção de calibração)")
    for _ in range(3):
        conn.execute("UPDATE inmet_bloat SET temp = temp + 0.1")
    snapshot(demo, conn, "após 3 UPDATEs")
    demo.say("Cada UPDATE gravou uma linha inteira nova; as antigas continuam no arquivo (bloat).\n"
             "n_dead_tup (estatística acumulada) > dead_tuple_count (contagem exata do pgstattuple): "
             "parte das versões mortas já foi removida pelo page pruning, feito ao acessar a página.")

    demo.section("VACUUM com uma transação longa aberta (segurando o horizonte)")
    long_tx = connect(autocommit=False, name="long_tx")
    try:
        long_tx.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        demo.show(long_tx, "SELECT count(*) AS linhas_vistas, pg_current_snapshot() AS snapshot "
                           "FROM inmet_bloat", label="sessão longa (fica aberta)")
        conn.execute("UPDATE inmet_bloat SET temp = temp + 0.1")
        demo.say("\n=> VACUUM (VERBOSE) inmet_bloat   -- com a sessão longa aberta")
        conn.execute("VACUUM (VERBOSE) inmet_bloat")
        snapshot(demo, conn, "VACUUM bloqueado pelo horizonte")
    finally:
        long_tx.close()
    demo.say("\nAs versões da última rodada não podem sair: a sessão longa ainda pode precisar delas "
             "(veja 'dead row versions cannot be removed yet' e 'removable cutoff').")

    demo.section("Sessão longa encerrada: VACUUM de novo")
    demo.say("=> VACUUM (VERBOSE) inmet_bloat")
    conn.execute("VACUUM (VERBOSE) inmet_bloat")
    snapshot(demo, conn, "após VACUUM")
    demo.say("\nn_dead_tup zerou, mas o arquivo NÃO encolheu: o espaço virou free_percent, "
             "reaproveitável por INSERT/UPDATE futuros (Free Space Map).")

    demo.section("VACUUM FULL reescreve a tabela e devolve espaço ao sistema operacional")
    conn.execute("VACUUM FULL inmet_bloat")
    snapshot(demo, conn, "após VACUUM FULL")
    demo.say("VACUUM FULL pega lock exclusivo durante a reescrita (o PostgreSQL 19 traz REPACK para isso).")


def freeze(demo: Demo, conn) -> None:
    demo.section("Freeze: defesa contra o wraparound do XID de 32 bits")
    conn.execute("""
        DROP TABLE IF EXISTS inmet_freeze;
        CREATE TABLE inmet_freeze (estacao text, ts timestamptz, temp numeric(4,1))
          WITH (autovacuum_enabled = false);
        INSERT INTO inmet_freeze VALUES ('A320', '2026-11-12 10:00-03', 27.9);""")
    for _ in range(3000):  # consome XIDs para a tabela "envelhecer"
        conn.execute("SELECT pg_current_xact_id()")
    freeze_state = """
        SELECT c.relfrozenxid, age(c.relfrozenxid) AS idade_xids, t.t_xmin,
               (t.t_infomask & 768) = 768 AS xmin_congelado
          FROM pg_class c, heap_page_items(get_raw_page('inmet_freeze', 0)) t
         WHERE c.relname = 'inmet_freeze'"""
    demo.show(conn, freeze_state, label="antes, após consumir 3000 XIDs")
    conn.execute("VACUUM (FREEZE) inmet_freeze")
    demo.show(conn, freeze_state, label="após VACUUM (FREEZE)")
    demo.say("Com o bit HEAP_XMIN_FROZEN a tupla passa a ser 'mais velha que qualquer XID' e "
             "fica visível para sempre; relfrozenxid avança e a idade volta para perto de zero.")
    demo.show(conn, """
        SELECT datname, age(datfrozenxid) AS idade,
               round(100 * age(datfrozenxid) / 2147483648.0, 4) AS pct_do_limite
          FROM pg_database ORDER BY idade DESC""", label="monitoramento da aula (seção 2.3)")
    demo.show(conn, "SELECT name, setting FROM pg_settings WHERE name IN "
                    "('vacuum_freeze_min_age', 'autovacuum_freeze_max_age', 'vacuum_failsafe_age') "
                    "ORDER BY name")


def main() -> None:
    with Demo("D4", "Limpeza (VACUUM, horizonte e freeze)") as demo, connect() as conn:
        capture_notices(conn, demo)
        bloat_and_vacuum(demo, conn)
        freeze(demo, conn)


if __name__ == "__main__":
    main()
