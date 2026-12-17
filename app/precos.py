"""Preço de cada modelo, para calcular o custo de cada triagem.

Os preços são em dólar por milhão de tokens.
"""

from dataclasses import dataclass
from datetime import date

from app.config import Configuracao

# Claude: ler do cache custa 10% do preço de entrada; gravar nele (validade de 5 minutos)
# custa 25% a mais que a entrada normal.
CACHE_LEITURA_CLAUDE = 0.10
CACHE_ESCRITA_CLAUDE = 1.25

# Gemini no Vertex AI, endpoint global. Fonte: página de preços do Vertex AI, conferida em
# 11/11/2026 (https://cloud.google.com/vertex-ai/generative-ai/pricing).
# Cada modelo tem uma lista de períodos: (último dia do preço, entrada, saída).
# O primeiro período ainda válido vale; None = sem data para acabar.
# No Gemini, os tokens de raciocínio são cobrados como saída.
PRECOS_GEMINI: dict[str, list[tuple[date | None, float, float]]] = {
    "gemini-3.5-flash-lite": [(None, 0.30, 2.50)],
    "gemini-3.5-flash": [(None, 1.50, 9.00)],
    # Preço de lançamento até 31/12/2026. Depois, o preço cheio.
    "gemini-3.8-flash": [(date(2026, 12, 31), 0.75, 3.75), (None, 1.50, 7.50)],
}
# O cache do Gemini é automático: não cobra para gravar, e ler custa 10% da entrada.
CACHE_LEITURA_GEMINI = 0.10
# Fora do endpoint global, o Vertex AI cobra 10% a mais.
ACRESCIMO_FORA_DO_GLOBAL = 1.10

# Azure OpenAI no Microsoft Foundry, implantação Global Standard. Página oficial de preços:
# https://azure.microsoft.com/pricing/details/cognitive-services/openai-service/
# A página só mostra os valores no navegador. Os números abaixo são os da API pública de preços
# do Azure (https://prices.azure.com/api/retail/prices), conferidos em 17/12/2026.
# Cada modelo: (entrada, saída, leitura do cache, gravação no cache). Os dois últimos são
# frações do preço de entrada.
# - Ler do cache custa 10% da entrada (25% no gpt-4.1).
# - Até o GPT-5.5, gravar no cache não custa a mais: o token gravado sai pelo preço de entrada.
#   Do GPT-5.6 em diante, gravar custa 25% a mais (cache de 30 minutos, o padrão).
# - Os modelos "luna" têm um preço para contexto curto e outro para longo. O prompt da triagem
#   tem uns 2 mil tokens: vale o curto.
# - No Azure, o raciocínio já vem somado aos tokens de saída e é cobrado como saída.
PRECOS_AZURE: dict[str, tuple[float, float, float, float]] = {
    "gpt-6-luna": (0.10, 0.50, 0.10, 1.25),
    "gpt-5.6-luna": (0.20, 1.20, 0.10, 1.25),
    "gpt-5.4-mini": (0.75, 4.50, 0.10, 1.0),
    "gpt-5.4-nano": (0.20, 1.25, 0.10, 1.0),
    "gpt-5-mini": (0.25, 2.00, 0.10, 1.0),
    "gpt-5-nano": (0.05, 0.40, 0.10, 1.0),
    "gpt-4.1-mini": (0.40, 1.60, 0.25, 1.0),
    "gpt-4.1-nano": (0.10, 0.40, 0.25, 1.0),
}
# Implantação Data Zone ou Regional: 10% a mais que a Global (conferido na mesma API).
ACRESCIMO_AZURE_FORA_DO_GLOBAL = 1.10


@dataclass(frozen=True)
class Precos:
    entrada: float
    saida: float
    # Frações do preço de entrada cobradas pelos tokens lidos do cache e gravados nele.
    cache_leitura: float
    cache_escrita: float
    # False quando o modelo não está na tabela: aí o custo calculado não vale.
    conhecido: bool = True


def preco_gemini(modelo: str, local: str = "global", hoje: date | None = None) -> Precos:
    periodos = PRECOS_GEMINI.get(modelo)
    if not periodos:
        return Precos(0.0, 0.0, CACHE_LEITURA_GEMINI, 0.0, conhecido=False)
    dia = hoje or date.today()
    entrada, saida = next((e, s) for ate, e, s in periodos if ate is None or dia <= ate)
    fator = 1.0 if local == "global" else ACRESCIMO_FORA_DO_GLOBAL
    return Precos(
        entrada=round(entrada * fator, 6),
        saida=round(saida * fator, 6),
        cache_leitura=CACHE_LEITURA_GEMINI,
        cache_escrita=0.0,
    )


def preco_azure(modelo: str, tipo_implantacao: str = "global") -> Precos:
    precos = PRECOS_AZURE.get(modelo)
    if precos is None:
        return Precos(0.0, 0.0, 0.0, 0.0, conhecido=False)
    entrada, saida, cache_leitura, cache_escrita = precos
    fator = 1.0 if tipo_implantacao == "global" else ACRESCIMO_AZURE_FORA_DO_GLOBAL
    return Precos(
        entrada=round(entrada * fator, 6),
        saida=round(saida * fator, 6),
        cache_leitura=cache_leitura,
        cache_escrita=cache_escrita,
    )


def modelo_com_preco(config: Configuracao) -> tuple[str, list[str]]:
    """O modelo que o preço procura e os modelos da tabela, no Gemini e no Azure."""
    if config.provedor_ia == "azure":
        return config.modelo_azure, list(PRECOS_AZURE)
    return config.modelo_gemini, list(PRECOS_GEMINI)


def precos_do_provedor(config: Configuracao, hoje: date | None = None) -> Precos:
    """O preço do modelo que a configuração escolheu."""
    if config.provedor_ia == "gemini":
        return preco_gemini(config.modelo_gemini, config.google_cloud_location, hoje)
    if config.provedor_ia == "azure":
        return preco_azure(config.modelo_azure, config.tipo_implantacao_azure)
    return Precos(
        entrada=config.preco_entrada_usd_mtok,
        saida=config.preco_saida_usd_mtok,
        cache_leitura=CACHE_LEITURA_CLAUDE,
        cache_escrita=CACHE_ESCRITA_CLAUDE,
    )
