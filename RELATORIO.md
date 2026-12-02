# PostgreSQL por dentro: evidências para a aula *Anatomia de data engines*

**Aluno:** `Carlos Vitor Freitas Santos` · **Matrícula:** `20230014111`
**Disciplina:** GDCOC0098 · Big Data (UFPB) — Exercício 12 · **Engine:** PostgreSQL 18.7
**Ambiente:** imagem oficial `postgres:18` (Debian), Docker Desktop no Windows 11 (WSL2)
**Reprodução:** `python run_all.py --fresh` · saídas completas em `outputs/D1.txt` … `outputs/D6.txt`

Todos os números abaixo foram copiados das saídas reais desta execução. XIDs, LSNs e OIDs mudam a
cada execução. Por exemplo, a transação que atualizou a leitura no D3 recebeu o XID 765, não o 205
da Figura 2 da aula.

---

## D1 — Estrutura física: onde mora (A320, 10h, 27.9)

A tabela `inmet (estacao text, ts timestamptz, temp numeric(4,1), umid smallint, obs text)` recebeu
três leituras na mesma transação (XID 757). Com `pageinspect`:

| Evidência (D1.txt) | O que mostra (seção 2.1) |
|---|---|
| `page_header`: `lower = 36`, `upper = 8024`, `pagesize = 8192` | Página de 8 KB: 24 B de cabeçalho + 3 line pointers de 4 B (= 36), tuplas a partir do byte 8024. O meio é espaço livre. |
| `heap_page_items`: lp 1, 2, 3 em `lp_off` 8136, 8080, 8024, `lp_len` 50 | Os ponteiros crescem do início, as tuplas do fim para o começo. A primeira inserida fica no fim da página. |
| `t_xmin = 757`, `t_xmax = 0`, `t_ctid = (0,2)` para a A320 | Cada tupla carrega quem a criou e quem a apagou (ninguém). O t_ctid aponta para ela mesma. |
| `t_hoff = 24` | Cabeçalho da tupla (23 B, alinhado a 24). Para 26 B de dados úteis, a tupla ocupa 50 B mais 4 B de line pointer. |
| `t_attrs`: `estacao = \x0b41333230` | `0x0b` é o cabeçalho varlena de 1 byte, seguido de "A320" em ASCII. `ts` é um int64 de 8 B, em µs desde 2000-01-01. |
| `bt_page_items`: a chave `A320, 10h` aponta para `(0,2)` | O índice guarda só **chave → TID**, sem xmin/xmax. A visibilidade é decidida no heap. |
| `od -j 8080 -N 50` no arquivo `base/16384/16441` | Os mesmos 50 bytes no disco (depois do CHECKPOINT). Aparecem o xmin (`365 002` = 0x02F5 = 757) e `A 3 2 0`. |
| Linha com `obs` de 9600 caracteres: 68 B no heap, 5 chunks em `pg_toast.pg_toast_<oid>` | TOAST: o valor grande sai da página e no heap fica só um ponteiro de 18 B. |

## D2 — Escrita e durabilidade: o WAL protege a escrita

**Um INSERT, registro por registro.** Entre os LSNs `0/1C560B0` e `0/1C581F8`, o `pg_waldump`
mostra:

```
Heap        78 B  tx 761  INSERT+INIT   rel 16450 blk 0        ← a tupla
Btree       90 B  tx 761  NEWROOT       rel 16455              ← o índice ganhou raiz
Btree       72 B  tx 761  INSERT_LEAF   rel 16455 blk 1        ← a entrada chave → TID
Transaction 34 B  tx 761  COMMIT                                ← o que o fsync torna durável
```

Antes deles apareceu um `FPI_FOR_HINT` de 8141 B numa página do catálogo. Como o PostgreSQL 18
liga *data checksums* por padrão, até a gravação de *hint bits* (seção 2.2) precisa registrar a
página inteira no WAL. É um exemplo real de amplificação de escrita causada por uma leitura.

**O log crescendo.** Inserir 200 mil leituras levou o LSN de `0/1C5A258` a `0/3A79FF8`: **30 MB de
WAL para uma tabela de 10 MB**. O diretório `pg_wal` passou de 2 para 3 segmentos de 16 MB (o
segmento atual foi de `…0001` para `…0003`). O LSN só cresce, porque o log é sequencial.

**kill -9 e recovery.** A sessão 1 confirmou a leitura `31.2`, e a sessão 2 deixou `99.9` sem
COMMIT. O último checkpoint tinha `redo_lsn = 0/1C2BB30`, e o WAL já estava em `0/3A7A0D0`: as
páginas alteradas existiam só em `shared_buffers` e no WAL. Depois de
`docker compose kill -s SIGKILL db` e do restart, o log mostra:

```
database system was interrupted; last known up at 2026-11-24 19:09:33 UTC
redo starts at 0/1C2BB30
redo done at 0/3A7A0A8 … elapsed: 0.27 s
checkpoint complete: wrote 2167 buffers …
```

A linha `31.2` (xmin 763) existe e a `99.9` não. O recovery reaplicou cerca de 30 MB de WAL desde o
checkpoint. A transação sem COMMIT não tem registro de COMMIT e fica invisível; não há undo a
fazer. **Limite do teste:** o SIGKILL mata os processos, mas o *page cache* do SO sobrevive. Contra
uma queda de energia, o que garante a durabilidade é o `fsync` do WAL no COMMIT, que aqui não foi
exercitado.

## D3 — Concorrência e versões: as sessões A e B

O roteiro da seção 2.2 foi reproduzido com duas conexões reais:

| T | Sessão | Saída real |
|---|---|---|
| 1 | A: `pg_current_xact_id()` | `765` |
| 2 | B (REPEATABLE READ): `pg_current_snapshot()` | `765:765:` |
| 3 | A: `UPDATE … SET temp = 28.4` | `UPDATE 1` |
| 4 | B: `SELECT ctid, xmin, xmax, temp` | `(0,1) \| 764 \| 765 \| 27.9`, sem esperar |
| 5 | A: `COMMIT` | |
| 6 | B: mesmo SELECT | `(0,1) \| 764 \| 765 \| 27.9`, mesmo snapshot |
| 7 | B: `COMMIT` e SELECT | `(0,2) \| 765 \| 0 \| 28.4` |

O snapshot de B (`765:765:`) difere do da aula (`205:206:205`) e mostra um detalhe da
implementação. O `xmax` do snapshot é *o último XID concluído + 1*, não o próximo XID a atribuir.
Por isso o 765 de A, ainda em andamento, já cai em "≥ xmax = futuro" e não precisa aparecer na
lista `xip`. O resultado é o mesmo: para B, a versão nova não existe.

**A página após o update:**

```
lp | t_xmin | t_xmax | t_ctid | hot_updated | heap_only
1  | 764    | 765    | (0,2)  | True        | False     ← versão antiga, "substituída por (0,2)"
2  | 765    | 0      | (0,2)  | False       | True      ← versão nova, só no heap
```

O índice continua apontando para `(0,1)` e `n_tup_hot_upd = 1`. Foi um **HOT update**, como na
Figura 2: a leitura chega pelo índice em (0,1) e segue o `t_ctid` até (0,2).

**Variações.** Em READ COMMITTED, B viu `28.6` dentro da mesma transação logo depois do COMMIT de
A, porque cada comando tira um snapshot novo. Num ROLLBACK (XID 767), `pg_xact_status` retorna
`aborted` e a versão `99.9` **continua fisicamente na página** (lp 4): o rollback é instantâneo, mas
deixa resíduo para o VACUUM.

**Dois escritores.** Enquanto A segurava a linha, `pg_stat_activity` mostrou B com
`wait_event_type = Lock`, `wait_event = transactionid` e `bloqueado_por = [pid de A]`. B esperou
1,50 s. Depois do COMMIT de A:
- em **READ COMMITTED**, B reaplicou o UPDATE sobre a versão nova (resultado `30.0`);
- em **REPEATABLE READ**, B recebeu `ERRO 40001: could not serialize access due to concurrent
  update`, e a aplicação precisa repetir a transação.

Esta é a diferença para o MongoDB (seção 6.2): no PostgreSQL o segundo escritor **espera na fila**
em vez de ser recusado na hora.

## D4 — Limpeza: quem remove o que ficou velho

Tabela com 20 mil linhas, autovacuum desligado só nela:

| Momento | n_dead_tup (estatística) | dead_tuple_count (pgstattuple) | free_percent | Heap / índice |
|---|---|---|---|---|
| Carga inicial | 0 | 0 | 0,52 % | 1024 kB / 632 kB |
| Após 3 UPDATEs de todas as linhas | 59 944 | 20 000 (22,45 %) | 45,99 % | 4072 kB / 1240 kB |
| +1 UPDATE e VACUUM com transação longa aberta | 40 000 | 20 000 | 59,72 % | 5088 kB / 1240 kB |
| VACUUM sem a transação longa | 0 | 0 | 79,65 % | 5088 kB / 1240 kB |
| VACUUM FULL | 0 | 0 | 0,52 % | 1024 kB / 632 kB |

- **Bloat:** três rodadas de UPDATE quadruplicaram o heap e dobraram o índice, porque cada UPDATE
  grava uma linha inteira nova (seção 2.4). A diferença entre 59 944 e 20 000 mostra o *page
  pruning*: parte das versões mortas já foi removida quando as páginas foram acessadas.
- **Horizonte:** com uma sessão REPEATABLE READ aberta, o `VACUUM (VERBOSE)` respondeu
  `20000 are dead but not yet removable`, com `removable cutoff: 778`. É a causa de bloat descrita
  na aula ("transações longas seguram versões antigas").
- **VACUUM comum não encolhe o arquivo:** o espaço vira `free_percent` (79,65 %), reaproveitável
  pela Free Space Map. Só o `VACUUM FULL`, que reescreve a tabela com lock exclusivo (o PG 19 traz
  `REPACK`), devolve espaço ao SO.
- **Freeze:** depois de consumir 3000 XIDs, a tabela tinha `age(relfrozenxid) = 3001` e a tupla
  tinha xmin 780 sem o bit de freeze. Depois de `VACUUM (FREEZE)`: `relfrozenxid = 3781`, idade 0 e
  `HEAP_XMIN_FROZEN` ligado. A tupla passa a ser visível "para sempre", que é a defesa contra o
  wraparound da seção 2.3. Os limites configurados conferem com a aula: `vacuum_freeze_min_age`
  50 M, `autovacuum_freeze_max_age` 200 M, `vacuum_failsafe_age` 1,6 bi.

## D5 — Posição RUM: medições

Tabela de 100 mil linhas (58 B por linha; o campo `temp` ocupa 7 B), PK em `id` e índice em
`(estacao, ts)`.

**U — escrita.** 2000 UPDATEs de uma linha (`temp + 0.1`), cada um em sua transação, depois de um
CHECKPOINT:

| fillfactor | updates HOT | FPIs no WAL | WAL por update | U ÷ campo (7 B) | U ÷ linha (58 B) |
|---|---|---|---|---|---|
| 100 | 1177 / 2000 | 1332 | 5477 B | **782×** | 94× |
| 70 | 2000 / 2000 | 842 | 2590 B | **370×** | 45× |

O full-page write sozinho explica boa parte disso. A primeira mudança numa página após o
checkpoint gerou **38 487 B de WAL** (5 páginas inteiras: heap e índices), e a segunda mudança na
mesma página gerou **130 B**. Com `fillfactor = 100` as páginas estão cheias, então 41 % dos
updates não couberam na página: a versão nova foi para outra página e **a PK e o índice ganharam
entradas novas** (não-HOT, mais FPIs). Com `fillfactor = 70` todos foram HOT e o WAL por update
caiu à metade. É a alavanca "fillfactor < 100 + HOT reduzem U" da Figura 1. No nível do processo,
o backend passou cerca de 10–14 KB a `write()` por update (`wchar` de `/proc/<pid>/io`), porque
cada COMMIT regrava a página de 8 KB do WAL. As páginas de dados ainda são gravadas depois pelo
checkpointer.

**R — leitura.** Buscar uma única leitura (58 B) por `(estacao, ts)`:
- com índice: 4 páginas (raiz e folha da B-tree + heap) → **R ≈ 564×**;
- sem índice (seq scan): 826 páginas → **R ≈ 116 665×**.

**M — espaço.** Dados úteis de 5644 kB ocupavam heap 6608 kB + índices 5312 kB, ou seja,
**M = 2,12** com a tabela recém-limpa. Depois de dois UPDATEs na tabela inteira sem VACUUM, o heap
foi a 19 MB, os índices a 10 MB e **M = 5,39**.

**Posição no triângulo.** O PostgreSQL fica **perto do vértice R**: uma consulta pontual toca 4
páginas graças a índices variados e ao otimizador. Ele **paga em U** (centenas de vezes o campo
alterado em WAL, mais as páginas inteiras depois do checkpoint) e **em M** (cabeçalho de 23 B por
tupla, índices que duplicam as chaves e versões mortas até o VACUUM, com M indo de 2,1 a 5,4).
As alavancas medidas deslocam o motor dentro do triângulo: fillfactor 70 + HOT o aproximam de U, e
VACUUM/VACUUM FULL reduzem M.

## D6 — Uma extensão: busca textual com GIN

Os três textos da Figura 18 viraram `tsvector` (coluna gerada, configuração `portuguese`):

```
Particionamento consistente no Cassandra → 'cassandr':4 'consistent':2 'particion':1
Particionar tabelas no PostgreSQL        → 'particion':1 'postgresql':4 'tabel':2
```

"particionamento" e "particionar" viraram o mesmo radical (`particion`) e "no" foi descartado. A
busca `'particion' & 'consistent'` encontrou só o doc 1. Com "qualquer termo", a ordem saiu
doc 1 > doc 2 = doc 3, como na figura. O ranking nativo (`ts_rank`) é por frequência, não BM25.
Com 50 mil documentos o otimizador escolheu `Bitmap Index Scan on materiais_doc_gin` e tocou 27
páginas.

**Onde o índice mora e quando é atualizado** (teste "grave e busque imediatamente"):
1. A insere "Compactação de SSTables no Cassandra" sem COMMIT. O `EXPLAIN (WAL)` do INSERT mostra
   3 registros (heap + PK + GIN) na **mesma transação**.
2. A busca e **já encontra** o documento; B busca e **não encontra**.
3. Depois do COMMIT de A, B encontra.
4. A insere um rascunho e dá ROLLBACK: o documento some do dado e do índice juntos.

O índice GIN é uma relação comum (`base/16384/24733`, 7392 kB para um heap de 15 MB) e usa o mesmo
buffer pool, o mesmo WAL e o mesmo MVCC. Com `fastupdate`, 200 inserções foram para a *pending
list* (2 páginas, 200 tuplas). `gin_clean_pending_list` as consolidou na árvore principal (0
pendentes). É o padrão **B na forma mais forte** da seção 07: consistência transacional entre dado e
índice, sem o atraso do anexo `mongot` do MongoDB. O custo é disputar os recursos de um único nó.

---

## Síntese

| Pergunta da aula | Resposta medida no PostgreSQL 18 |
|---|---|
| Estrutura primária | Heap de páginas de 8 KB, não ordenado; índices guardam chave → TID (D1) |
| Quem protege a escrita | WAL: só o WAL vai ao disco no COMMIT; recovery reaplicou 30 MB em 0,27 s (D2) |
| Onde ficam as versões antigas | Na própria página do heap, encadeadas por t_ctid (D3) |
| Quem limpa | VACUUM, bloqueado por transações longas; só VACUUM FULL encolhe o arquivo (D4) |
| Posição RUM | Barato em R (564×), paga em U (370–782× em WAL) e em M (2,1 → 5,4) (D5) |
| FTS: consistência índice ↔ dado | Transacional: visível no mesmo COMMIT, desfeito no ROLLBACK (D6) |
