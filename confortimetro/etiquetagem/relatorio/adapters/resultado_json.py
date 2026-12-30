"""Lê o `ETIQUETAGEM.json` que `avaliacao.gravar` deixou na execução."""

import json
import os

from confortimetro.etiquetagem.avaliacao import ARQUIVO

from ..modelo import ErroRelatorio


class ResultadoJson:
    def carregar(self, pasta: str) -> dict:
        caminho = os.path.join(pasta, ARQUIVO)
        try:
            with open(caminho, encoding="utf-8") as arquivo:
                resultado = json.load(arquivo)
        except FileNotFoundError as erro:
            raise ErroRelatorio(f"A execução não tem {ARQUIVO}: {pasta}") from erro
        except (OSError, ValueError) as erro:
            raise ErroRelatorio(f"Não foi possível ler {caminho}: {erro}") from erro
        if not isinstance(resultado, dict):
            raise ErroRelatorio(f"{caminho} não tem o resultado da etiquetagem.")
        return resultado
