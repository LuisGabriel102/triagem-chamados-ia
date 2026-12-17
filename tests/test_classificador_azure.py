import json
import time
from types import SimpleNamespace

import httpx2
import openai
import pytest
from azure.core.credentials import AccessToken
from azure.core.exceptions import ClientAuthenticationError
from azure.identity import CredentialUnavailableError

from app.classificador import (
    FERRAMENTA_TRIAGEM,
    PROMPT_SISTEMA_GEMINI,
    ErroClassificador,
    Uso,
    criar_classificador,
)
from app.classificador_azure import (
    ESCOPO_ENTRA_ID,
    FORMATO_AZURE,
    ClassificadorAzure,
    endereco_v1,
    ler_uso_azure,
)
from app.config import Configuracao
from app.esquemas import Origem, Triagem
from app.servico import ServicoTriagem
from tests.falsos import ClienteAzureFalso, entrada_valida

IMPLANTACAO = "triagem-luna"
MODELO = "gpt-6-luna"
ENDERECO = "https://recurso-teste.openai.azure.com"
PEDIDO_FALSO = httpx2.Request("POST", f"{ENDERECO}/openai/v1/chat/completions")


def classificar(cliente: ClienteAzureFalso, texto: str = "Fui cobrado duas vezes.", **ajustes):
    classificador = ClassificadorAzure(cliente, IMPLANTACAO, MODELO, **ajustes)
    return classificador.classificar(texto, "email")


def erro_http(classe: type[openai.APIStatusError], status: int, corpo: dict | None = None):
    resposta = httpx2.Response(status, request=PEDIDO_FALSO, json=corpo or {})
    return classe("mensagem do Azure", response=resposta, body=(corpo or {}).get("error"))


# --- Resposta boa e contagem de tokens ----------------------------------------------------


def test_devolve_a_triagem_e_os_tokens_gastos():
    resultado = classificar(ClienteAzureFalso())
    assert resultado.triagem.numero_pedido == "458812"
    assert resultado.triagem.categoria.value == "financeiro"
    # No Azure, o raciocínio já vem dentro dos tokens de saída.
    assert resultado.uso == Uso(tokens_entrada=1500, tokens_saida=370)
    assert resultado.modelo == "gpt-6-luna-2026-09-22"


def test_tokens_do_cache_saem_da_entrada():
    uso = SimpleNamespace(
        prompt_tokens=2100,
        completion_tokens=300,
        prompt_tokens_details=SimpleNamespace(cached_tokens=1408, cache_write_tokens=600),
    )
    assert ler_uso_azure(uso) == Uso(
        tokens_entrada=92, tokens_saida=300, tokens_cache_escrita=600, tokens_cache_leitura=1408
    )


def test_sem_contagem_de_tokens_fica_zero():
    assert ler_uso_azure(None) == Uso()
    assert ler_uso_azure(SimpleNamespace(prompt_tokens=10, prompt_tokens_details=None)) == Uso(
        tokens_entrada=10
    )


# --- O pedido: mesmo prompt, esquema estrito, sem temperatura ------------------------------


def test_pedido_vai_com_esquema_estrito_raciocinio_baixo_e_sem_temperatura():
    cliente = ClienteAzureFalso()
    classificar(cliente, "Fui cobrado duas vezes.")
    pedido = cliente.chamadas[0]
    # No Azure, o "model" é o nome da implantação.
    assert pedido["model"] == IMPLANTACAO
    sistema, usuario = pedido["messages"]
    assert sistema == {"role": "system", "content": PROMPT_SISTEMA_GEMINI}
    assert usuario["role"] == "user"
    assert "<chamado>\nFui cobrado duas vezes.\n</chamado>" in usuario["content"]
    assert pedido["response_format"] is FORMATO_AZURE
    assert pedido["response_format"]["json_schema"]["strict"] is True
    assert pedido["reasoning_effort"] == "low"
    assert pedido["max_completion_tokens"] == 4096
    for proibido in ("temperature", "top_p", "max_tokens", "tools", "tool_choice"):
        assert proibido not in pedido


def test_nivel_de_raciocinio_vem_da_configuracao():
    cliente = ClienteAzureFalso()
    classificar(cliente, raciocinio="high")
    assert cliente.chamadas[0]["reasoning_effort"] == "high"


def test_raciocinio_padrao_nao_manda_o_nivel():
    cliente = ClienteAzureFalso()
    classificar(cliente, raciocinio="padrao")
    assert "reasoning_effort" not in cliente.chamadas[0]


def test_esquema_sai_da_mesma_fonte_da_ferramenta_do_claude():
    formato = FERRAMENTA_TRIAGEM["input_schema"]
    esquema = FORMATO_AZURE["json_schema"]["schema"]
    assert FORMATO_AZURE["type"] == "json_schema"
    assert FORMATO_AZURE["json_schema"]["name"] == "registrar_triagem"
    assert esquema == formato
    # Uma cópia: mexer no esquema do Azure não mexe na ferramenta do Claude.
    assert esquema is not formato
    # Regras do modo estrito: todos os campos obrigatórios e nenhum campo extra.
    assert esquema["additionalProperties"] is False
    assert set(esquema["required"]) == set(esquema["properties"]) == set(Triagem.model_fields)
    assert next(iter(esquema["properties"])) == "justificativa"
    assert esquema["properties"]["numero_pedido"]["type"] == ["string", "null"]
    # Palavras que o modo estrito não aceita.
    texto = json.dumps(esquema)
    for proibida in ("minimum", "maximum", "minLength", "maxLength", "pattern", "format"):
        assert f'"{proibida}"' not in texto


def test_prompt_do_azure_e_o_mesmo_do_gemini():
    classificador = ClassificadorAzure(ClienteAzureFalso(), IMPLANTACAO, MODELO)
    assert classificador.prompt_sistema == PROMPT_SISTEMA_GEMINI
    assert "formato JSON pedido" in classificador.prompt_sistema
    assert "ferramenta" not in classificador.prompt_sistema


# --- Resposta fora do formato -------------------------------------------------------------


def test_resposta_cortada_e_recusada_e_guarda_os_tokens():
    with pytest.raises(ErroClassificador, match="cortada") as erro:
        classificar(ClienteAzureFalso(motivo="length", texto='{"justificativa": "Cobr'))
    assert erro.value.uso.tokens_saida == 370
    assert erro.value.modelo == "gpt-6-luna-2026-09-22"


def test_filtro_de_conteudo_na_resposta_e_recusado():
    with pytest.raises(ErroClassificador, match="filtro de conteúdo") as erro:
        classificar(ClienteAzureFalso(motivo="content_filter", texto=""))
    assert erro.value.uso.tokens_entrada == 1500


def test_recusa_do_modelo_e_recusada_sem_ir_para_o_log(caplog):
    recusa = "Não posso ajudar com o pedido 458812 do cliente."
    with pytest.raises(ErroClassificador, match="recusou") as erro:
        classificar(ClienteAzureFalso(recusa=recusa))
    assert erro.value.uso.tokens_saida == 370
    assert "458812" not in caplog.text
    assert "458812" not in str(erro.value)


@pytest.mark.parametrize("motivo", ["tool_calls", None])
def test_parada_sem_resposta_e_recusada(motivo):
    with pytest.raises(ErroClassificador, match="parou sem responder"):
        classificar(ClienteAzureFalso(motivo=motivo))


def test_resposta_sem_escolhas_e_recusada():
    with pytest.raises(ErroClassificador, match="motivo: nenhum"):
        classificar(ClienteAzureFalso(sem_escolhas=True))


@pytest.mark.parametrize("texto", ["{categoria: financeiro", ""])
def test_json_invalido_e_recusado_e_guarda_os_tokens(texto):
    with pytest.raises(ErroClassificador, match="JSON válido") as erro:
        classificar(ClienteAzureFalso(texto=texto))
    assert erro.value.uso.tokens_entrada == 1500


@pytest.mark.parametrize(
    "alteracao",
    [{"categoria": "vendas"}, {"prioridade": "altissima"}, {"sentimento": None}],
)
def test_campo_fora_do_formato_e_recusado(alteracao):
    with pytest.raises(ErroClassificador, match="fora do formato"):
        classificar(ClienteAzureFalso(entrada_valida(**alteracao)))


# --- Queda, limite de uso e falta de login ------------------------------------------------


@pytest.mark.parametrize(
    "erro",
    [
        openai.APIConnectionError(request=PEDIDO_FALSO),
        openai.APITimeoutError(request=PEDIDO_FALSO),
        erro_http(openai.RateLimitError, 429),
        erro_http(openai.InternalServerError, 503),
    ],
)
def test_falha_da_api_vira_erro_do_classificador_sem_tokens(erro):
    with pytest.raises(ErroClassificador, match="falha na API do Azure") as capturado:
        classificar(ClienteAzureFalso(erro=erro))
    assert capturado.value.uso == Uso()


def test_codigo_do_erro_aparece_na_mensagem():
    # 404: a implantação não existe com esse nome.
    with pytest.raises(ErroClassificador, match="NotFoundError 404"):
        classificar(ClienteAzureFalso(erro=erro_http(openai.NotFoundError, 404)))


@pytest.mark.parametrize(
    ("classe", "status"),
    [(openai.AuthenticationError, 401), (openai.PermissionDeniedError, 403)],
)
def test_sem_permissao_lembra_do_papel_no_recurso(classe, status):
    with pytest.raises(ErroClassificador, match="Cognitive Services OpenAI User"):
        classificar(ClienteAzureFalso(erro=erro_http(classe, status)))


def test_filtro_de_conteudo_no_pedido_tem_mensagem_propria():
    corpo = {"error": {"code": "content_filter", "message": "bloqueado pela política"}}
    with pytest.raises(ErroClassificador, match="filtro de conteúdo do Azure barrou o chamado"):
        classificar(ClienteAzureFalso(erro=erro_http(openai.BadRequestError, 400, corpo)))


@pytest.mark.parametrize(
    "erro",
    [
        CredentialUnavailableError("DefaultAzureCredential failed to retrieve a token"),
        ClientAuthenticationError("AADSTS700082: o login expirou"),
    ],
)
def test_sem_login_no_azure_diz_o_que_fazer(erro):
    with pytest.raises(ErroClassificador, match="az login") as capturado:
        classificar(ClienteAzureFalso(erro=erro))
    assert capturado.value.uso == Uso()


def test_detalhe_do_erro_vai_para_o_log_e_nao_para_a_mensagem(caplog):
    corpo = {"error": {"code": "unsupported_parameter", "message": "reasoning_effort não aceito"}}
    erro = openai.BadRequestError(
        "reasoning_effort não aceito",
        response=httpx2.Response(400, request=PEDIDO_FALSO, json=corpo),
        body=corpo["error"],
    )
    with pytest.raises(ErroClassificador, match="BadRequestError 400") as capturado:
        classificar(ClienteAzureFalso(erro=erro))
    assert "reasoning_effort não aceito" in caplog.text
    assert "reasoning_effort" not in str(capturado.value)


# --- O cliente de verdade, sem rede: login pelo Entra ID e nenhuma chave -----------------


class CredencialFalsa:
    """Imita o DefaultAzureCredential: entrega um token ou falha como sem az login."""

    def __init__(self, erro: Exception | None = None) -> None:
        self.escopos: list[tuple[str, ...]] = []
        self._erro = erro

    def get_token(self, *escopos: str, **_: object) -> AccessToken:
        self.escopos.append(escopos)
        if self._erro is not None:
            raise self._erro
        return AccessToken("token-do-entra-id", int(time.time()) + 3600)


class AzureDeMentira:
    """Faz o papel do servidor do Azure dentro do teste: guarda o pedido e responde."""

    def __init__(self, status: int = 200, corpo: dict | None = None) -> None:
        self.pedidos: list[httpx2.Request] = []
        self._status = status
        self._corpo = corpo

    def __call__(self, pedido: httpx2.Request) -> httpx2.Response:
        self.pedidos.append(pedido)
        corpo = self._corpo or {
            "id": "chatcmpl-teste",
            "object": "chat.completion",
            "created": 1_766_000_000,
            "model": "gpt-6-luna-2026-09-22",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(entrada_valida()),
                        "refusal": None,
                    },
                }
            ],
            "usage": {
                "prompt_tokens": 2100,
                "completion_tokens": 300,
                "total_tokens": 2400,
                "prompt_tokens_details": {"cached_tokens": 1408, "cache_write_tokens": 0},
                "completion_tokens_details": {"reasoning_tokens": 64},
            },
        }
        return httpx2.Response(self._status, json=corpo)


@pytest.fixture
def montar_com_sdk(monkeypatch):
    """Monta o classificador pelo caminho de produção, com o SDK da OpenAI de verdade.

    Só a credencial e a rede são de mentira: nada sai do computador e o az não é chamado.
    """
    # Chaves no ambiente não podem ser usadas: o login é só pelo Entra ID.
    monkeypatch.setenv("OPENAI_API_KEY", "chave-que-nao-pode-ir")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "chave-que-nao-pode-ir")
    cliente_real = openai.OpenAI

    def montar(credencial: CredencialFalsa, servidor: AzureDeMentira, **ajustes):
        monkeypatch.setattr("app.classificador_azure.DefaultAzureCredential", lambda: credencial)

        def cliente_sem_rede(**kwargs):
            transporte = httpx2.MockTransport(servidor)
            return cliente_real(**kwargs, http_client=httpx2.Client(transport=transporte))

        monkeypatch.setattr("app.classificador_azure.openai.OpenAI", cliente_sem_rede)
        valores = {
            "provedor_ia": "azure",
            "azure_openai_endpoint": ENDERECO,
            "azure_openai_deployment": IMPLANTACAO,
            "modelo_azure": MODELO,
            "timeout_llm_s": 5,
        }
        valores.update(ajustes)
        return criar_classificador(Configuracao(_env_file=None, **valores))

    return montar


def test_login_pelo_entra_id_sem_chave_nenhuma(montar_com_sdk):
    credencial, servidor = CredencialFalsa(), AzureDeMentira()
    classificador = montar_com_sdk(credencial, servidor)
    # Montar o classificador não pede token: o login só é usado na primeira chamada.
    assert credencial.escopos == []

    resultado = classificador.classificar("Fui cobrado duas vezes no pedido 458812.", "email")

    assert credencial.escopos == [(ESCOPO_ENTRA_ID,)]
    (pedido,) = servidor.pedidos
    assert str(pedido.url) == f"{ENDERECO}/openai/v1/chat/completions"
    assert pedido.headers["authorization"] == "Bearer token-do-entra-id"
    assert "api-key" not in pedido.headers
    assert "chave-que-nao-pode-ir" not in str(pedido.headers)
    corpo = json.loads(pedido.content)
    assert corpo["model"] == IMPLANTACAO
    assert corpo["response_format"]["json_schema"]["strict"] is True
    assert "temperature" not in corpo
    assert resultado.uso == Uso(tokens_entrada=692, tokens_saida=300, tokens_cache_leitura=1408)


def test_sem_az_login_nada_sai_do_computador(montar_com_sdk):
    credencial = CredencialFalsa(CredentialUnavailableError("Please run 'az login' to set up"))
    servidor = AzureDeMentira()
    classificador = montar_com_sdk(credencial, servidor)
    with pytest.raises(ErroClassificador, match="sem login no Azure"):
        classificador.classificar("Quero cancelar.", "chat")
    assert servidor.pedidos == []


def test_sdk_de_verdade_traz_o_codigo_do_filtro_de_conteudo(montar_com_sdk):
    corpo = {"error": {"code": "content_filter", "message": "bloqueado", "status": 400}}
    servidor = AzureDeMentira(400, corpo)
    classificador = montar_com_sdk(CredencialFalsa(), servidor)
    with pytest.raises(ErroClassificador, match="filtro de conteúdo"):
        classificador.classificar("Texto qualquer.", "chat")
    # Erro 400 não se repete: uma chamada só.
    assert len(servidor.pedidos) == 1


# --- Montagem pela configuração -----------------------------------------------------------


@pytest.mark.parametrize(
    ("endereco", "implantacao"), [("", IMPLANTACAO), (ENDERECO, "  "), ("  ", "")]
)
def test_azure_sem_endereco_ou_implantacao_fica_desligado(endereco, implantacao):
    config = Configuracao(
        _env_file=None,
        provedor_ia="azure",
        azure_openai_endpoint=endereco,
        azure_openai_deployment=implantacao,
    )
    assert criar_classificador(config) is None


def test_azure_monta_o_cliente_no_endpoint_v1_com_token(monkeypatch):
    recebido: dict = {}
    credencial = CredencialFalsa()
    monkeypatch.setattr("app.classificador_azure.DefaultAzureCredential", lambda: credencial)

    def cliente(**kwargs):
        recebido.update(kwargs)
        return ClienteAzureFalso()

    monkeypatch.setattr("app.classificador_azure.openai.OpenAI", cliente)
    config = Configuracao(
        _env_file=None,
        provedor_ia="azure",
        azure_openai_endpoint=ENDERECO + "/",
        azure_openai_deployment=f" {IMPLANTACAO} ",
        modelo_azure="gpt-5-mini",
        raciocinio_azure="medium",
        timeout_llm_s=15,
    )
    classificador = criar_classificador(config)
    assert isinstance(classificador, ClassificadorAzure)
    assert classificador.implantacao == IMPLANTACAO
    assert classificador.modelo == "gpt-5-mini"
    assert recebido["base_url"] == f"{ENDERECO}/openai/v1/"
    # No lugar da chave vai a função que pede o token ao Entra ID.
    assert callable(recebido["api_key"])
    assert recebido["timeout"] == 15
    assert recebido["max_retries"] == 2
    classificador.classificar("Quero cancelar.", "chat")
    assert classificador._cliente.chamadas[0]["reasoning_effort"] == "medium"


@pytest.mark.parametrize(
    "endereco",
    [
        ENDERECO,
        ENDERECO + "/",
        ENDERECO + "/openai/v1",
        ENDERECO + "/openai/v1/",
        f"  {ENDERECO}/  ",
    ],
)
def test_endereco_vira_o_endpoint_v1(endereco):
    assert endereco_v1(endereco) == f"{ENDERECO}/openai/v1/"


def test_sem_modelo_informado_o_nome_e_o_da_implantacao():
    classificador = ClassificadorAzure(ClienteAzureFalso(), IMPLANTACAO)
    assert classificador.modelo == IMPLANTACAO


# --- O modelo da implantação e o preço ----------------------------------------------------


def test_avisa_uma_vez_quando_a_implantacao_roda_outro_modelo(caplog):
    cliente = ClienteAzureFalso(modelo="gpt-5-mini-2025-08-07")
    classificador = ClassificadorAzure(cliente, IMPLANTACAO, MODELO)
    classificador.classificar("Quero cancelar.", "chat")
    classificador.classificar("Quero cancelar.", "chat")
    avisos = [r for r in caplog.records if "MODELO_AZURE" in r.getMessage()]
    assert len(avisos) == 1
    assert "gpt-5-mini-2025-08-07" in avisos[0].getMessage()


@pytest.mark.parametrize("modelo_da_resposta", ["gpt-6-luna", "gpt-6-luna-2026-09-22"])
def test_nao_avisa_quando_o_modelo_bate(caplog, modelo_da_resposta):
    classificar(ClienteAzureFalso(modelo=modelo_da_resposta))
    assert "MODELO_AZURE" not in caplog.text


# --- Dentro do serviço: as mesmas conferências e o mesmo plano B --------------------------


def test_servico_confere_a_resposta_do_azure_como_a_do_claude():
    # O modelo "inventa" um número de pedido que não está no texto: o serviço descarta.
    cliente = ClienteAzureFalso(entrada_valida(numero_pedido="999999"))
    servico = ServicoTriagem(
        ClassificadorAzure(cliente, IMPLANTACAO, MODELO),
        preco_entrada=0.10,
        preco_saida=0.50,
        cache_leitura=0.10,
        cache_escrita=1.25,
    )
    resultado = servico.triar("Fui cobrado duas vezes no cartão.")
    assert resultado.origem is Origem.IA
    assert resultado.modelo == "gpt-6-luna-2026-09-22"
    assert resultado.triagem.numero_pedido is None
    assert any("número de pedido descartado" in m for m in resultado.motivos_revisao)
    # 1500 tokens de entrada a US$ 0,10 e 370 de saída a US$ 0,50, por milhão.
    assert resultado.custo_usd == pytest.approx((1500 * 0.10 + 370 * 0.50) / 1_000_000)


def test_azure_fora_do_ar_cai_no_plano_b():
    cliente = ClienteAzureFalso(erro=openai.APIConnectionError(request=PEDIDO_FALSO))
    servico = ServicoTriagem(ClassificadorAzure(cliente, IMPLANTACAO, MODELO))
    resultado = servico.triar("O sistema caiu e não consigo vender nada!")
    assert resultado.origem is Origem.REGRAS
    assert resultado.revisao_humana
    assert resultado.custo_usd == 0.0
    assert any("falha na API do Azure" in m for m in resultado.motivos_revisao)


def test_sem_login_cai_no_plano_b_e_diz_o_que_fazer():
    cliente = ClienteAzureFalso(erro=CredentialUnavailableError("sem login"))
    servico = ServicoTriagem(ClassificadorAzure(cliente, IMPLANTACAO, MODELO))
    resultado = servico.triar("Quero cancelar a assinatura.")
    assert resultado.origem is Origem.REGRAS
    assert any("az login" in m for m in resultado.motivos_revisao)
