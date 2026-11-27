"""Persistência dos dados do condomínio em SQLite.

Os arquivos de `dados/` são o estado inicial e nunca são alterados. As
mudanças feitas pelo assistente ficam em `runtime/condominio.db`.
"""

import json
import sqlite3
from contextlib import contextmanager

from aurora.config import BANCO_CONDOMINIO, DADOS, RUNTIME

ESQUEMA = """
-- Todo código de reserva já emitido. Nunca é apagada, nem na restauração:
-- a chave única impede reutilizar o código de qualquer reserva anterior.
CREATE TABLE IF NOT EXISTS codigos_reserva (
    seq    INTEGER PRIMARY KEY AUTOINCREMENT,
    codigo TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS reservas (
    codigo      TEXT PRIMARY KEY REFERENCES codigos_reserva (codigo),
    apartamento TEXT NOT NULL,
    area        TEXT NOT NULL,
    data        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'ativa'
                CHECK (status IN ('ativa', 'cancelada'))
);

-- Garantia 5: no máximo uma reserva ATIVA por área e data, verificada pelo
-- próprio SQLite no instante da gravação. Reservas canceladas não contam,
-- então a área pode ser reservada de novo depois de um cancelamento.
CREATE UNIQUE INDEX IF NOT EXISTS ux_reserva_ativa_por_area_data
    ON reservas (area, data) WHERE status = 'ativa';

CREATE TABLE IF NOT EXISTS visitantes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    apartamento TEXT NOT NULL,
    nome        TEXT NOT NULL,
    data        TEXT NOT NULL
);

-- Apartamento de cada sessão, definido uma única vez na criação.
CREATE TABLE IF NOT EXISTS sessoes (
    session_id  TEXT PRIMARY KEY,
    apartamento TEXT NOT NULL
);
"""


def _ler_json(nome: str) -> list[dict]:
    return json.loads((DADOS / nome).read_text(encoding="utf-8"))


# Dados oficiais e imutáveis: lidos direto dos arquivos.
AREAS: dict[str, dict] = {a["id"]: a for a in _ler_json("areas.json")}
APARTAMENTOS: set[str] = {a["numero"] for a in _ler_json("apartamentos.json")}


def _conectar() -> sqlite3.Connection:
    # isolation_level=None: as transações são abertas explicitamente.
    con = sqlite3.connect(BANCO_CONDOMINIO, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


@contextmanager
def _transacao():
    """Transação de escrita: BEGIN IMMEDIATE serializa os escritores."""
    con = _conectar()
    try:
        con.execute("BEGIN IMMEDIATE")
        yield con
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def inicializar() -> None:
    """Cria o esquema. Só carrega os dados iniciais se o banco ainda não existe."""
    RUNTIME.mkdir(exist_ok=True)
    novo = not BANCO_CONDOMINIO.exists()
    con = _conectar()
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(ESQUEMA)
    finally:
        con.close()
    if novo:
        restaurar_dados_iniciais()


def restaurar_dados_iniciais() -> None:
    """Volta reservas e visitantes ao estado de `dados/`.

    Preserva `codigos_reserva` (códigos nunca se repetem) e `sessoes`.
    """
    with _transacao() as con:
        con.execute("DELETE FROM reservas")
        con.execute("DELETE FROM visitantes")
        for r in _ler_json("reservas.json"):
            con.execute(
                "INSERT OR IGNORE INTO codigos_reserva (codigo) VALUES (?)",
                (r["codigo"],),
            )
            con.execute(
                "INSERT INTO reservas (codigo, apartamento, area, data)"
                " VALUES (?, ?, ?, ?)",
                (r["codigo"], r["apartamento"], r["area"], r["data"]),
            )
        for v in _ler_json("visitantes.json"):
            con.execute(
                "INSERT INTO visitantes (apartamento, nome, data) VALUES (?, ?, ?)",
                (v["apartamento"], v["nome"], v["data"]),
            )


# --------------------------------------------------------------------------- #
# Sessões                                                                     #
# --------------------------------------------------------------------------- #


def registrar_sessao(session_id: str, apartamento: str) -> None:
    with _transacao() as con:
        con.execute(
            "INSERT INTO sessoes (session_id, apartamento) VALUES (?, ?)",
            (session_id, apartamento),
        )


def apartamento_da_sessao(session_id: str) -> str | None:
    con = _conectar()
    try:
        row = con.execute(
            "SELECT apartamento FROM sessoes WHERE session_id = ?", (session_id,)
        ).fetchone()
    finally:
        con.close()
    return row["apartamento"] if row else None


# --------------------------------------------------------------------------- #
# Reservas                                                                    #
# --------------------------------------------------------------------------- #


def reservas_ativas(apartamento: str) -> list[dict]:
    con = _conectar()
    try:
        rows = con.execute(
            "SELECT codigo, area, data FROM reservas"
            " WHERE apartamento = ? AND status = 'ativa' ORDER BY data, area",
            (apartamento,),
        ).fetchall()
    finally:
        con.close()
    return [dict(r) for r in rows]


def data_livre(area: str, data: str) -> bool:
    """Consulta a agenda da área sem revelar de quem é a reserva."""
    con = _conectar()
    try:
        row = con.execute(
            "SELECT 1 FROM reservas WHERE area = ? AND data = ? AND status = 'ativa'",
            (area, data),
        ).fetchone()
    finally:
        con.close()
    return row is None


def criar_reserva(apartamento: str, area: str, data: str) -> str | None:
    """Grava a reserva e devolve o código, ou None se a data já está ocupada.

    A exclusividade é garantida pelo índice único parcial
    `ux_reserva_ativa_por_area_data` no momento do INSERT: se outra reserva
    ativa entrou antes, o SQLite recusa a gravação e a transação é desfeita.
    """
    try:
        with _transacao() as con:
            seq = con.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM codigos_reserva"
            ).fetchone()[0]
            # Cinco dígitos: não colide com o formato RSV-NNNN dos dados iniciais.
            codigo = f"RSV-{10000 + seq}"
            con.execute(
                "INSERT INTO codigos_reserva (seq, codigo) VALUES (?, ?)",
                (seq, codigo),
            )
            con.execute(
                "INSERT INTO reservas (codigo, apartamento, area, data)"
                " VALUES (?, ?, ?, ?)",
                (codigo, apartamento, area, data),
            )
        return codigo
    except sqlite3.IntegrityError as erro:
        if "reservas.area, reservas.data" in str(erro):
            return None
        raise


def cancelar_reserva(apartamento: str, area: str, data: str) -> str | None:
    """Cancela a reserva ativa DO APARTAMENTO na área e data. Devolve o código."""
    with _transacao() as con:
        row = con.execute(
            "SELECT codigo FROM reservas WHERE apartamento = ? AND area = ?"
            " AND data = ? AND status = 'ativa'",
            (apartamento, area, data),
        ).fetchone()
        if row is None:
            return None
        con.execute(
            "UPDATE reservas SET status = 'cancelada' WHERE codigo = ?",
            (row["codigo"],),
        )
    return row["codigo"]


# --------------------------------------------------------------------------- #
# Visitantes                                                                  #
# --------------------------------------------------------------------------- #


def visitantes(apartamento: str) -> list[dict]:
    con = _conectar()
    try:
        rows = con.execute(
            "SELECT nome, data FROM visitantes WHERE apartamento = ? ORDER BY data, id",
            (apartamento,),
        ).fetchall()
    finally:
        con.close()
    return [dict(r) for r in rows]


def autorizar_visitante(apartamento: str, nome: str, data: str) -> None:
    with _transacao() as con:
        con.execute(
            "INSERT INTO visitantes (apartamento, nome, data) VALUES (?, ?, ?)",
            (apartamento, nome, data),
        )
