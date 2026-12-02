# PostgreSQL por dentro — Exercício 12

**Aluno:** Carlos Vitor Freitas Santos · **Matrícula:** 20230014111  
**Disciplina:** GDCOC0098 · Big Data (UFPB) · **Engine:** PostgreSQL 18.7  
**Repositório:** <https://github.com/carlosfreits/postgresql-por-dentro>  
**Ambiente:** imagem `postgres:18` no Docker Desktop (Windows 11, WSL2)  
**Como reproduzir:** `python run_all.py --fresh` · saídas completas em `outputs/D1.txt` a `outputs/D6.txt`

Os números deste relatório vieram das saídas reais. XIDs, LSNs e OIDs mudam a cada execução
(aqui o UPDATE do D3 teve XID 765, e não 205 como na Figura 2 da aula).

---

## D1 — Estrutura física

**Pergunta:** como a leitura (A320, 10h, 27.9) fica guardada?

Criei a tabela `inmet`, inseri três leituras e olhei a página com a extensão `pageinspect`.

| O que vi | O que significa |
|---|---|
| Página de 8192 B, `lower = 36`, `upper = 8024` | 24 B de cabeçalho + 3 ponteiros de 4 B no início; as tuplas ficam no fim. O meio é espaço livre. |
| Tuplas em `lp_off` 8136, 8080 e 8024 | As tuplas são gravadas do fim da página para o começo. |
| A320: `t_xmin = 757`, `t_xmax = 0`, `t_ctid = (0,2)` | Cada linha guarda quem a criou (757) e quem a apagou (ninguém). |
| Tupla de 50 B para 26 B de dados | 24 B são só cabeçalho. |
| Índice: `A320, 10h → (0,2)` | O índice guarda só chave → endereço. Não sabe se a linha está viva. |
| `od` no arquivo `base/16384/16441` | Os mesmos bytes no disco, com o xmin 757 e o texto "A320". |
| Texto de 9600 caracteres em `obs` | Foi para a tabela TOAST; na página ficou só um ponteiro de 18 B. |

**Conclusão:** a tabela é um heap de páginas de 8 KB, sem ordem. A visibilidade de cada linha
está na própria tupla (xmin/xmax), não no índice.

## D2 — Escrita e durabilidade

**Pergunta:** qual log protege a escrita e o que acontece num `kill -9`?

O log é o **WAL**. Um único INSERT gerou estes registros (`pg_waldump`):

```
Heap         INSERT        ← a linha
Btree        INSERT_LEAF   ← a entrada no índice
Transaction  COMMIT        ← só isto precisa ir ao disco na hora
```

**O log cresce:** inserir 200 mil linhas gerou **30 MB de WAL para uma tabela de 10 MB**.

**Teste de queda:**
1. Sessão 1 gravou `31.2` e deu COMMIT. Sessão 2 gravou `99.9` sem COMMIT.
2. Derrubei o servidor com `docker compose kill -s SIGKILL db`.
3. Ao subir de novo, o log mostrou `redo starts at 0/1C2BB30` e `redo done … elapsed: 0.27 s`.
4. Resultado: `31.2` estava lá e `99.9` não.

**Conclusão:** no COMMIT só o WAL vai ao disco; as páginas são gravadas depois. Na queda, o
PostgreSQL reaplica o WAL desde o último checkpoint. O que não teve COMMIT simplesmente não
aparece. Limite do teste: o `kill -9` não simula falta de energia, porque o cache do sistema
operacional continua vivo.

## D3 — Concorrência e versões

**Pergunta:** o que B vê enquanto A muda 27.9 para 28.4?

| Passo | Sessão | Resultado |
|---|---|---|
| 1 | A começa | XID 765 |
| 2 | B começa (REPEATABLE READ) | snapshot `765:765:` |
| 3 | A faz `UPDATE … temp = 28.4` | `UPDATE 1` |
| 4 | B lê | `27.9`, sem esperar |
| 5 | A faz COMMIT | |
| 6 | B lê de novo | ainda `27.9` (mesmo snapshot) |
| 7 | B faz COMMIT e lê | `28.4` |

**Onde fica a versão antiga:** na mesma página.

```
lp | t_xmin | t_xmax | t_ctid
1  | 764    | 765    | (0,2)   ← 27.9, versão antiga
2  | 765    | 0      | (0,2)   ← 28.4, versão nova
```

Foi um **HOT update**: o índice continua apontando para (0,1) e segue o `t_ctid` até (0,2).

**Outros casos:**
- Em READ COMMITTED, B vê o valor novo logo após o COMMIT de A (cada comando tira um snapshot novo).
- Num ROLLBACK, a versão nova (`99.9`) continua na página como lixo, esperando o VACUUM.

**Dois escritores:** B ficou **esperando** o lock de A por 1,5 s. Depois do COMMIT de A:
- em READ COMMITTED, B aplicou o seu UPDATE sobre o valor novo;
- em REPEATABLE READ, B recebeu o erro `40001: could not serialize access`.

**Conclusão:** leitor não bloqueia escritor, porque cada um lê a sua versão. Já dois escritores na
mesma linha: o segundo espera na fila.

## D4 — Limpeza

**Pergunta:** quem remove as versões velhas?

Tabela de 20 mil linhas, com autovacuum desligado:

| Momento | Linhas mortas | Espaço livre | Tamanho heap / índice |
|---|---|---|---|
| Carga inicial | 0 | 0,5 % | 1024 kB / 632 kB |
| Depois de 3 UPDATEs em tudo | 20 000 | 46 % | 4072 kB / 1240 kB |
| VACUUM com transação longa aberta | 20 000 | 60 % | 5088 kB / 1240 kB |
| VACUUM sem a transação longa | 0 | 80 % | 5088 kB / 1240 kB |
| VACUUM FULL | 0 | 0,5 % | 1024 kB / 632 kB |

O que a tabela mostra:
- **UPDATE incha a tabela:** o heap ficou 4× maior, porque cada UPDATE grava uma linha nova.
- **Transação longa trava a limpeza:** o VACUUM disse `20000 are dead but not yet removable`.
- **VACUUM comum não diminui o arquivo:** ele só libera espaço para reuso. Só o `VACUUM FULL`
  devolve espaço ao disco.
- **Freeze:** depois de `VACUUM (FREEZE)`, a idade da tabela (`age(relfrozenxid)`) foi de 3001 para
  0 e a tupla ganhou a marca de congelada. Isso evita o problema do wraparound do XID.

**Conclusão:** quem limpa é o VACUUM, e ele depende de não haver transações antigas abertas.

## D5 — Posição RUM

**Pergunta:** quanto o PostgreSQL gasta a mais para ler, escrever e guardar?

Tabela de 100 mil linhas de 58 B, com dois índices.

**U (escrita):** 2000 UPDATEs de um campo de 7 B, um por transação.

| fillfactor | Updates HOT | WAL por update | Amplificação (÷ 7 B) |
|---|---|---|---|
| 100 | 1177 de 2000 | 5477 B | **782×** |
| 70 | 2000 de 2000 | 2590 B | **370×** |

Com a página cheia (fillfactor 100), 41 % dos updates não couberam na mesma página e os índices
ganharam entradas novas. Deixando 30 % livre (fillfactor 70), todos foram HOT e o WAL caiu pela
metade. A primeira alteração de cada página após um checkpoint grava a página inteira no WAL, e
isso explica boa parte do custo.

**R (leitura):** buscar uma linha de 58 B.
- Com índice: 4 páginas lidas → **R ≈ 564×**.
- Sem índice: 826 páginas → **R ≈ 116 665×**.

**M (espaço):** 5,6 MB de dados ocupavam 11,9 MB (tabela + índices) → **M = 2,1**. Depois de dois
UPDATEs em tudo, sem VACUUM → **M = 5,4**.

**Posição no triângulo:** o PostgreSQL fica **perto do R** (leitura barata com índice) e **paga em U
e em M**. Isso confere com a Figura 1 da aula. As alavancas funcionam: fillfactor menor reduz U, e
VACUUM reduz M.

## D6 — Extensão: busca textual (FTS)

**Pergunta:** onde mora o índice de texto e ele é atualizado junto com o dado?

Os três textos da Figura 18 viraram `tsvector` (dicionário `portuguese`):

```
Particionamento consistente no Cassandra → 'cassandr' 'consistent' 'particion'
Particionar tabelas no PostgreSQL        → 'particion' 'postgresql' 'tabel'
```

"Particionamento" e "particionar" viraram a mesma raiz, e "no" foi descartado. A busca pelos dois
termos achou só o doc 1, como na aula. Com 50 mil documentos o PostgreSQL usou o índice GIN.

**Teste "grave e busque imediatamente":**
1. A inseriu um texto sem COMMIT → A já encontra; B não encontra.
2. A deu COMMIT → B encontra.
3. A inseriu outro texto e deu ROLLBACK → sumiu do dado e do índice.

**Conclusão:** o índice GIN é uma tabela comum do banco. É atualizado na **mesma transação** que o
dado, usa o mesmo WAL e some junto no ROLLBACK. No MongoDB, por exemplo, o índice fica em outro
processo e pode atrasar. O ponto fraco é que o ranking nativo (`ts_rank`) é simples, não BM25.

---

## Resumo

| Pergunta | Resposta no PostgreSQL |
|---|---|
| Como o dado é guardado? | Heap de páginas de 8 KB; o índice guarda só chave → endereço (D1) |
| O que protege a escrita? | WAL; a recuperação reaplicou 30 MB em 0,27 s (D2) |
| Onde fica a versão antiga? | Na mesma página, ligada pelo `t_ctid` (D3) |
| Quem limpa? | VACUUM, que é travado por transações longas (D4) |
| Posição RUM | Barato em leitura; paga em escrita (370–782×) e espaço (2,1–5,4×) (D5) |
| Índice de texto | Atualizado na mesma transação que o dado (D6) |
