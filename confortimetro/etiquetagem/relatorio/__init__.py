"""Relatório da etiquetagem INI-C em planilha (ports and adapters).

`modelo` (domínio), `montagem` (caso de uso) e `portas` não fazem I/O; os
`adapters` leem o JSON e o ESO e gravam o .xlsx. `exportar_planilha` é o
composition root: o único lugar que escolhe as implementações concretas.
"""

from typing import Mapping, Optional

from .modelo import ErroRelatorio, RelatorioEtiquetagem
from .montagem import abas, montar_relatorio
from .portas import ExportadorRelatorio, FonteResultado, FonteSeries

__all__ = ["ErroRelatorio", "RelatorioEtiquetagem", "abas", "exportar_planilha",
           "montar_relatorio"]


def exportar_planilha(pasta: str, execucoes: Optional[Mapping[str, str]] = None,
                      incluir_series: bool = False, uso: Optional[str] = None,
                      fonte: Optional[FonteResultado] = None,
                      fonte_series: Optional[FonteSeries] = None,
                      exportador: Optional[ExportadorRelatorio] = None) -> str:
    """Grava a planilha do resultado gravado em `pasta` e devolve o caminho.

    As séries horárias saem do ESO de cada papel em `execucoes`
    (`{papel: pasta}`); sem `incluir_series`, o ESO nem é aberto.
    """
    from confortimetro.etiquetagem import norma

    if fonte is None:
        from .adapters.resultado_json import ResultadoJson
        fonte = ResultadoJson()
    if exportador is None:
        from .adapters.planilha_xlsx import PlanilhaXlsx
        exportador = PlanilhaXlsx()

    resultado = dict(fonte.carregar(pasta))
    if uso and not resultado.get("uso"):
        resultado["uso"] = uso
    tipologia = norma.TIPOLOGIAS.get(resultado.get("tipologia"), {})
    resultado.setdefault("tipologia_nome", tipologia.get("nome"))

    series = None
    if incluir_series and execucoes:
        if fonte_series is None:
            from .adapters.series_eso import SeriesEso
            fonte_series = SeriesEso()
        series = fonte_series.series(execucoes, [z["zona"] for z in resultado.get("zonas", [])])
    return exportador.exportar(montar_relatorio(resultado, series), pasta)
