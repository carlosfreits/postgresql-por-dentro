"""D1 — Estrutura física: como (A320, 10h, temp = 27.9) fica armazenada no heap."""
from common import Demo, connect, in_container

SETUP = """
DROP TABLE IF EXISTS inmet;
CREATE TABLE inmet (
    estacao text        NOT NULL,
    ts      timestamptz NOT NULL,
    temp    numeric(4,1),
    umid    smallint,
    obs     text
);
CREATE INDEX inmet_estacao_ts_idx ON inmet (estacao, ts);
"""


def toast_demo(demo: Demo, conn) -> None:
    demo.section("TOAST: um valor grande sai da página principal")
    conn.execute(
        "INSERT INTO inmet (estacao, ts, temp, umid, obs) "
        "SELECT 'A320', '2026-11-12 11:00-03', 28.3, 70, "
        "string_agg(md5(random()::text), '') FROM generate_series(1, 300)"
    )
    demo.show(conn, """
        SELECT ctid, estacao, ts, length(obs) AS chars_logicos,
               pg_column_size(obs) AS bytes_na_tupla
          FROM inmet WHERE obs IS NOT NULL""")
    toast = demo.scalar(conn, "SELECT reltoastrelid::regclass::text FROM pg_class WHERE relname = 'inmet'")
    demo.say(f"\nTabela TOAST associada: {toast}")
    demo.show(conn, f"""
        SELECT chunk_id, count(*) AS chunks, sum(length(chunk_data)) AS bytes_no_toast
          FROM {toast} GROUP BY chunk_id""")
    demo.show(conn, """
        SELECT lp, lp_len AS bytes_da_tupla_no_heap, t_ctid
          FROM heap_page_items(get_raw_page('inmet', 0))
         WHERE t_ctid = (SELECT ctid FROM inmet WHERE obs IS NOT NULL)""")
    demo.say("No heap fica só um ponteiro TOAST (18 bytes); os 9600 bytes moram em chunks de ~2 KB.")


def main() -> None:
    with Demo("D1", "Estrutura física da leitura (A320, 10h, 27.9)") as demo, connect() as conn:
        demo.say(conn.execute("SELECT version()").fetchone()[0])
        conn.execute(SETUP)

        demo.section("Inserindo as leituras")
        demo.show(conn, """
            INSERT INTO inmet (estacao, ts, temp, umid) VALUES
              ('A318', '2026-11-12 09:00-03', 26.4, 81),
              ('A320', '2026-11-12 10:00-03', 27.9, 74),
              ('A321', '2026-11-12 08:00-03', 25.1, 88)
            RETURNING ctid, xmin, xmax, estacao, ts, temp""")

        demo.section("Cabeçalho da página 0 do heap (pageinspect)")
        demo.show(conn, """
            SELECT lsn, checksum, lower, upper, special, pagesize, version
              FROM page_header(get_raw_page('inmet', 0))""")
        demo.say("lower = fim do vetor de line pointers; upper = início das tuplas; o meio é espaço livre.")

        demo.section("Line pointers e tuplas da página 0")
        demo.show(conn, """
            SELECT lp, lp_off, lp_len, t_xmin, t_xmax, t_ctid, t_hoff,
                   to_hex(t_infomask) AS infomask, t_data
              FROM heap_page_items(get_raw_page('inmet', 0))""")

        demo.section("A tupla da A320 decomposta por coluna")
        demo.show(conn, """
            SELECT lp, t_ctid, t_attrs[1] AS estacao_bytes, t_attrs[2] AS ts_bytes,
                   t_attrs[3] AS temp_bytes, t_attrs[4] AS umid_bytes
              FROM heap_page_item_attrs(get_raw_page('inmet', 0), 'inmet'::regclass)
             WHERE lp = (SELECT (ctid::text::point)[1]::int FROM inmet
                          WHERE estacao = 'A320' AND ts = '2026-11-12 10:00-03')""")
        demo.say("estacao é varlena com cabeçalho de 1 byte; ts é int64 em µs desde 2000-01-01; "
                 "temp é numeric (base 10000).")

        demo.section("Índice B-tree (estacao, ts): chave -> TID, sem xmin/xmax")
        demo.show(conn, "SELECT root, level, fastroot FROM bt_metap('inmet_estacao_ts_idx')")
        demo.show(conn, "SELECT itemoffset, ctid AS tid_no_heap, itemlen, data "
                        "FROM bt_page_items('inmet_estacao_ts_idx', 1)")

        demo.section("A mesma tupla nos bytes do arquivo em disco")
        conn.execute("CHECKPOINT")
        path = demo.scalar(conn, "SELECT pg_relation_filepath('inmet')")
        off, length = conn.execute("""
            SELECT lp_off, lp_len FROM heap_page_items(get_raw_page('inmet', 0))
             WHERE t_ctid = (SELECT ctid FROM inmet WHERE estacao = 'A320'
                              AND ts = '2026-11-12 10:00-03')""").fetchone()
        demo.say(f"Arquivo: $PGDATA/{path} (após CHECKPOINT)")
        demo.say(in_container(f'ls -l "$PGDATA/{path}"'))
        demo.say(f"\nod -A d -c -j {off} -N {length}  (offset = lp_off da tupla):")
        demo.say(in_container(f'od -A d -c -j {off} -N {length} "$PGDATA/{path}"'))

        toast_demo(demo, conn)


if __name__ == "__main__":
    main()
