"""D6 — Uma extensão: busca textual (FTS) nativa com índice GIN, transacional."""
from common import Demo, connect

SEARCH = """
SELECT id, titulo, round(ts_rank(doc, q)::numeric, 4) AS rank
  FROM materiais, plainto_tsquery('portuguese', %s) q
 WHERE doc @@ q ORDER BY rank DESC, id"""
GIN_STATE = "SELECT version, pending_pages, pending_tuples FROM pgstatginindex('materiais_doc_gin')"


def setup(demo: Demo, conn) -> None:
    demo.section("Tabela com tsvector gerado e índice GIN")
    conn.execute("""
        DROP TABLE IF EXISTS materiais;
        CREATE TABLE materiais (
            id     serial PRIMARY KEY,
            titulo text NOT NULL,
            corpo  text NOT NULL DEFAULT '',
            doc    tsvector GENERATED ALWAYS AS
                   (to_tsvector('portuguese', titulo || ' ' || corpo)) STORED
        );
        CREATE INDEX materiais_doc_gin ON materiais USING gin (doc);
        INSERT INTO materiais (titulo) VALUES
          ('Particionamento consistente no Cassandra'),
          ('Particionar tabelas no PostgreSQL'),
          ('Consistência eventual no MongoDB');
        INSERT INTO materiais (titulo, corpo)
        SELECT 'Leitura horária da estação A' || (300 + g % 100),
               'temperatura umidade vento pressão radiação medição ' || g
          FROM generate_series(1, 50000) g;
        ANALYZE materiais;""")
    demo.show(conn, "SELECT id, titulo, doc FROM materiais WHERE id <= 3 ORDER BY id")
    demo.say("Minúsculas, sem palavras vazias ('no') e reduzido ao radical: "
             "particionamento e particionar viram o mesmo lexema.")


def search(demo: Demo, conn) -> None:
    demo.section("Buscar 'particionamento consistente' (seção 09, Figura 18)")
    demo.show(conn, "SELECT plainto_tsquery('portuguese', 'particionamento consistente') AS consulta")
    demo.show(conn, SEARCH, ("particionamento consistente",))
    demo.show(conn, SEARCH.replace("plainto_tsquery", "websearch_to_tsquery"),
              ("particionamento or consistência",), label="qualquer termo")
    plan = [r[0] for r in conn.execute(
        "EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, TIMING OFF) SELECT id FROM materiais "
        "WHERE doc @@ plainto_tsquery('portuguese', 'particionamento consistente')")]
    demo.say("\nPlano escolhido pelo otimizador (com 50 mil documentos)\n" + "\n".join("  " + line for line in plan))
    demo.say("O ranking nativo (ts_rank) é por frequência de termos, não BM25.")


def transactional(demo: Demo) -> None:
    demo.section("O índice é atualizado junto com o dado? (grave e busque imediatamente)")
    a = connect(autocommit=False, name="A")
    b = connect(name="B")
    term = "compactação sstables"
    try:
        plan = [r[0] for r in a.execute(
            "EXPLAIN (ANALYZE, WAL, COSTS OFF, TIMING OFF, SUMMARY OFF) INSERT INTO materiais (titulo) "
            "VALUES ('Compactação de SSTables no Cassandra')")]
        demo.say("[A] INSERT (sem COMMIT) — WAL da linha + índices na mesma transação:\n"
                 + "\n".join("  " + line for line in plan))
        demo.show(a, SEARCH, (term,), label="A busca, antes do COMMIT")
        demo.show(b, SEARCH, (term,), label="B busca, antes do COMMIT de A")
        a.commit()
        demo.say("\n[A] COMMIT")
        demo.show(b, SEARCH, (term,), label="B busca, depois do COMMIT")

        a.execute("INSERT INTO materiais (titulo) VALUES ('Rascunho descartado sobre compactação de SSTables')")
        demo.show(a, SEARCH, (term,), label="A, segundo INSERT ainda aberto")
        a.rollback()
        demo.say("\n[A] ROLLBACK")
        demo.show(b, SEARCH, (term,), label="B, depois do ROLLBACK")
        demo.say("Visibilidade do índice = visibilidade do dado (mesmo MVCC, mesmo COMMIT): nunca há "
                 "atraso, e um ROLLBACK desfaz os dois. Compare com o mongot do MongoDB (consistência eventual).")
    finally:
        a.close()
        b.close()


def pending_list(demo: Demo, conn) -> None:
    demo.section("Onde o índice mora: páginas do próprio banco (pending list do GIN)")
    conn.execute("VACUUM materiais")
    demo.show(conn, GIN_STATE, label="após VACUUM")
    conn.execute("INSERT INTO materiais (titulo) SELECT 'Boletim agrometeorológico ' || g "
                 "FROM generate_series(1, 200) g")
    demo.show(conn, GIN_STATE, label="após INSERT de 200 linhas")
    demo.say("Com fastupdate=on as entradas novas vão primeiro para a pending list (inserção rápida).")
    demo.show(conn, "SELECT gin_clean_pending_list('materiais_doc_gin') AS paginas_consolidadas")
    demo.show(conn, GIN_STATE, label="após consolidar")
    demo.show(conn, "SELECT pg_size_pretty(pg_relation_size('materiais')) AS heap, "
                    "pg_size_pretty(pg_relation_size('materiais_doc_gin')) AS gin, "
                    "pg_relation_filepath('materiais_doc_gin') AS arquivo_do_indice")


def main() -> None:
    with Demo("D6", "Extensão: busca textual com GIN") as demo, connect() as conn:
        setup(demo, conn)
        search(demo, conn)
        transactional(demo)
        pending_list(demo, conn)


if __name__ == "__main__":
    main()
