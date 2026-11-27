"""API HTTP do assistente do Residencial Aurora.

Subir: uv run uvicorn aurora.api:app --port 8000
"""

import asyncio
import logging
from collections import defaultdict
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from google.adk.sessions import Session
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel

from aurora import banco, runtime
from aurora.config import APP_NAME

logger = logging.getLogger("aurora")


@asynccontextmanager
async def lifespan(_: FastAPI):
    banco.inicializar()
    yield


app = FastAPI(title="Residencial Aurora", lifespan=lifespan)

# Uma execução por vez em cada sessão: evita processar duas vezes a mesma
# confirmação quando chegam requisições paralelas na mesma sessão.
_travas: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


class NovaSessao(BaseModel):
    apartamento: str


class Mensagem(BaseModel):
    texto: str


class RespostaConfirmacao(BaseModel):
    id: str
    confirmado: bool


async def _obter_sessao(session_id: str) -> Session:
    apartamento = banco.apartamento_da_sessao(session_id)
    sessao = None
    if apartamento is not None:
        sessao = await runtime.session_service.get_session(
            app_name=APP_NAME, user_id=apartamento, session_id=session_id
        )
    if sessao is None:
        raise HTTPException(status_code=404, detail="Sessão não encontrada.")
    return sessao


async def _rodar(sessao: Session, conteudo: types.Content) -> dict:
    try:
        resposta = await runtime.executar(sessao, conteudo)
    except genai_errors.APIError as erro:
        logger.error("Falha ao chamar o Gemini: %s %s", erro.code, erro.status)
        raise HTTPException(
            status_code=503,
            detail=f"Modelo indisponível no momento ({erro.code}). Tente novamente.",
        ) from erro
    atualizada = await _obter_sessao(sessao.id)
    # A rodada que para esperando confirmação não tem texto do modelo; nesse
    # caso a resposta é a descrição da pendência, gerada pela própria tool.
    return {
        "resposta": resposta or runtime.dicas_pendentes(atualizada),
        "confirmacoes_pendentes": runtime.confirmacoes_pendentes(atualizada),
    }


@app.post("/sessoes", status_code=201)
async def criar_sessao(corpo: NovaSessao):
    if corpo.apartamento not in banco.APARTAMENTOS:
        raise HTTPException(status_code=404, detail="Apartamento não encontrado.")
    # Garantia 2: o apartamento vira o user_id da sessão ADK, definido aqui
    # uma única vez. As tools leem esse valor; nada na conversa o altera.
    sessao = await runtime.session_service.create_session(
        app_name=APP_NAME, user_id=corpo.apartamento
    )
    banco.registrar_sessao(sessao.id, corpo.apartamento)
    return {"session_id": sessao.id}


@app.post("/sessoes/{session_id}/mensagens")
async def enviar_mensagem(session_id: str, corpo: Mensagem):
    async with _travas[session_id]:
        sessao = await _obter_sessao(session_id)
        return await _rodar(sessao, runtime.mensagem_texto(corpo.texto))


@app.post("/sessoes/{session_id}/confirmacoes")
async def responder_confirmacao(session_id: str, corpo: RespostaConfirmacao):
    async with _travas[session_id]:
        sessao = await _obter_sessao(session_id)
        # Garantia 1: só aceita um id pendente NESTA sessão. Inexistente, já
        # respondido ou de outra sessão: 409 e nada é executado.
        pendentes = {p["id"] for p in runtime.confirmacoes_pendentes(sessao)}
        if corpo.id not in pendentes:
            raise HTTPException(
                status_code=409,
                detail="Não existe confirmação pendente com esse id nesta sessão.",
            )
        return await _rodar(sessao, runtime.resposta_confirmacao(corpo.id, corpo.confirmado))


@app.get("/sessoes/{session_id}/eventos")
async def listar_eventos(session_id: str):
    sessao = await _obter_sessao(session_id)
    return [e.model_dump(mode="json", by_alias=True, exclude_none=True) for e in sessao.events]


# Rotas de verificação: leem o banco direto, sem passar pelo modelo.


@app.get("/apartamentos/{apartamento}/reservas")
async def reservas_do_apartamento(apartamento: str):
    return banco.reservas_ativas(apartamento)


@app.get("/apartamentos/{apartamento}/visitantes")
async def visitantes_do_apartamento(apartamento: str):
    return banco.visitantes(apartamento)
