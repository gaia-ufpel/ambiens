"""Séries horárias de carga e temperatura operativa a partir do `eplusout.eso`.

Os nomes das variáveis e o sufixo do sistema ideal vêm de `modelos` e
`avaliacao`: são as saídas que os modelos gerados pedem ao EnergyPlus.
"""

import os
from typing import Iterable, Mapping

import esoreader

from confortimetro.etiquetagem import avaliacao, modelos

from ..montagem import GRANDEZAS
from ..modelo import ErroRelatorio
from ..portas import Series


class SeriesEso:
    def series(self, execucoes: Mapping[str, str], zonas: Iterable[str]) -> Series:
        zonas = [zona.upper() for zona in zonas]
        resultado: Series = {}
        for papel, pasta in execucoes.items():
            caminho = os.path.join(pasta, "eplusout.eso")
            try:
                eso = esoreader.read_from_path(caminho)
            except Exception as erro:  # esoreader não tem exceção própria
                raise ErroRelatorio(f"Não foi possível ler {caminho}: {erro}") from erro
            frio = avaliacao._series(eso, modelos.VARIAVEIS[0])
            calor = avaliacao._series(eso, modelos.VARIAVEIS[1])
            operativa = avaliacao._series(eso, modelos.VARIAVEIS[2])
            for zona in zonas:
                ideal = zona + avaliacao.SUFIXO_IDEAL
                for grandeza, valores, escala in (
                        (GRANDEZAS[0], frio.get(ideal), avaliacao.J_POR_KWH),
                        (GRANDEZAS[1], calor.get(ideal), avaliacao.J_POR_KWH),
                        (GRANDEZAS[2], operativa.get(zona), 1.0)):
                    if valores is not None:
                        resultado[(papel, zona, grandeza)] = [v / escala for v in valores]
        return resultado
