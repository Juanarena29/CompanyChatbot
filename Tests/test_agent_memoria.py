"""
Test manual del agente LangGraph (src/agent.py) contra Databricks y OpenAI
reales. Hace varios turnos en el mismo thread_id para confirmar que el
checkpointer mantiene contexto entre preguntas (ej. "y en 2014?" sin repetir
que se habla de vw_internet_sales).
Requiere OPENAI_API_KEY en el .env.
Correr con: python Tests/test_agent_memoria.py
"""
import sys
from pathlib import Path

if sys.stdout.encoding != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.agent import crear_agente, preguntar


def main():
    agente = crear_agente()
    thread_id = "test-memoria-1"

    turnos = [
        "¿Cuántas ventas de internet (vw_internet_sales) hubo en el año 2013?",
        "¿Y en 2014? (mismo tipo de venta que te pregunte antes)",
        "¿Cuál de los dos años tuvo más ventas, el que te pregunte primero o el segundo?",
    ]

    for i, pregunta in enumerate(turnos, start=1):
        print(f"--- Turno {i} ---")
        print(f"Usuario: {pregunta}")
        respuesta = preguntar(agente, pregunta, thread_id=thread_id)
        print(f"Agente: {respuesta}\n")


if __name__ == "__main__":
    main()
