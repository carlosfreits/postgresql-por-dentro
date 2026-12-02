"""D5 — Posição RUM: medir amplificação de escrita (U), leitura (R) e espaço (M)."""
import re

from common import Demo, connect, format_table, in_container

ROWS = 100_000
UPDATES = 2_000
PAGE = 8192
PROC_IO_LINE = re.compile(r"^([a-z_]+):\s*(\d+)$")


def load(conn, table: str, fillfactor: int) -> None:
    conn.execute(f"""
        DROP TABLE IF EXISTS {table};
        CREATE TABLE {table} (id int PRIMARY KEY, estacao text, ts timestamptz,
                              temp numeric(4,1), umid smallint)
          WITH (fillfactor = {fillfactor}, autovacuum_enabled = false);
        INSERT INTO {table}
        SELECT g, 'A' || (300 + g % 100), '2020-01-01'::timestamptz + (g / 100) * interval '1 hour',
               round((20 + random() * 15)::numeric, 1), (50 + random() * 45)::int
          FROM generate_series(1, {ROWS}) g;
        CREATE INDEX {table}_estacao_ts ON {table} (estacao, ts);""")
    conn.execute(f"VACUUM (ANALYZE) {table}")


def explain(demo: Demo, conn, sql: str, label: str) -> list[str]:
    lines = [r[0] for r in conn.execute(f"EXPLAIN (ANALYZE, BUFFERS, WAL, COSTS OFF, TIMING OFF) {sql}")]
    demo.say(f"\n[{label}] EXPLAIN (ANALYZE, BUFFERS, WAL) {sql}")
    demo.say("\n".join("  " + line for line in lines))
    return lines


def buffers_touched(plan_lines: list[str]) -> int:
    """Soma hit + read da primeira linha 'Buffers:' do plano (o nó raiz da execução)."""
    for line in plan_lines:
        if "Buffers: shared" in line:
            return sum(int(n) for n in re.findall(r"(?:hit|read)=(\d+)", line))
    raise RuntimeError("plano sem linha de Buffers")


def proc_io(pid: int) -> dict[str, int]:
    """Lê /proc/<pid>/io do backend dentro do contêiner."""
    output = in_container(f"cat /proc/{pid}/io")
    # Só linhas "campo: número"; avisos que o docker compose manda no stderr são ignorados.
    fields = {m.group(1): int(m.group(2))
              for m in (PROC_IO_LINE.match(line.strip()) for line in output.splitlines()) if m}
    missing = {"wchar", "write_bytes"} - fields.keys()
    if missing:
        raise RuntimeError(f"/proc/{pid}/io sem {sorted(missing)}; saída recebida:\n{output}")
    return fields


def wal_fpi(conn) -> int:
    conn.execute("SELECT pg_stat_force_next_flush()")
    conn.execute("SELECT 1")
    return conn.execute("SELECT wal_fpi FROM pg_stat_wal").fetchone()[0]


def write_amplification(demo: Demo, conn) -> None:
    demo.section("U — bytes gravados por UPDATE de um único campo (temp)")
    load(conn, "rum_t", 100)
    field_bytes, row_bytes = demo.show(
        conn, "SELECT avg(pg_column_size(temp))::int AS bytes_do_campo_temp, "
              "avg(pg_column_size(t.*))::int AS bytes_da_linha FROM rum_t t")[0]

    demo.say("\nFull-page write: a 1ª mudança numa página depois de um CHECKPOINT grava a página inteira no WAL.")
    conn.execute("CHECKPOINT")
    explain(demo, conn, "UPDATE rum_t SET temp = 28.4 WHERE id = 42", "1ª mudança após CHECKPOINT")
    explain(demo, conn, "UPDATE rum_t SET temp = 28.5 WHERE id = 43", "2ª mudança, mesma página")

    rows = []
    for fillfactor in (100, 70):
        table = "rum_t"
        load(conn, table, fillfactor)
        conn.execute("CHECKPOINT")
        conn.execute("SELECT pg_stat_reset_single_table_counters(%s::regclass)", (table,))
        pid = conn.execute("SELECT pg_backend_pid()").fetchone()[0]
        io_before = proc_io(pid)
        fpi_before = wal_fpi(conn)
        lsn_before = conn.execute("SELECT pg_current_wal_lsn()").fetchone()[0]
        for i in range(UPDATES):
            row_id = (i * 7919) % ROWS + 1  # linhas espalhadas pela tabela
            conn.execute(f"UPDATE {table} SET temp = temp + 0.1 WHERE id = %s", (row_id,))
        wal = conn.execute("SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), %s)", (lsn_before,)).fetchone()[0]
        io_after = proc_io(pid)
        fpi = wal_fpi(conn) - fpi_before
        hot = conn.execute("SELECT n_tup_hot_upd FROM pg_stat_user_tables WHERE relname = %s",
                           (table,)).fetchone()[0]
        wchar = io_after["wchar"] - io_before["wchar"]
        disk = io_after["write_bytes"] - io_before["write_bytes"]
        rows.append((fillfactor, hot, fpi, round(wal / UPDATES), round(wal / UPDATES / field_bytes),
                     round(wal / UPDATES / row_bytes), round(wchar / UPDATES), round(disk / UPDATES)))

    demo.say(f"\n{UPDATES} UPDATEs de 1 linha (temp + 0.1), cada um na sua transação, CHECKPOINT antes:")
    demo.say(format_table(["fillfactor", "updates_hot", "wal_fpi", "wal_B_por_update",
                           "U_vs_campo", "U_vs_linha", "wchar_B_por_update",
                           "write_bytes_B_por_update"], rows))
    demo.say(f"U_vs_campo = WAL por update ÷ {field_bytes} B do campo alterado; "
             f"U_vs_linha = ÷ {row_bytes} B da linha.\n"
             "wchar = bytes que o backend passou para write() (/proc/<pid>/io): pelo menos 8 KB por "
             "COMMIT, porque cada COMMIT regrava a página de 8 KB do WAL que está sendo preenchida.\n"
             "write_bytes (bytes contabilizados no dispositivo) varia muito entre execuções neste "
             "ambiente (Docker Desktop/WSL2, disco virtual ext4, fsync a cada COMMIT), então a medida "
             "principal de U aqui é o WAL.\n"
             "As páginas de dados alteradas (8 KB cada) são gravadas depois, pelo checkpointer.")
    demo.say("Com fillfactor 100 a página está cheia: a versão nova vai para outra página e o índice "
             "e a PK ganham entrada nova (não-HOT). Com fillfactor 70 sobra espaço: HOT update.")


def read_amplification(demo: Demo, conn) -> None:
    demo.section("R — páginas lidas por consulta ÷ bytes que a consulta queria")
    load(conn, "rum_t", 100)
    row_bytes = conn.execute("SELECT pg_column_size(t.*) FROM rum_t t WHERE id = 4242").fetchone()[0]
    demo.say(f"Tamanho lógico da linha procurada: {row_bytes} bytes")
    sql = "SELECT * FROM rum_t WHERE estacao = 'A342' AND ts = '2020-01-02 18:00-03'"
    with_index = buffers_touched(explain(demo, conn, sql, "ponto, com índice"))
    conn.execute("SET enable_indexscan = off; SET enable_bitmapscan = off")
    without_index = buffers_touched(explain(demo, conn, sql, "ponto, sem índice (seq scan)"))
    conn.execute("RESET enable_indexscan; RESET enable_bitmapscan")
    for label, pages in (("com índice", with_index), ("sem índice", without_index)):
        demo.say(f"R {label}: {pages} páginas × {PAGE} B ÷ {row_bytes} B = {pages * PAGE // row_bytes}×")
    demo.say("Com o índice o PostgreSQL lê raiz/folha da B-tree + 1 página do heap; sem ele, a tabela inteira.")


def space_amplification(demo: Demo, conn) -> None:
    demo.section("M — espaço ocupado ÷ dados úteis")
    load(conn, "rum_t", 100)
    m_sql = """
        SELECT pg_size_pretty(sum(pg_column_size(t.*))) AS dados_uteis,
               pg_size_pretty(pg_relation_size('rum_t')) AS heap,
               pg_size_pretty(pg_indexes_size('rum_t')) AS indices,
               round(pg_total_relation_size('rum_t')::numeric / sum(pg_column_size(t.*)), 2) AS M
          FROM rum_t t"""
    demo.show(conn, m_sql, label="recém-carregada + VACUUM")
    conn.execute("UPDATE rum_t SET temp = temp + 0.1")
    conn.execute("UPDATE rum_t SET temp = temp + 0.1")
    demo.show(conn, m_sql, label="após 2 UPDATEs na tabela inteira, sem VACUUM")
    demo.say("Cada tupla carrega 23 B de cabeçalho + 4 B de line pointer, as páginas têm reserva, os "
             "índices duplicam as chaves e as versões mortas ficam até o VACUUM.")


def main() -> None:
    with Demo("D5", "Posição no triângulo RUM (medições)") as demo, connect() as conn:
        write_amplification(demo, conn)
        read_amplification(demo, conn)
        space_amplification(demo, conn)


if __name__ == "__main__":
    main()
