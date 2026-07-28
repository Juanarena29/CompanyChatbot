"""
Wrapper del agente LangGraph (src/agent.py) en el patron mlflow.pyfunc.ChatAgent,
necesario para registrar el modelo en Unity Catalog Model Registry y servirlo
como Databricks Model Serving endpoint (paso 5 del roadmap).

Stateless por diseno, en dos sentidos:

1. De cara al protocolo ChatAgent: cada llamada a predict() recibe la lista
   completa de mensajes de la conversacion (contrato estandar), no depende
   del checkpointer en RAM de src/agent.py (MemorySaver no sobrevive a
   multiples replicas del endpoint ni a reinicios del contenedor). Se abre un
   thread_id nuevo en cada predict() solo para satisfacer la firma del grafo
   LangGraph; el historial real que ve el agente en cada llamada es siempre
   el que llega en el request. La persistencia de memoria entre requests HTTP
   queda para una etapa posterior del roadmap.
2. De cara a como se serializa el objeto: predict() NUNCA guarda el agente
   LangGraph construido en self — lo arma como variable local en cada
   llamada. Se probo cachearlo en self._agente (construir una sola vez,
   reusar despues) pero rompe el registro: mlflow.pyfunc.log_model, para
   modelos ChatAgent, siempre corre un predict() real de validacion ANTES de
   serializar la instancia con cloudpickle — si ese predict() deja el grafo
   LangGraph vivo en self (con locks de threads del cliente HTTP de OpenAI y
   del checkpointer), cloudpickle no puede serializarlo
   ("cannot pickle '_thread.RLock' object"). Sin cachear nada en self, la
   instancia siempre queda trivial de serializar (self.__dict__ vacio),
   aunque el costo es reconstruir el agente (con su consulta de esquema a
   Databricks) en cada request.
"""
from __future__ import annotations

import uuid
from typing import Any, Optional

from mlflow.pyfunc import ChatAgent
from mlflow.types.agent import ChatAgentMessage, ChatAgentResponse, ChatContext

from src.agent import crear_agente
from src.prompt_guard import MENSAJE_RECHAZO, evaluar_mensaje


class AdventureWorksChatAgent(ChatAgent):
    """Agente Text-to-SQL de AdventureWorks, servido via Databricks Model Serving."""

    def predict(
        self,
        messages: list[ChatAgentMessage],
        context: Optional[ChatContext] = None,
        custom_inputs: Optional[dict[str, Any]] = None,
    ) -> ChatAgentResponse:
        if not messages or messages[-1].role != "user":
            raise ValueError("El ultimo mensaje de la conversacion debe ser del usuario.")

        resultado_guard = evaluar_mensaje(messages[-1].content)
        if resultado_guard.sospechoso:
            return ChatAgentResponse(
                messages=[
                    ChatAgentMessage(
                        role="assistant", content=MENSAJE_RECHAZO, id=str(uuid.uuid4())
                    )
                ]
            )

        agente = crear_agente()
        config = {"configurable": {"thread_id": str(uuid.uuid4())}}
        mensajes_langchain = [{"role": m.role, "content": m.content} for m in messages]
        resultado = agente.invoke({"messages": mensajes_langchain}, config=config)
        texto_respuesta = resultado["messages"][-1].content

        return ChatAgentResponse(
            messages=[
                ChatAgentMessage(role="assistant", content=texto_respuesta, id=str(uuid.uuid4()))
            ]
        )


def crear_chat_agente() -> AdventureWorksChatAgent:
    return AdventureWorksChatAgent()
