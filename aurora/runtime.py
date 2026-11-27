"""Runtime do ADK: App, Runner, sessões persistidas e confirmações pendentes."""

from google.adk import Runner
from google.adk.apps import App
from google.adk.events import Event
from google.adk.flows.llm_flows.functions import REQUEST_CONFIRMATION_FUNCTION_CALL_NAME
from google.adk.sessions import Session
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types

from aurora.agentes import assistente
from aurora.config import APP_NAME, BANCO_SESSOES, RUNTIME

RUNTIME.mkdir(exist_ok=True)

# Garantia 3: sessões e eventos reais do ADK gravados em SQLite.
session_service = SqliteSessionService(str(BANCO_SESSOES))
runner = Runner(app=App(name=APP_NAME, root_agent=assistente), session_service=session_service)


def _pedidos_pendentes(sessao: Session) -> dict[str, dict]:
    """Pedidos `adk_request_confirmation` da sessão que ainda não têm resposta.

    O pedido é um evento gravado pelo próprio ADK quando a tool chama
    `request_confirmation`; ele guarda a chamada original (nome e argumentos)
    que será reexecutada na aprovação.
    """
    pedidos: dict[str, dict] = {}
    respondidos: set[str] = set()
    for evento in sessao.events:
        if evento.author != "user":
            for chamada in evento.get_function_calls():
                if chamada.name == REQUEST_CONFIRMATION_FUNCTION_CALL_NAME and chamada.id:
                    pedidos[chamada.id] = chamada.args or {}
        else:
            for resposta in evento.get_function_responses():
                if resposta.name == REQUEST_CONFIRMATION_FUNCTION_CALL_NAME and resposta.id:
                    respondidos.add(resposta.id)

    return {id_: args for id_, args in pedidos.items() if id_ not in respondidos}


def confirmacoes_pendentes(sessao: Session) -> list[dict]:
    """Contrato da API. `detalhes` traz os argumentos da chamada original, ou
    seja, exatamente o que será executado se a confirmação for aprovada."""
    pendentes = []
    for id_, args in _pedidos_pendentes(sessao).items():
        original = args.get("originalFunctionCall", {})
        payload = (args.get("toolConfirmation") or {}).get("payload") or {}
        pendentes.append(
            {
                "id": id_,
                "acao": original.get("name", ""),
                "detalhes": {**(original.get("args") or {}), **payload},
            }
        )
    return pendentes


def dicas_pendentes(sessao: Session) -> str:
    """Texto gerado pelas tools ao pedir confirmação (`hint`)."""
    return "\n".join(
        (args.get("toolConfirmation") or {}).get("hint", "")
        for args in _pedidos_pendentes(sessao).values()
    ).strip()


def _texto(evento: Event) -> str:
    if evento.author == "user" or evento.partial or not evento.content:
        return ""
    return "".join(p.text for p in evento.content.parts or [] if p.text and not p.thought)


async def executar(sessao: Session, conteudo: types.Content) -> str:
    """Roda (ou retoma) a conversa e devolve o texto produzido pelos agentes."""
    textos = []
    async for evento in runner.run_async(
        user_id=sessao.user_id, session_id=sessao.id, new_message=conteudo
    ):
        if texto := _texto(evento).strip():
            textos.append(texto)
    return "\n\n".join(textos)


def mensagem_texto(texto: str) -> types.Content:
    return types.Content(role="user", parts=[types.Part.from_text(text=texto)])


def resposta_confirmacao(id_: str, confirmado: bool) -> types.Content:
    """FunctionResponse para o pedido de confirmação: é assim que o ADK retoma
    a tool que pediu confirmação, com os argumentos gravados no pedido."""
    return types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    id=id_,
                    name=REQUEST_CONFIRMATION_FUNCTION_CALL_NAME,
                    response={"confirmed": confirmado},
                )
            )
        ],
    )
