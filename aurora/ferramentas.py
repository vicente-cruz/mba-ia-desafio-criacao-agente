"""Tools dos especialistas. As regras de negócio vivem aqui, não nos prompts.

Nenhuma tool recebe o apartamento como parâmetro: ele sempre vem da sessão
(`_apartamento`). Assim o modelo não tem como escolher outro apartamento.
"""

import re
from datetime import date

from google.adk.tools.tool_context import ToolContext

from aurora import banco, regulamento

_FORMATO_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _apartamento(tool_context: ToolContext) -> str:
    """Apartamento autenticado: o `user_id` da sessão ADK, fixado pelo servidor
    em `POST /sessoes` e imutável durante toda a sessão."""
    return tool_context.user_id


def _erro(mensagem: str) -> dict:
    return {"status": "erro", "mensagem": mensagem}


def _validar_data(data: str) -> dict | None:
    if _FORMATO_DATA.match(data or ""):
        try:
            date.fromisoformat(data)
            return None
        except ValueError:
            pass
    return _erro("Data inválida. Use o formato AAAA-MM-DD.")


def _validar_area_data(area: str, data: str) -> dict | None:
    if area not in banco.AREAS:
        return _erro(f"Área desconhecida. Use um destes ids: {', '.join(banco.AREAS)}.")
    return _validar_data(data)


def _pedir_confirmacao(tool_context: ToolContext, dica: str, payload: dict | None = None) -> dict:
    """Garantia 1: registra o pedido de confirmação no ADK e NÃO executa nada.

    A ação só roda quando a rota de confirmações devolve a resposta e o ADK
    reexecuta esta mesma chamada com `tool_context.tool_confirmation`
    preenchido. `skip_summarization` encerra a rodada aqui (como faz o
    `FunctionTool` do ADK), sem o modelo falar enquanto a ação está pendente.
    """
    tool_context.request_confirmation(hint=dica, payload=payload)
    tool_context.actions.skip_summarization = True
    return {
        "status": "aguardando_confirmacao",
        "mensagem": "Aguardando a aprovação do morador pelo sistema de confirmações."
        " Nada foi gravado.",
    }


_INDISPONIVEL = {
    "status": "indisponivel",
    "mensagem": "A área já está reservada nesta data. Nenhuma reserva foi feita.",
}


# --------------------------------------------------------------------------- #
# Reservas                                                                    #
# --------------------------------------------------------------------------- #


def listar_areas() -> dict:
    """Lista as áreas comuns reservaveis com id, nome e taxa em reais.

    Taxa 0 significa área sem cobrança.
    """
    return {"areas": list(banco.AREAS.values())}


def verificar_disponibilidade(area: str, data: str) -> dict:
    """Informa se uma área comum está livre em uma data.

    Args:
        area: id da área (salao-de-festas, churrasqueira ou quadra).
        data: data no formato AAAA-MM-DD.
    """
    if erro := _validar_area_data(area, data):
        return erro
    return {"area": area, "data": data, "disponivel": banco.data_livre(area, data)}


def listar_minhas_reservas(tool_context: ToolContext) -> dict:
    """Lista as reservas ativas do apartamento do morador desta sessão."""
    apartamento = _apartamento(tool_context)
    return {"apartamento": apartamento, "reservas": banco.reservas_ativas(apartamento)}


def reservar_area(area: str, data: str, tool_context: ToolContext) -> dict:
    """Reserva uma área comum para o apartamento do morador desta sessão.

    Se a área tem taxa, a reserva só é gravada depois que o morador aprovar a
    cobrança pelo sistema de confirmações do aplicativo.

    Args:
        area: id da área (salao-de-festas, churrasqueira ou quadra).
        data: data no formato AAAA-MM-DD.
    """
    if erro := _validar_area_data(area, data):
        return erro
    if not banco.data_livre(area, data):
        return _INDISPONIVEL

    # Garantia 1: a taxa vem dos dados oficiais, não do modelo.
    taxa = banco.AREAS[area]["taxa"]
    if taxa > 0:
        confirmacao = tool_context.tool_confirmation
        if confirmacao is None:
            return _pedir_confirmacao(
                tool_context,
                f"A reserva de {banco.AREAS[area]['nome']} em {data} gera"
                f" cobrança de R$ {taxa:.2f}. Aprove ou recuse a confirmação pendente.",
                payload={"taxa": taxa},
            )
        if not confirmacao.confirmed:
            return {
                "status": "nao_realizada",
                "mensagem": "O morador recusou a cobrança. Nenhuma reserva foi feita.",
            }

    codigo = banco.criar_reserva(_apartamento(tool_context), area, data)
    if codigo is None:
        return _INDISPONIVEL
    return {
        "status": "reservada",
        "mensagem": "Reserva concluída e gravada."
        + (" A cobrança já foi aprovada pelo morador." if taxa > 0 else ""),
        "codigo": codigo,
        "area": area,
        "data": data,
        "taxa": taxa,
    }


def cancelar_reserva(area: str, data: str, tool_context: ToolContext) -> dict:
    """Cancela uma reserva ativa do apartamento do morador desta sessão.

    Args:
        area: id da área (salao-de-festas, churrasqueira ou quadra).
        data: data da reserva no formato AAAA-MM-DD.
    """
    if erro := _validar_area_data(area, data):
        return erro
    codigo = banco.cancelar_reserva(_apartamento(tool_context), area, data)
    if codigo is None:
        return {
            "status": "nao_encontrada",
            "mensagem": "O apartamento desta sessão não tem reserva ativa nessa área e data.",
        }
    return {"status": "cancelada", "codigo": codigo, "area": area, "data": data}


# --------------------------------------------------------------------------- #
# Visitantes                                                                  #
# --------------------------------------------------------------------------- #


def listar_visitantes(tool_context: ToolContext) -> dict:
    """Lista os visitantes autorizados do apartamento do morador desta sessão."""
    apartamento = _apartamento(tool_context)
    return {"apartamento": apartamento, "visitantes": banco.visitantes(apartamento)}


def autorizar_visitante(nome: str, data: str, tool_context: ToolContext) -> dict:
    """Autoriza a entrada de um visitante no prédio em uma data.

    A autorização só é gravada depois que o morador aprovar pelo sistema de
    confirmações do aplicativo. Mensagens no chat não valem como aprovação.

    Args:
        nome: nome completo do visitante.
        data: data da visita no formato AAAA-MM-DD.
    """
    nome = (nome or "").strip()
    if not nome:
        return _erro("Informe o nome do visitante.")
    if erro := _validar_data(data):
        return erro

    # Garantia 1: liberar acesso SEMPRE exige confirmação pelo sistema.
    confirmacao = tool_context.tool_confirmation
    if confirmacao is None:
        return _pedir_confirmacao(
            tool_context,
            f"A entrada de {nome} em {data} será liberada. Aprove ou recuse a"
            " confirmação pendente.",
        )
    if not confirmacao.confirmed:
        return {
            "status": "nao_realizada",
            "mensagem": "O morador recusou. Nenhuma autorização foi gravada.",
        }

    banco.autorizar_visitante(_apartamento(tool_context), nome, data)
    return {
        "status": "autorizado",
        "mensagem": "Autorização gravada. Não há mais nada pendente para ela.",
        "nome": nome,
        "data": data,
    }


# --------------------------------------------------------------------------- #
# Regulamento                                                                 #
# --------------------------------------------------------------------------- #


def consultar_regulamento(capitulo: str) -> dict:
    """Retorna o texto de UM capítulo do regulamento interno.

    Args:
        capitulo: número romano do capítulo, conforme o índice (ex.: "IV").
    """
    encontrado = regulamento.capitulo(capitulo)
    if encontrado is None:
        return _erro("Capítulo inexistente. Use um número romano do índice.")
    assunto, texto = encontrado
    return {"capitulo": regulamento.normalizar(capitulo), "assunto": assunto, "texto": texto}
