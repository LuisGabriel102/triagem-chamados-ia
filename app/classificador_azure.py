"""Classificação do chamado com o Azure OpenAI, implantado no Microsoft Foundry.

Faz o mesmo papel do Claude (app/classificador.py) e do Gemini (app/classificador_gemini.py):
as mesmas regras no prompt, o mesmo formato de resposta e as mesmas conferências depois, no
serviço. A resposta vem em JSON preso a um esquema, em modo estrito (saída estruturada).

Não usa chave. O login é o do Microsoft Entra ID no computador:
    az login
e a conta precisa do papel "Cognitive Services OpenAI User" no recurso do Azure.
"""

import copy
import json
import logging
from typing import Any

import openai
from azure.core.exceptions import ClientAuthenticationError
from azure.identity import DefaultAzureCredential, get_bearer_token_provider
from pydantic import ValidationError

from app.classificador import (
    FERRAMENTA_TRIAGEM,
    NEGOCIO_PADRAO,
    NOME_FERRAMENTA,
    ErroClassificador,
    ResultadoIA,
    Uso,
    montar_mensagem,
    montar_prompt_sistema_json,
)
from app.config import Configuracao
from app.esquemas import Triagem

log = logging.getLogger(__name__)

# Escopo do token do Entra ID no endpoint v1 do Azure OpenAI (documentação do Microsoft Foundry).
ESCOPO_ENTRA_ID = "https://ai.azure.com/.default"

# O formato da ferramenta do Claude serve igual no modo estrito do Azure: todos os campos
# obrigatórios, nenhum campo extra e o pedido opcional como ["string", "null"]. Sai da mesma
# fonte (FERRAMENTA_TRIAGEM): mudou um, mudou o outro. A justificativa continua primeiro.
FORMATO_AZURE: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": NOME_FERRAMENTA,
        "description": FERRAMENTA_TRIAGEM["description"],
        "strict": True,
        "schema": copy.deepcopy(FERRAMENTA_TRIAGEM["input_schema"]),
    },
}


def ler_uso_azure(uso: Any) -> Uso:
    """Converte a contagem do Azure para o formato do serviço.

    No Azure, `prompt_tokens` inclui os tokens lidos do cache e os gravados nele, e o
    raciocínio já vem somado em `completion_tokens`. No serviço, `tokens_entrada` não
    inclui o cache.
    """

    def inteiro(objeto: Any, nome: str) -> int:
        return int(getattr(objeto, nome, 0) or 0)

    detalhes = getattr(uso, "prompt_tokens_details", None)
    entrada = inteiro(uso, "prompt_tokens")
    leitura = min(inteiro(detalhes, "cached_tokens"), entrada)
    escrita = min(inteiro(detalhes, "cache_write_tokens"), entrada - leitura)
    return Uso(
        tokens_entrada=entrada - leitura - escrita,
        tokens_saida=inteiro(uso, "completion_tokens"),
        tokens_cache_escrita=escrita,
        tokens_cache_leitura=leitura,
    )


def _detalhe_do_erro(erro: openai.APIError) -> str:
    """Tipo e código do erro, sem o texto do Azure (que fica só no log)."""
    codigo = getattr(erro, "status_code", None)
    detalhe = f"{type(erro).__name__} {codigo}" if codigo else type(erro).__name__
    if codigo in (401, 403):
        detalhe += "; confira o papel Cognitive Services OpenAI User no recurso"
    return detalhe


class ClassificadorAzure:
    def __init__(
        self,
        cliente: Any,
        implantacao: str,
        modelo: str = "",
        raciocinio: str = "low",
        max_tokens: int = 4096,
        negocio: str = NEGOCIO_PADRAO,
    ) -> None:
        self._cliente = cliente
        self.implantacao = implantacao
        # O modelo que roda na implantação, para o preço. Sem ele, fica o nome da implantação.
        self.modelo = modelo or implantacao
        self._modelo_informado = bool(modelo)
        self._modelo_conferido = False
        # O limite de saída inclui o raciocínio; por isso é maior que o do Claude.
        self._max_tokens = max_tokens
        self.prompt_sistema = montar_prompt_sistema_json(negocio)
        # "padrao" não manda o nível: vale o padrão do modelo (e o gpt-4.1 não aceita o ajuste).
        self._raciocinio = {} if raciocinio == "padrao" else {"reasoning_effort": raciocinio}

    def classificar(self, texto: str, canal: str) -> ResultadoIA:
        try:
            resposta = self._cliente.chat.completions.create(
                # No Azure, o "model" do pedido é o nome da implantação.
                model=self.implantacao,
                messages=[
                    {"role": "system", "content": self.prompt_sistema},
                    {"role": "user", "content": montar_mensagem(texto, canal)},
                ],
                response_format=FORMATO_AZURE,
                max_completion_tokens=self._max_tokens,
                **self._raciocinio,
                # Sem temperatura: os modelos de raciocínio do Azure não aceitam esse ajuste.
            )
        except ClientAuthenticationError as erro:
            # O token do Entra ID é pedido antes de a chamada sair: sem login, nada é cobrado.
            log.warning("Sem token do Entra ID para o Azure OpenAI: %s", erro)
            raise ErroClassificador("sem login no Azure (rode: az login)") from erro
        except openai.APIError as erro:
            # O texto do Azure vai só para o log (ajuda a achar o problema). No banco e na
            # resposta da API fica só o tipo e o código do erro.
            log.warning("Erro na chamada ao Azure OpenAI: %s", erro)
            if getattr(erro, "code", None) == "content_filter":
                raise ErroClassificador("o filtro de conteúdo do Azure barrou o chamado") from erro
            raise ErroClassificador(f"falha na API do Azure ({_detalhe_do_erro(erro)})") from erro

        # A partir daqui a chamada já foi cobrada: os tokens vão junto até no erro.
        uso = ler_uso_azure(getattr(resposta, "usage", None))
        modelo = getattr(resposta, "model", None) or self.modelo
        self._conferir_modelo(modelo)
        escolhas = getattr(resposta, "choices", None) or []
        escolha = escolhas[0] if escolhas else None
        motivo = getattr(escolha, "finish_reason", None)
        mensagem = getattr(escolha, "message", None)
        if motivo == "length":
            raise ErroClassificador("resposta da IA cortada no limite de tokens", uso, modelo)
        if motivo == "content_filter":
            raise ErroClassificador("o filtro de conteúdo do Azure barrou a resposta", uso, modelo)
        # O texto da recusa não vai para o log: ele pode repetir trechos do chamado.
        if getattr(mensagem, "refusal", None):
            raise ErroClassificador("a IA recusou classificar o chamado", uso, modelo)
        if motivo != "stop":
            raise ErroClassificador(
                f"a IA parou sem responder (motivo: {motivo or 'nenhum'})", uso, modelo
            )
        try:
            dados = json.loads(getattr(mensagem, "content", None) or "")
        except json.JSONDecodeError as erro:
            raise ErroClassificador("a IA não devolveu um JSON válido", uso, modelo) from erro
        try:
            triagem = Triagem.model_validate(dados)
        except ValidationError as erro:
            raise ErroClassificador("a IA devolveu campos fora do formato", uso, modelo) from erro

        return ResultadoIA(triagem=triagem, uso=uso, modelo=modelo)

    def _conferir_modelo(self, modelo_da_resposta: str) -> None:
        """O preço sai de MODELO_AZURE. Se a implantação roda outro modelo, avisa uma vez.

        O Azure devolve o modelo com a versão (gpt-5-mini-2025-08-07 para gpt-5-mini).
        """
        if self._modelo_conferido or not self._modelo_informado:
            return
        self._modelo_conferido = True
        if modelo_da_resposta != self.modelo and not modelo_da_resposta.startswith(
            self.modelo + "-"
        ):
            log.warning(
                "A implantação %s respondeu com o modelo %s, mas MODELO_AZURE diz %s: "
                "o custo sai com o preço do modelo errado.",
                self.implantacao,
                modelo_da_resposta,
                self.modelo,
            )


def endereco_v1(endereco: str) -> str:
    """O endereço do recurso, com ou sem /openai/v1 no fim, vira o endpoint v1."""
    base = endereco.strip().rstrip("/").removesuffix("/openai/v1").rstrip("/")
    return f"{base}/openai/v1/"


def criar_classificador_azure(
    config: Configuracao, negocio: str = NEGOCIO_PADRAO
) -> ClassificadorAzure | None:
    """Monta o Azure OpenAI. Sem endereço ou sem implantação, devolve None."""
    endereco = config.azure_openai_endpoint.strip()
    implantacao = config.azure_openai_deployment.strip()
    if not endereco or not implantacao:
        return None
    # Nenhuma chave: no lugar dela vai uma função que pede ao Entra ID um token novo quando
    # o anterior vence. O DefaultAzureCredential acha o login do az login no computador.
    token = get_bearer_token_provider(DefaultAzureCredential(), ESCOPO_ENTRA_ID)
    cliente = openai.OpenAI(
        base_url=endereco_v1(endereco),
        api_key=token,
        timeout=config.timeout_llm_s,
        # Até 3 tentativas: a primeira e mais duas, só em erro passageiro (como 429 e 5xx).
        max_retries=2,
    )
    return ClassificadorAzure(
        cliente,
        implantacao=implantacao,
        modelo=config.modelo_azure.strip(),
        raciocinio=config.raciocinio_azure,
        negocio=negocio,
    )
