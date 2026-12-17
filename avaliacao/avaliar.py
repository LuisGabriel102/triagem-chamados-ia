"""Mede o acerto da triagem nos chamados de teste com gabarito.

Uso:
    python -m avaliacao.avaliar --modo regras   # plano B, sem IA, roda em qualquer lugar
    python -m avaliacao.avaliar --modo ia       # a IA do .env (PROVEDOR_IA)
    python -m avaliacao.avaliar --modo ia --provedor gemini --modelo gemini-3.8-flash
    python -m avaliacao.avaliar --modo ia --provedor azure   # a implantação do .env

O relatório aparece na tela e fica salvo em avaliacao/resultados/: `ia.md` para o Claude
e `ia_<modelo>.md` para o Gemini e o Azure. Para juntar tudo numa tabela:
python -m avaliacao.comparar
"""

import argparse
import json
import re
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import Configuracao
from app.esquemas import Canal
from app.precos import Precos, modelo_com_preco, precos_do_provedor
from app.servico import ServicoTriagem, criar_servico

PASTA = Path(__file__).parent
ARQUIVO_CHAMADOS = PASTA / "chamados_teste.jsonl"
PASTA_RESULTADOS = PASTA / "resultados"
CAMPOS = ("categoria", "prioridade", "sentimento", "numero_pedido")
NOMES = {
    "categoria": "categoria",
    "prioridade": "prioridade",
    "sentimento": "sentimento",
    "numero_pedido": "número do pedido",
}
NOME_DO_PROVEDOR = {
    "anthropic": "Claude, da Anthropic",
    "gemini": "Gemini, no Vertex AI",
    "azure": "Azure OpenAI, no Microsoft Foundry",
}
SEM_IA = {
    "anthropic": "Defina ANTHROPIC_API_KEY no arquivo .env para avaliar a IA.",
    "gemini": "Defina GOOGLE_CLOUD_PROJECT no arquivo .env para avaliar o Gemini "
    "(e faça o login: gcloud auth application-default login).",
    "azure": "Defina AZURE_OPENAI_ENDPOINT e AZURE_OPENAI_DEPLOYMENT no arquivo .env para "
    "avaliar o Azure (e faça o login: az login).",
}
# O nome do modelo que o preço procura, para a mensagem de "sem preço".
VARIAVEL_DO_MODELO = {"gemini": "MODELO_GEMINI", "azure": "MODELO_AZURE"}


def carregar_chamados(caminho: Path = ARQUIVO_CHAMADOS) -> list[dict[str, Any]]:
    linhas = caminho.read_text("utf-8").splitlines()
    return [json.loads(linha) for linha in linhas if linha.strip()]


def dado_sobrou(dado: str, texto_mascarado: str) -> bool:
    """O dado pessoal continua no texto que iria para a IA?"""
    if "@" in dado:
        return dado in texto_mascarado
    return re.sub(r"\D", "", dado) in re.sub(r"\D", "", texto_mascarado)


def avaliar(servico: ServicoTriagem, chamados: list[dict[str, Any]]) -> list[dict[str, Any]]:
    linhas = []
    for chamado in chamados:
        resultado = servico.triar(chamado["texto"], Canal(chamado["canal"]))
        triagem, uso = resultado.triagem, resultado.uso
        previsto = {
            "categoria": triagem.categoria.value,
            "prioridade": triagem.prioridade.value,
            "sentimento": triagem.sentimento.value,
            "numero_pedido": triagem.numero_pedido,
        }
        gabarito = chamado["gabarito"]
        dados_pessoais = chamado.get("dados_pessoais", [])
        linhas.append(
            {
                "id": chamado["id"],
                "gabarito": gabarito,
                "previsto": previsto,
                "acertos": {campo: previsto[campo] == gabarito[campo] for campo in CAMPOS},
                "origem": resultado.origem.value,
                "revisao_humana": resultado.revisao_humana,
                "motivos_revisao": resultado.motivos_revisao,
                "confianca": triagem.confianca,
                "dados_pessoais": len(dados_pessoais),
                "dados_que_sobraram": sum(
                    dado_sobrou(d, resultado.texto_mascarado) for d in dados_pessoais
                ),
                "tokens_entrada": uso.tokens_entrada
                + uso.tokens_cache_escrita
                + uso.tokens_cache_leitura,
                "tokens_cache_leitura": uso.tokens_cache_leitura,
                "tokens_saida": uso.tokens_saida,
                "custo_usd": resultado.custo_usd,
                "tempo_ms": resultado.tempo_ms,
            }
        )
    return linhas


def _taxa(parte: int, total: int) -> float | None:
    return round(parte / total, 4) if total else None


def resumir(linhas: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(linhas)
    acertos = {campo: sum(linha["acertos"][campo] for linha in linhas) for campo in CAMPOS}
    liberados = [linha for linha in linhas if not linha["revisao_humana"]]
    urgentes = [linha for linha in linhas if linha["gabarito"]["prioridade"] == "urgente"]
    custo_total = sum(linha["custo_usd"] for linha in linhas)
    trocas = Counter(
        f"{linha['gabarito']['categoria']} → {linha['previsto']['categoria']}"
        for linha in linhas
        if not linha["acertos"]["categoria"]
    )
    return {
        "total_chamados": total,
        "acertos": acertos,
        "taxa_acerto": {campo: _taxa(n, total) for campo, n in acertos.items()},
        "todos_os_campos_certos": sum(all(linha["acertos"].values()) for linha in linhas),
        "enviados_para_revisao": total - len(liberados),
        "liberados_sem_revisao": len(liberados),
        # Quando o sistema decide sozinho, quantas vezes acerta categoria e prioridade juntas.
        "liberados_certos": sum(
            linha["acertos"]["categoria"] and linha["acertos"]["prioridade"] for linha in liberados
        ),
        "urgentes": len(urgentes),
        "urgentes_reconhecidos": sum(
            linha["previsto"]["prioridade"] == "urgente" for linha in urgentes
        ),
        "urgentes_sem_olhar_humano": sum(not linha["revisao_humana"] for linha in urgentes),
        "dados_pessoais": sum(linha["dados_pessoais"] for linha in linhas),
        "dados_que_sobraram": sum(linha["dados_que_sobraram"] for linha in linhas),
        "quedas_para_o_plano_b": sum(linha["origem"] == "regras" for linha in linhas),
        "custo_total_usd": round(custo_total, 6),
        "custo_medio_usd": round(custo_total / total, 8) if total else 0.0,
        "tempo_medio_ms": round(sum(linha["tempo_ms"] for linha in linhas) / total, 1)
        if total
        else 0.0,
        "tokens_entrada_medio": round(sum(linha["tokens_entrada"] for linha in linhas) / total)
        if total
        else 0,
        "tokens_saida_medio": round(sum(linha["tokens_saida"] for linha in linhas) / total)
        if total
        else 0,
        "trocas_de_categoria": dict(trocas.most_common()),
    }


def relatorio(
    modo: str,
    modelo: str | None,
    quando: str,
    resumo: dict,
    linhas: list,
    provedor: str | None = None,
    precos: Precos | None = None,
) -> str:
    total = resumo["total_chamados"]

    def fracao(parte: int, todo: int) -> str:
        return f"{parte}/{todo} ({parte / todo:.0%})" if todo else "—"

    if modelo:
        origem = f"com o modelo `{modelo}`"
        if provedor in NOME_DO_PROVEDOR:
            origem += f" ({NOME_DO_PROVEDOR[provedor]})"
    else:
        origem = "sem IA, só com o plano B por regras"
    partes = [
        f"# Avaliação: modo `{modo}`",
        "",
        f"Rodada em {quando}, {origem}.",
        f"Conjunto: {total} chamados escritos para teste, com gabarito "
        "(`avaliacao/chamados_teste.jsonl`).",
    ]
    if modelo and precos:
        partes.append(
            f"Preço usado no custo: US$ {precos.entrada:g} por milhão de tokens de entrada "
            f"e US$ {precos.saida:g} por milhão de saída."
        )
    partes += [
        "",
        "| Medida | Resultado |",
        "|---|---|",
    ]
    for campo in CAMPOS:
        partes.append(f"| Acerto de {NOMES[campo]} | {fracao(resumo['acertos'][campo], total)} |")
    partes += [
        f"| Os 4 campos certos no mesmo chamado | "
        f"{fracao(resumo['todos_os_campos_certos'], total)} |",
        f"| Urgentes reconhecidos como urgentes | "
        f"{fracao(resumo['urgentes_reconhecidos'], resumo['urgentes'])} |",
        f"| Urgentes liberados sem olhar humano | {resumo['urgentes_sem_olhar_humano']} |",
        f"| Enviados para revisão humana | {fracao(resumo['enviados_para_revisao'], total)} |",
        f"| Liberados sem revisão com categoria e prioridade certas | "
        f"{fracao(resumo['liberados_certos'], resumo['liberados_sem_revisao'])} |",
        f"| Dados pessoais que sobraram no texto enviado à IA | "
        f"{resumo['dados_que_sobraram']} de {resumo['dados_pessoais']} |",
        f"| Quedas para o plano B | {resumo['quedas_para_o_plano_b']} |",
        f"| Custo total | US$ {resumo['custo_total_usd']:.4f} |",
        f"| Custo médio por chamado | US$ {resumo['custo_medio_usd']:.6f} |",
        f"| Tempo médio por chamado | {resumo['tempo_medio_ms']:.0f} ms |",
        "",
        "## Onde errou",
        "",
        "| Chamado | Campo | Gabarito | Resultado |",
        "|---|---|---|---|",
    ]
    for linha in linhas:
        for campo in CAMPOS:
            if not linha["acertos"][campo]:
                esperado = linha["gabarito"][campo] or "—"
                obtido = linha["previsto"][campo] or "—"
                partes.append(f"| {linha['id']} | {NOMES[campo]} | {esperado} | {obtido} |")
    return "\n".join(partes) + "\n"


def nome_do_arquivo(modo: str, config: Configuracao | None) -> str:
    """`regras` e `ia` (Claude) como sempre; o Gemini e o Azure ganham um arquivo por modelo."""
    if modo == "ia" and config is not None and config.provedor_ia in ("gemini", "azure"):
        modelo, _ = modelo_com_preco(config)
        return f"ia_{modelo}"
    return modo


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(description="Mede o acerto da triagem com o gabarito.")
    leitor.add_argument("--modo", choices=("regras", "ia"), default="regras")
    leitor.add_argument(
        "--provedor", choices=tuple(NOME_DO_PROVEDOR), help="padrão: PROVEDOR_IA do .env"
    )
    leitor.add_argument(
        "--modelo",
        help="troca o modelo do Claude ou do Gemini (ex.: gemini-3.8-flash). "
        "No Azure, o modelo é o da implantação do .env",
    )
    leitor.add_argument("--saida", type=Path, default=PASTA_RESULTADOS)
    args = leitor.parse_args(argumentos)

    config: Configuracao | None = None
    precos: Precos | None = None
    if args.modo == "ia":
        config = Configuracao()
        provedor = args.provedor or config.provedor_ia
        ajustes: dict[str, str] = {"provedor_ia": provedor}
        if args.modelo and provedor == "azure":
            print(
                "No Azure, o modelo é o da implantação: troque AZURE_OPENAI_DEPLOYMENT e "
                "MODELO_AZURE no .env, sem --modelo.",
                file=sys.stderr,
            )
            return 1
        if args.modelo:
            ajustes["modelo_gemini" if provedor == "gemini" else "modelo_llm"] = args.modelo
        config = config.model_copy(update=ajustes)
        precos = precos_do_provedor(config)
        if not precos.conhecido:
            modelo, tabela = modelo_com_preco(config)
            variavel = VARIAVEL_DO_MODELO[provedor]
            inicio = (
                f"O modelo {modelo} não está na tabela de preços (app/precos.py)."
                if modelo
                else f"Defina {variavel} no .env: o modelo que roda na implantação."
            )
            print(f"{inicio} Modelos com preço: {', '.join(tabela)}.", file=sys.stderr)
            return 1
        servico = criar_servico(config)
        if not servico.ia_configurada:
            print(SEM_IA[provedor], file=sys.stderr)
            return 1
    else:
        servico = ServicoTriagem()

    chamados = carregar_chamados()
    if args.modo == "ia":
        # O primeiro chamado vai sozinho: se a IA falhar logo de cara (login, projeto,
        # modelo), a avaliação para aqui, antes de gastar com os outros.
        linhas = avaliar(servico, chamados[:1])
        if linhas[0]["origem"] != "ia":
            motivo = "; ".join(linhas[0]["motivos_revisao"])
            print(f"A primeira chamada à IA falhou: {motivo}. Nada foi gravado.", file=sys.stderr)
            return 1
        linhas += avaliar(servico, chamados[1:])
    else:
        linhas = avaliar(servico, chamados)
    resumo = resumir(linhas)
    quando = datetime.now(UTC).strftime("%d/%m/%Y %H:%M UTC")
    provedor_usado = config.provedor_ia if config else None
    texto = relatorio(args.modo, servico.modelo, quando, resumo, linhas, provedor_usado, precos)

    nome = nome_do_arquivo(args.modo, config)
    args.saida.mkdir(parents=True, exist_ok=True)
    (args.saida / f"{nome}.md").write_text(texto, "utf-8")
    detalhes = {
        "modo": args.modo,
        "provedor": provedor_usado,
        "modelo": servico.modelo,
        "precos_usd_mtok": {"entrada": precos.entrada, "saida": precos.saida} if precos else None,
        "quando": quando,
        "resumo": resumo,
        "chamados": linhas,
    }
    (args.saida / f"{nome}.json").write_text(
        json.dumps(detalhes, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    print(texto)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
