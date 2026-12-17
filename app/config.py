"""Configuração lida das variáveis de ambiente ou do arquivo .env."""

from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# O que precisa estar no .env para a IA de cada provedor ligar.
CREDENCIAL_DO_PROVEDOR = {
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GOOGLE_CLOUD_PROJECT",
    "azure": "AZURE_OPENAI_ENDPOINT e AZURE_OPENAI_DEPLOYMENT",
}


class Configuracao(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Qual IA classifica: o Claude, da Anthropic (padrão), o Gemini, do Google, no Vertex AI, ou
    # o Azure OpenAI, implantado no Microsoft Foundry.
    provedor_ia: Literal["anthropic", "gemini", "azure"] = "anthropic"

    # Claude. Sem a chave, o serviço funciona só com o plano B por regras.
    anthropic_api_key: SecretStr | None = None
    modelo_llm: str = "claude-haiku-5-5"
    # Preço do Claude em dólar por milhão de tokens. Confira na página de preços da Anthropic.
    preco_entrada_usd_mtok: float = Field(default=0.10, ge=0)
    preco_saida_usd_mtok: float = Field(default=0.50, ge=0)

    # Gemini no Vertex AI. Não usa chave: vale o login do Google Cloud no computador
    # (gcloud auth application-default login). O preço vem da tabela em app/precos.py.
    google_cloud_project: str = ""
    google_cloud_location: str = "global"
    modelo_gemini: str = "gemini-3.5-flash-lite"
    # Quanto o Gemini pensa antes de responder. Classificar texto curto pede pouco.
    # "padrao" deixa o modelo decidir (use se algum modelo recusar o nível).
    raciocinio_gemini: Literal["padrao", "low", "medium", "high"] = "low"

    # Azure OpenAI no Microsoft Foundry. Não usa chave: vale o login do Microsoft Entra ID no
    # computador (az login), e a conta precisa do papel "Cognitive Services OpenAI User" no
    # recurso. O endereço é o do recurso (https://SEU-RECURSO.openai.azure.com); a implantação é
    # o nome que o modelo ganhou no Foundry.
    azure_openai_endpoint: str = ""
    azure_openai_deployment: str = ""
    # O modelo que roda na implantação (o nome dela pode ser qualquer um). Serve para achar o
    # preço na tabela de app/precos.py. Vazio, o custo sai zero.
    modelo_azure: str = ""
    # Global é o mais barato; Data Zone e Regional custam 10% a mais.
    tipo_implantacao_azure: Literal["global", "data_zone", "regional"] = "global"
    # Quanto o modelo pensa antes de responder. Classificar texto curto pede pouco.
    # "padrao" não manda o nível: use nos modelos sem raciocínio, como o gpt-4.1-mini.
    raciocinio_azure: Literal["padrao", "none", "minimal", "low", "medium", "high"] = "low"

    # Busca na base de conhecimento do atendimento (docs/ATENDIMENTO.md).
    # Embeddings do Gemini pela chave do Google AI Studio. Sem ela, vale o Vertex AI
    # (GOOGLE_CLOUD_PROJECT). Sem nenhum dos dois, a busca roda só por palavras.
    gemini_api_key: SecretStr | None = None
    modelo_embedding: str = "gemini-embedding-2"
    dimensoes_embedding: int = Field(default=768, ge=128, le=3072)
    # Abaixo do limiar, a busca devolve "nada encontrado" e o agente chama uma pessoa.
    # Os limiares não são segredo: ficam em base/limiares.json, versionado, gravado pela
    # calibração (python -m avaliacao.avaliar_busca --calibrar). Estas duas variáveis só
    # servem para sobrescrever o arquivo; vazias, vale o arquivo.
    limiar_bm25: float | None = Field(default=None, ge=0)
    limiar_similaridade: float | None = Field(default=None, ge=-1, le=1)

    # Agente do atendimento (etapa 2): responde com o Claude Haiku 5.5 pela ANTHROPIC_API_KEY.
    modelo_agente: str = "claude-haiku-5-5"
    # Preço do modelo do agente, em dólar por milhão de tokens (Haiku 5.5, prompt de até 100 mil
    # tokens). Confira na página de preços da Anthropic.
    preco_agente_entrada_usd_mtok: float = Field(default=0.10, ge=0)
    preco_agente_saida_usd_mtok: float = Field(default=0.50, ge=0)
    # Preço dos embeddings do Gemini (gemini-embedding-2, plano pago, conferido em 13/11/2026 em
    # aistudio.google.com/docs/pricing). No plano gratuito, sai de graça.
    preco_embedding_usd_mtok: float = Field(default=0.20, ge=0)
    # Que busca o agente usa. Escolhida pela regra escrita antes da etapa 3 (fica a de mais
    # "respondidas e certas" nas 60 perguntas novas; no empate, a híbrida): deu sentido 39/44
    # contra híbrida 37/44 (avaliacao/resultados/busca_agente.md). Se o Google cair, a busca
    # segue por palavras.
    modo_busca_agente: Literal["sentido", "hibrida", "palavras"] = "sentido"
    # Como a resposta é conferida antes de sair sem uma pessoa. "frases": um modelo julga cada
    # frase (app/conferencia.py), a que foi medida nas provas. "citacoes": o modelo reescreve
    # citando as fontes e o código tira o que não tem prova (app/conferencia_citacoes.py).
    # Medida nas 60 em 16/11/2026, a citação ficou pior (E certo 17/35 contra 23/35; e errado
    # 5/60 contra 2/60) e não virou padrão.
    modo_conferencia: Literal["frases", "citacoes"] = "frases"

    database_url: str = "sqlite:///./triagem.db"
    # Chave que quem chama a API envia no cabeçalho X-API-Key. Vazia = API aberta (só local).
    chave_api_app: SecretStr | None = None
    # Abaixo deste valor de confiança, o chamado vai para revisão humana.
    limite_confianca: float = Field(default=0.75, ge=0, le=1)
    timeout_llm_s: float = Field(default=20.0, gt=0)
    # Página de demonstração aberta ao público: não grava nada e tem limite de uso.
    demo_ativa: bool = True
    demo_limite_por_hora: int = Field(default=10, ge=1)  # por pessoa (endereço IP)
    demo_limite_por_dia: int = Field(default=200, ge=1)  # somando todo mundo
    # Endereço público da página (ex.: https://triagem.up.railway.app). Serve para a
    # prévia do link no LinkedIn. Vazio = sem prévia.
    url_publica: str = ""

    @field_validator("limiar_bm25", "limiar_similaridade", mode="before")
    @classmethod
    def _vazio_e_sem_limiar(cls, valor: object) -> object:
        """LIMIAR_...= (vazio) no .env quer dizer "use o de base/limiares.json"."""
        return None if isinstance(valor, str) and not valor.strip() else valor
