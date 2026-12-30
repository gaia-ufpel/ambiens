"""Grava o relatório em `ETIQUETAGEM.xlsx`, uma aba por tabela de `montagem.abas`.

A escrita é a de `results.writer.write_frames`: modo write-only e arquivo
temporário renomeado no fim, para nunca deixar um .xlsx pela metade.
"""

import os

import pandas

from confortimetro.results.writer import write_frames

from ..modelo import ErroRelatorio, RelatorioEtiquetagem
from ..montagem import abas

ARQUIVO = "ETIQUETAGEM.xlsx"


class PlanilhaXlsx:
    def __init__(self, nome: str = ARQUIVO):
        self.nome = nome

    def exportar(self, relatorio: RelatorioEtiquetagem, destino: str) -> str:
        caminho = os.path.join(destino, self.nome)
        frames = [(aba.nome[:31], pandas.DataFrame(list(aba.linhas), columns=list(aba.cabecalho)))
                  for aba in abas(relatorio)]
        try:
            write_frames(caminho, frames)
        except OSError as erro:
            raise ErroRelatorio(f"Não foi possível gravar {caminho}: {erro}") from erro
        return caminho
