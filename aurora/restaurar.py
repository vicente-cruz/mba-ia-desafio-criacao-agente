"""Restaura reservas e visitantes ao estado de `dados/`.

Uso (com a API parada): uv run python -m aurora.restaurar

As sessões e o histórico de códigos de reserva são preservados.
"""

from aurora import banco

if __name__ == "__main__":
    banco.inicializar()
    banco.restaurar_dados_iniciais()
    print("Dados iniciais restaurados (reservas e visitantes). Sessões preservadas.")
