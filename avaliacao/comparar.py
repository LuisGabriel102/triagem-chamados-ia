"""Junta as avaliações com IA numa tabela só, para comparar os modelos.

Uso (depois de rodar a avaliação de cada modelo):
    python -m avaliacao.comparar

Lê avaliacao/resultados/ia*.json e grava avaliacao/resultados/comparacao.md.
A tabela tem uma linha por medida e uma coluna por modelo, na ordem Claude, Gemini e Azure.
Com um modelo de cada provedor, são três colunas.
"""

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

PASTA_RESULTADOS = Path(__file__).parent / "resultados"
ORDEM_DOS_PROVEDORES = {"anthropic": 0, "gemini": 1, "azure": 2}
NOME_CURTO = {"anthropic": "Claude", "gemini": "Gemini", "azure": "Azure OpenAI"}


def carregar(pasta: Path) -> list[dict[str, Any]]:
    avaliacoes = [json.loads(p.read_text("utf-8")) for p in sorted(pasta.glob("ia*.json"))]
    # Rodadas antigas não gravavam o provedor: eram todas do Claude.
    for avaliacao in avaliacoes:
        avaliacao["provedor"] = avaliacao.get("provedor") or "anthropic"
    return sorted(
        avaliacoes,
        key=lambda a: (ORDEM_DOS_PROVEDORES.get(a["provedor"], 9), a.get("modelo") or ""),
    )


def _porcentagem(parte: int, todo: int) -> str:
    return f"{parte / todo:.0%}" if todo else "—"


def _dolar(valor: float) -> str:
    return "US$ " + f"{valor:.6f}".replace(".", ",")


def _segundos(milissegundos: float) -> str:
    return f"{milissegundos / 1000:.1f} s".replace(".", ",")


def _acerto(campo: str) -> Callable[[dict[str, Any]], str]:
    return lambda r: _porcentagem(r["acertos"][campo], r["total_chamados"])


# Cada linha da tabela: o nome da medida e como ler o valor no resumo de uma avaliação.
MEDIDAS: list[tuple[str, Callable[[dict[str, Any]], str]]] = [
    ("Categoria", _acerto("categoria")),
    ("Prioridade", _acerto("prioridade")),
    ("Sentimento", _acerto("sentimento")),
    ("Pedido", _acerto("numero_pedido")),
    ("Os 4 campos", lambda r: _porcentagem(r["todos_os_campos_certos"], r["total_chamados"])),
    ("Urgentes", lambda r: f"{r['urgentes_reconhecidos']} de {r['urgentes']}"),
    ("Revisão humana", lambda r: _porcentagem(r["enviados_para_revisao"], r["total_chamados"])),
    ("Quedas para o plano B", lambda r: str(r["quedas_para_o_plano_b"])),
    ("Custo por chamado", lambda r: _dolar(r["custo_medio_usd"])),
    ("Tempo médio", lambda r: _segundos(r["tempo_medio_ms"])),
]


def _titulo(avaliacao: dict[str, Any]) -> str:
    nome = NOME_CURTO.get(avaliacao["provedor"], avaliacao["provedor"])
    return f"{nome} (`{avaliacao.get('modelo')}`)"


def tabela(avaliacoes: list[dict[str, Any]]) -> str:
    linhas = [
        "# Comparação dos modelos no mesmo gabarito",
        "",
        "Os mesmos 40 chamados de teste, com as mesmas regras e as mesmas conferências.",
        "O conjunto é pequeno e foi escrito junto com os critérios do prompt: serve para "
        "comparar os modelos entre si, não para prometer acerto em produção.",
        "",
        "| Medida | " + " | ".join(_titulo(a) for a in avaliacoes) + " |",
        "|---|" + "---|" * len(avaliacoes),
    ]
    for nome, valor in MEDIDAS:
        celulas = [valor(avaliacao["resumo"]) for avaliacao in avaliacoes]
        linhas.append(f"| {nome} | " + " | ".join(celulas) + " |")
    rodadas = [avaliacao.get("quando", "—") for avaliacao in avaliacoes]
    linhas.append("| Rodada | " + " | ".join(rodadas) + " |")
    return "\n".join(linhas) + "\n"


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(description="Compara as avaliações com IA numa tabela.")
    leitor.add_argument("--pasta", type=Path, default=PASTA_RESULTADOS)
    args = leitor.parse_args(argumentos)

    avaliacoes = carregar(args.pasta)
    if len(avaliacoes) < 2:
        print(
            "Preciso de pelo menos duas avaliações com IA em "
            f"{args.pasta} (ia.json, ia_<modelo>.json).",
            file=sys.stderr,
        )
        return 1
    texto = tabela(avaliacoes)
    (args.pasta / "comparacao.md").write_text(texto, "utf-8")
    print(texto)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
