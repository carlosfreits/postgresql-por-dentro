# PostgreSQL por dentro — Exercício 12 (GDCOC0098 · Big Data)

| | |
|---|---|
| **Aluno** | Carlos Vitor Freitas Santos |
| **Matrícula** | 20230014111 |
| **Disciplina** | GDCOC0098 · Big Data — Centro de Informática, UFPB |
| **Engine sorteado** | PostgreSQL 18 |

Demonstrações reproduzíveis de como os conceitos da aula *Anatomia de data engines* aparecem
dentro do **PostgreSQL 18**: estrutura física, WAL e crash recovery, MVCC, VACUUM e freeze,
amplificações RUM e busca textual transacional.

| Demo | Arquivo | Saída real |
|---|---|---|
| D1 Estrutura física | `demos/d1_estrutura.py` | `outputs/D1.txt` |
| D2 Escrita e durabilidade | `demos/d2_durabilidade.py` | `outputs/D2.txt` |
| D3 Concorrência e versões | `demos/d3_concorrencia.py` | `outputs/D3.txt` |
| D4 Limpeza | `demos/d4_limpeza.py` | `outputs/D4.txt` |
| D5 Posição RUM | `demos/d5_rum.py` | `outputs/D5.txt` |
| D6 Uma extensão (FTS + GIN) | `demos/d6_fts.py` | `outputs/D6.txt` |

## Entregáveis (seção 12 da aula)

| Pedido no enunciado | Onde está |
|---|---|
| 1. Repositório reproduzível: `docker-compose.yml` + scripts que executam D1–D6 do zero | [`docker-compose.yml`](docker-compose.yml), [`run_all.py`](run_all.py), [`demos/`](demos/) |
| 2. Saídas reais de cada demonstração | [`outputs/D1.txt`](outputs/D1.txt) … [`outputs/D6.txt`](outputs/D6.txt) |
| 3. Relatório curto (4–6 páginas) ligando cada evidência ao conceito da aula | [`RELATORIO.pdf`](RELATORIO.pdf) (4 páginas) · versão Markdown: [`RELATORIO.md`](RELATORIO.md) |

## Requisitos

- Docker com Docker Compose v2
- Python 3.10+ (testado com 3.14)

## Como rodar do zero

```bash
cp .env.example .env            # ajuste a senha se quiser
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt     # Linux/macOS: .venv/bin/pip
.venv/Scripts/python run_all.py --fresh           # Linux/macOS: .venv/bin/python
```

`--fresh` apaga o volume (`docker compose down -v`), sobe o PostgreSQL 18, cria as extensões
`pageinspect` e `pgstattuple` (`init/01_extensions.sql`) e roda D1–D6 em sequência. Cada demo
recria as próprias tabelas, então também pode rodar sozinha:

```bash
cd demos && ../.venv/Scripts/python d3_concorrencia.py
```

Atenção: **D2 derruba o servidor com SIGKILL** (`docker compose kill -s SIGKILL db`) e o sobe de
novo para mostrar o crash recovery.

## O que fica de fora do contêiner

Os scripts rodam no host e falam com o banco em `127.0.0.1:PG_PORT` (padrão 5440). A porta é publicada só no loopback, então o banco não fica acessível pela rede; troque a senha de exemplo do `.env`. Quando precisam
de algo de dentro do contêiner (`pg_waldump`, `od` no arquivo da tabela, `/proc/<pid>/io`), usam
`docker compose exec`.

## Observações

- Os números (XIDs, LSNs, OIDs de arquivo, tempos) mudam a cada execução; o relatório cita os de
  `outputs/` desta versão do repositório.
- `write_bytes` de `/proc/<pid>/io` é instável no Docker Desktop/WSL2 (disco virtual); por isso a
  medida principal de amplificação de escrita no D5 é o WAL gerado.
