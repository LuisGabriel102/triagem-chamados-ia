from datetime import date

import pytest

from app.classificador import Uso
from app.config import Configuracao
from app.precos import PRECOS_AZURE, Precos, preco_azure, preco_gemini, precos_do_provedor
from app.servico import calcular_custo, criar_servico
from tests.falsos import ClienteAzureFalso, ClienteGeminiFalso


def test_claude_usa_o_preco_da_configuracao():
    config = Configuracao(_env_file=None, preco_entrada_usd_mtok=0.2, preco_saida_usd_mtok=1.0)
    assert precos_do_provedor(config) == Precos(
        entrada=0.2, saida=1.0, cache_leitura=0.10, cache_escrita=1.25
    )


def test_flash_lite_tem_preco_fixo():
    assert preco_gemini("gemini-3.5-flash-lite") == Precos(
        entrada=0.30, saida=2.50, cache_leitura=0.10, cache_escrita=0.0
    )


@pytest.mark.parametrize(
    ("dia", "entrada", "saida"),
    [
        (date(2026, 11, 11), 0.75, 3.75),
        (date(2026, 12, 31), 0.75, 3.75),
        (date(2027, 1, 1), 1.50, 7.50),
    ],
)
def test_flash_38_tem_preco_de_lancamento_ate_o_fim_de_2026(dia, entrada, saida):
    precos = preco_gemini("gemini-3.8-flash", hoje=dia)
    assert (precos.entrada, precos.saida) == (entrada, saida)


def test_fora_do_endpoint_global_custa_10_por_cento_a_mais():
    precos = preco_gemini("gemini-3.5-flash-lite", "us-central1")
    assert precos.entrada == pytest.approx(0.33)
    assert precos.saida == pytest.approx(2.75)


def test_modelo_sem_preco_fica_marcado():
    assert preco_gemini("gemini-9-ultra").conhecido is False


def test_custo_do_gemini_le_o_cache_a_10_por_cento_e_nao_cobra_gravacao():
    uso = Uso(tokens_entrada=200, tokens_saida=370, tokens_cache_leitura=1300)
    p = preco_gemini("gemini-3.5-flash-lite")
    esperado = (200 * 0.30 + 1300 * 0.30 * 0.10 + 370 * 2.50) / 1_000_000
    custo = calcular_custo(uso, p.entrada, p.saida, p.cache_leitura, p.cache_escrita)
    assert custo == pytest.approx(esperado)


def test_criar_servico_usa_o_gemini_e_o_preco_dele(monkeypatch):
    monkeypatch.setattr("app.classificador_gemini.genai.Client", lambda **_: ClienteGeminiFalso())
    servico = criar_servico(
        Configuracao(_env_file=None, provedor_ia="gemini", google_cloud_project="p")
    )
    assert servico.ia_configurada
    assert servico.modelo == "gemini-3.5-flash-lite"
    resultado = servico.triar("Fui cobrado duas vezes pelo pedido 458812.")
    assert resultado.custo_usd == pytest.approx((1500 * 0.30 + 370 * 2.50) / 1_000_000)


def test_azure_luna_cobra_a_gravacao_no_cache():
    assert preco_azure("gpt-6-luna") == Precos(
        entrada=0.10, saida=0.50, cache_leitura=0.10, cache_escrita=1.25
    )


def test_azure_antes_do_56_grava_no_cache_pelo_preco_de_entrada():
    assert preco_azure("gpt-5-mini") == Precos(
        entrada=0.25, saida=2.00, cache_leitura=0.10, cache_escrita=1.0
    )
    # No gpt-4.1, ler do cache custa 25% da entrada.
    assert preco_azure("gpt-4.1-mini").cache_leitura == 0.25


@pytest.mark.parametrize("tipo", ["data_zone", "regional"])
def test_azure_fora_da_global_custa_10_por_cento_a_mais(tipo):
    precos = preco_azure("gpt-5.4-nano", tipo)
    assert precos.entrada == pytest.approx(0.22)
    assert precos.saida == pytest.approx(1.375)
    # As frações do cache não mudam.
    assert (precos.cache_leitura, precos.cache_escrita) == (0.10, 1.0)


@pytest.mark.parametrize("modelo", ["", "gpt-9-sol", "triagem-luna"])
def test_azure_modelo_sem_preco_fica_marcado(modelo):
    assert preco_azure(modelo).conhecido is False


def test_tabela_do_azure_tem_precos_validos():
    for modelo, (entrada, saida, leitura, escrita) in PRECOS_AZURE.items():
        assert 0 < entrada < saida, modelo
        assert 0 < leitura < 1, modelo
        assert escrita in (1.0, 1.25), modelo


def test_custo_do_azure_soma_leitura_e_gravacao_do_cache():
    uso = Uso(
        tokens_entrada=92, tokens_saida=300, tokens_cache_escrita=600, tokens_cache_leitura=1408
    )
    p = preco_azure("gpt-6-luna")
    esperado = (92 * 0.10 + 600 * 0.10 * 1.25 + 1408 * 0.10 * 0.10 + 300 * 0.50) / 1_000_000
    custo = calcular_custo(uso, p.entrada, p.saida, p.cache_leitura, p.cache_escrita)
    assert custo == pytest.approx(esperado)


def test_criar_servico_usa_o_azure_e_o_preco_dele(monkeypatch):
    monkeypatch.setattr("app.classificador_azure.DefaultAzureCredential", lambda: object())
    monkeypatch.setattr(
        "app.classificador_azure.get_bearer_token_provider", lambda *_: lambda: "token-falso"
    )
    monkeypatch.setattr("app.classificador_azure.openai.OpenAI", lambda **_: ClienteAzureFalso())
    config = Configuracao(
        _env_file=None,
        provedor_ia="azure",
        azure_openai_endpoint="https://recurso-teste.openai.azure.com",
        azure_openai_deployment="triagem",
        modelo_azure="gpt-6-luna",
        tipo_implantacao_azure="data_zone",
    )
    assert precos_do_provedor(config).entrada == pytest.approx(0.11)
    servico = criar_servico(config)
    assert servico.ia_configurada
    assert servico.modelo == "gpt-6-luna"
    resultado = servico.triar("Fui cobrado duas vezes pelo pedido 458812.")
    assert resultado.custo_usd == pytest.approx((1500 * 0.11 + 370 * 0.55) / 1_000_000)


def test_azure_sem_modelo_avisa_que_o_custo_sai_zero(monkeypatch, caplog):
    monkeypatch.setattr("app.classificador_azure.DefaultAzureCredential", lambda: object())
    monkeypatch.setattr(
        "app.classificador_azure.get_bearer_token_provider", lambda *_: lambda: "token-falso"
    )
    monkeypatch.setattr("app.classificador_azure.openai.OpenAI", lambda **_: ClienteAzureFalso())
    config = Configuracao(
        _env_file=None,
        provedor_ia="azure",
        azure_openai_endpoint="https://recurso-teste.openai.azure.com",
        azure_openai_deployment="triagem",
    )
    servico = criar_servico(config)
    assert "custo vai sair zero" in caplog.text
    assert servico.modelo == "triagem"
    assert servico.triar("Quero cancelar a assinatura.").custo_usd == 0.0
