"""Configuração: variáveis de ambiente e caminhos do projeto."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

# Dados oficiais do condomínio (somente leitura).
DADOS = RAIZ / "dados"

# Estado gerado pela aplicação (fora do Git).
RUNTIME = RAIZ / "runtime"
BANCO_CONDOMINIO = RUNTIME / "condominio.db"
BANCO_SESSOES = RUNTIME / "sessoes.db"

APP_NAME = "residencial_aurora"
MODELO = os.environ.get("AURORA_MODELO") or "gemini-3.5-flash-lite"
