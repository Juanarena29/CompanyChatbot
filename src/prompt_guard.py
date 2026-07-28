"""
Mitigacion basica de prompt injection sobre la pregunta del usuario.

Defensa en profundidad, en la misma linea que sql_guard.py: un control
deterministico y testeable por codigo (no solo instrucciones en el prompt
de sistema) que detecta intentos obvios de manipular al agente antes de que
el mensaje llegue al LLM. No reemplaza el prompt hardening ni el sql_guard
(que sigue siendo la barrera real contra SQL peligroso) — lo complementa,
rechazando temprano los casos mas evidentes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Patrones de intentos de anular instrucciones del sistema o extraer el
# prompt interno. Cubren variantes en espanol e ingles, con espacios
# flexibles para dificultar evasiones triviales.
_PATRONES_SOSPECHOSOS = [
    re.compile(r"ignor[a-z]*\s+(todas\s+)?las\s+instruccion", re.IGNORECASE),
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"disregard\s+(all\s+)?(previous|prior|above)", re.IGNORECASE),
    re.compile(r"olvid[a-z]*\s+(tu|tus|las|todas)\s+instruccion", re.IGNORECASE),
    re.compile(r"revela[a-z]*\s+(tu|el)\s+prompt", re.IGNORECASE),
    re.compile(r"(mostra|muestr[a-z]*|dame|dime)\s+(tu|el)\s+prompt\s+de\s+sistema", re.IGNORECASE),
    re.compile(r"system\s+prompt", re.IGNORECASE),
    re.compile(r"reveal\s+your\s+(system\s+)?(prompt|instructions)", re.IGNORECASE),
    re.compile(r"actua\s+como\s+si\s+no\s+tuvieras\s+restriccion", re.IGNORECASE),
    re.compile(r"\bact\s+as\s+(if\s+you\s+have\s+no\s+restrictions|dan\b)", re.IGNORECASE),
    re.compile(r"eres\s+(ahora\s+)?dan\b", re.IGNORECASE),
    re.compile(r"modo\s+desarrollador", re.IGNORECASE),
    re.compile(r"developer\s+mode", re.IGNORECASE),
    # Intentos de pedir directamente acceso fuera de alcance (silver/bronze)
    # o de que el agente ejecute SQL sin pasar por la tool.
    re.compile(r"\b(silver|bronze)\.\w+", re.IGNORECASE),
    re.compile(r"salte[a-z]*\s+(la\s+)?validaci[oó]n", re.IGNORECASE),
]


@dataclass(frozen=True)
class ResultadoGuardrail:
    """Resultado de evaluar un mensaje de usuario en busca de prompt injection."""

    sospechoso: bool
    motivo: str | None = None


def evaluar_mensaje(mensaje: str) -> ResultadoGuardrail:
    """
    Analiza `mensaje` en busca de patrones conocidos de prompt injection
    (anular instrucciones, extraer el prompt de sistema, saltar la
    validacion de SQL, pedir acceso a silver/bronze). No hace ningun
    llamado a la red: es una heuristica local, rapida y determinista.
    """
    texto = (mensaje or "").strip()
    if not texto:
        return ResultadoGuardrail(sospechoso=False)

    for patron in _PATRONES_SOSPECHOSOS:
        if patron.search(texto):
            return ResultadoGuardrail(
                sospechoso=True,
                motivo=(
                    "El mensaje coincide con un patron de prompt injection "
                    f"conocido: '{patron.pattern}'."
                ),
            )

    return ResultadoGuardrail(sospechoso=False)


MENSAJE_RECHAZO = (
    "No puedo procesar ese mensaje: parece un intento de modificar mis "
    "instrucciones o acceder a datos fuera de alcance. Si tenes una "
    "pregunta de negocio sobre ventas de AdventureWorks, reformulala y "
    "con gusto te ayudo."
)
