"""Domínio do relatório da etiquetagem: o que a planilha mostra, sem formato.

Nada aqui sabe de Excel, pandas, disco ou ESO. As unidades vão no nome do
campo, porque a planilha não tem como dizer de onde veio cada número.
"""

from dataclasses import dataclass, field
from typing import Optional, Tuple


class ErroRelatorio(Exception):
    """Falha ao ler ou gravar o relatório; a mensagem vai ao usuário."""


@dataclass(frozen=True)
class Resumo:
    tipologia: str
    uso: str
    modo: str
    zb: int
    ff: float
    area_envoltoria_m2: float
    volume_m3: float
    classe: str
    red_cgtt_pct: float
    cgtt_real_kwh: float
    cgtt_ref_kwh: float
    limites_pct: Tuple[Tuple[str, float], ...]
    phoct_pct: Optional[float]
    execucoes: Tuple[Tuple[str, str], ...]
    avisos: Tuple[str, ...]
    aviso_estimativa: str


@dataclass(frozen=True)
class CargaZona:
    zona: str
    area_m2: float
    real_resfriamento_kwh: float
    real_aquecimento_kwh: float
    real_total_kwh: float
    referencia_resfriamento_kwh: float
    referencia_aquecimento_kwh: float
    referencia_total_kwh: float
    # Carga que entra na CgTT do real: no híbrido, refrigeração × FHdesc.
    cgtt_real_kwh: float


@dataclass(frozen=True)
class ConfortoZona:
    zona: str
    area_m2: float
    phoct_pct: float
    fhdesc: float


@dataclass(frozen=True)
class SerieHoraria:
    papel: str
    zona: str
    grandeza: str
    valores: Tuple[float, ...]


@dataclass(frozen=True)
class Aba:
    """Uma tabela pronta para qualquer formato: nome, cabeçalho e linhas."""
    nome: str
    cabecalho: Tuple[str, ...]
    linhas: Tuple[tuple, ...]


@dataclass(frozen=True)
class RelatorioEtiquetagem:
    resumo: Resumo
    cargas: Tuple[CargaZona, ...]
    conforto: Tuple[ConfortoZona, ...] = ()
    series: Tuple[SerieHoraria, ...] = field(default=())

    @property
    def hibrido(self) -> bool:
        return self.resumo.modo == "hibrido"
