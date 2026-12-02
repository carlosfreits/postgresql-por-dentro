"""Executa D1–D6 do zero e grava as saídas reais em outputs/.

Uso:
    python run_all.py           # sobe o contêiner (se preciso) e roda tudo
    python run_all.py --fresh   # apaga o volume antes (docker compose down -v)
"""
from __future__ import annotations

import argparse
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "demos"))

import d1_estrutura  # noqa: E402
import d2_durabilidade  # noqa: E402
import d3_concorrencia  # noqa: E402
import d4_limpeza  # noqa: E402
import d5_rum  # noqa: E402
import d6_fts  # noqa: E402
from common import compose, wait_ready  # noqa: E402

DEMOS = (d1_estrutura, d2_durabilidade, d3_concorrencia, d4_limpeza, d5_rum, d6_fts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fresh", action="store_true", help="recria o banco do zero")
    args = parser.parse_args()

    if args.fresh:
        print(compose("down", "-v"))
    print(compose("up", "-d", "--wait"))
    wait_ready()

    failures = []
    for module in DEMOS:
        started = time.monotonic()
        try:
            module.main()
        except Exception as exc:  # registra e segue para a próxima demonstração
            print(f"\n!!! {module.__name__} falhou:\n{traceback.format_exc()}", file=sys.stderr)
            failures.append(f"{module.__name__}: {type(exc).__name__}: {exc}")
        print(f"\n>>> {module.__name__} levou {time.monotonic() - started:.1f} s\n")

    if failures:
        sys.exit("Falharam:\n" + "\n".join(failures))
    print("D1–D6 concluídas. Saídas em outputs/D1.txt … outputs/D6.txt")


if __name__ == "__main__":
    main()
