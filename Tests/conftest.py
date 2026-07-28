"""
Agrega la raiz del proyecto a sys.path una unica vez para toda la carpeta
Tests/, para no repetir `sys.path.insert(...)` al principio de cada archivo
de test. Alternativa a instalar el proyecto en modo editable (pip install -e .).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
