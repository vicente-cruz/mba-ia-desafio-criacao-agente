"""Consulta seletiva ao regulamento (Garantia 4).

`dados/regulamento.md` é dividido pelos títulos `## Capítulo <romano>: <assunto>`.
Os agentes só veem o índice (número e assunto de cada capítulo) e recebem, por
tool, o texto de UM capítulo por vez, nunca o arquivo inteiro.
"""

import re

from aurora.config import DADOS

_TITULO = re.compile(r"^## Capítulo ([IVXLC]+): (.+)$", re.MULTILINE)


def _carregar() -> dict[str, tuple[str, str]]:
    texto = (DADOS / "regulamento.md").read_text(encoding="utf-8")
    titulos = list(_TITULO.finditer(texto))
    capitulos = {}
    for i, m in enumerate(titulos):
        fim = titulos[i + 1].start() if i + 1 < len(titulos) else len(texto)
        capitulos[m.group(1)] = (m.group(2).strip(), texto[m.start():fim].strip())
    return capitulos


CAPITULOS = _carregar()

INDICE = "\n".join(
    f"- Capítulo {numero}: {assunto}" for numero, (assunto, _) in CAPITULOS.items()
)


def normalizar(numero: str) -> str:
    """'iv', 'Capítulo IV' -> 'IV'."""
    return numero.strip().upper().removeprefix("CAPÍTULO").strip()


def capitulo(numero: str) -> tuple[str, str] | None:
    """(assunto, texto) de UM capítulo, ou None se o número não existe."""
    return CAPITULOS.get(normalizar(numero))
