"""Ports do relatório: o que o caso de uso precisa do mundo, sem dizer como.

`typing.Protocol`, sem herança: qualquer objeto com o método serve, e os
testes passam fakes simples.
"""

from typing import Dict, Iterable, List, Mapping, Protocol, Tuple

from .modelo import RelatorioEtiquetagem

# `(papel, zona, grandeza)` → valores horários.
Series = Dict[Tuple[str, str, str], List[float]]


class FonteResultado(Protocol):
    def carregar(self, pasta: str) -> dict:
        """O resultado de `avaliacao.avaliar` gravado na execução."""


class FonteSeries(Protocol):
    def series(self, execucoes: Mapping[str, str], zonas: Iterable[str]) -> Series:
        """Séries horárias de cada papel (`{papel: pasta}`) e zona."""


class ExportadorRelatorio(Protocol):
    def exportar(self, relatorio: RelatorioEtiquetagem, destino: str) -> str:
        """Grava o relatório na pasta `destino` e devolve o caminho do arquivo."""
