"""Caso de uso: do resultado da avaliação ao relatório e às suas abas.

Puro e determinístico: mesma entrada, mesma saída, sem I/O. Toda regra de o
que entra na planilha (ordem das zonas, PHOCT só no híbrido, avisos) mora
aqui, para que um formato novo seja só outro adapter.
"""

from typing import Mapping, Optional, Sequence, Tuple

from .modelo import (Aba, CargaZona, ConfortoZona, ErroRelatorio,
                     RelatorioEtiquetagem, Resumo, SerieHoraria)

PAPEIS = {"real": "Real", "real_vn": "Real ventilado", "referencia": "Referência"}
ORDEM_PAPEIS = ("real", "real_vn", "referencia")
MODOS = {"condicionado": "Condicionado", "hibrido": "Híbrido (ventilação natural)"}
# Grandezas das séries horárias, na ordem das colunas.
GRANDEZAS = ("Resfriamento (kWh)", "Aquecimento (kWh)", "Temperatura operativa (°C)")


def montar_relatorio(resultado: Mapping, series: Optional[Mapping] = None) -> RelatorioEtiquetagem:
    """O relatório a partir do dict de `avaliacao.avaliar` (ou do JSON gravado)."""
    try:
        zonas = sorted(resultado["zonas"], key=lambda z: z["zona"])
        hibrido = resultado["modo"] == "hibrido"
        limites = resultado["limites"]
        resumo = Resumo(
            tipologia=resultado.get("tipologia_nome") or resultado["tipologia"],
            uso=resultado.get("uso") or "",
            modo=resultado["modo"],
            zb=int(resultado["zb"]),
            ff=float(resultado["ff"]),
            area_envoltoria_m2=float(resultado.get("area_envoltoria") or 0.0),
            volume_m3=float(resultado.get("volume") or 0.0),
            classe=resultado["classe"],
            red_cgtt_pct=float(resultado["red_cgtt"]),
            cgtt_real_kwh=float(resultado["cgtt_real"]),
            cgtt_ref_kwh=float(resultado["cgtt_ref"]),
            limites_pct=tuple((classe, float(limites[classe]))
                              for classe in sorted(limites)),
            phoct_pct=(float(resultado["phoct"])
                       if hibrido and resultado.get("phoct") is not None else None),
            execucoes=tuple((papel, resultado.get("execucoes", {})[papel])
                            for papel in ORDEM_PAPEIS
                            if papel in resultado.get("execucoes", {})),
            avisos=tuple(resultado.get("avisos") or ()),
            aviso_estimativa=resultado.get("aviso_estimativa") or "",
        )
        cargas = tuple(_carga(zona) for zona in zonas)
        conforto = tuple(ConfortoZona(zona=z["zona"], area_m2=float(z.get("area") or 0.0),
                                      phoct_pct=float(z["phoct"]), fhdesc=float(z["fhdesc"]))
                         for z in zonas if hibrido)
    except (KeyError, TypeError, ValueError) as erro:
        raise ErroRelatorio(f"O resultado da etiquetagem está incompleto ({erro}).") from erro
    return RelatorioEtiquetagem(resumo, cargas, conforto,
                                _series(series or {}, [c.zona for c in cargas]))


def _carga(zona: Mapping) -> CargaZona:
    real, ref = zona["real"], zona["referencia"]
    return CargaZona(
        zona=zona["zona"], area_m2=float(zona.get("area") or 0.0),
        real_resfriamento_kwh=float(real["resfriamento"]),
        real_aquecimento_kwh=float(real["aquecimento"]),
        real_total_kwh=float(real["total"]),
        referencia_resfriamento_kwh=float(ref["resfriamento"]),
        referencia_aquecimento_kwh=float(ref["aquecimento"]),
        referencia_total_kwh=float(ref["total"]),
        cgtt_real_kwh=float(zona["cgtt_real"]))


def _series(series: Mapping, zonas: Sequence[str]) -> Tuple[SerieHoraria, ...]:
    """Ordena por papel, zona e grandeza; o que não é zona avaliada fica fora."""
    chaves = [(papel, zona, grandeza) for papel in ORDEM_PAPEIS for zona in zonas
              for grandeza in GRANDEZAS if (papel, zona, grandeza) in series]
    return tuple(SerieHoraria(papel, zona, grandeza, tuple(series[(papel, zona, grandeza)]))
                 for papel, zona, grandeza in chaves)


def abas(relatorio: RelatorioEtiquetagem) -> Tuple[Aba, ...]:
    """As tabelas do relatório, na ordem em que aparecem na planilha."""
    resultado = [_aba_resumo(relatorio.resumo), _aba_cargas(relatorio)]
    if relatorio.hibrido and relatorio.conforto:
        resultado.append(Aba("PHOCT por zona",
                             ("Zona", "Área (m²)", "PHOCT (%)", "FHdesc"),
                             tuple((c.zona, c.area_m2, c.phoct_pct, c.fhdesc)
                                   for c in relatorio.conforto)))
    if relatorio.series:
        resultado.append(_aba_series(relatorio.series))
    return tuple(resultado)


def _aba_resumo(resumo: Resumo) -> Aba:
    linhas = [
        ("Tipologia", resumo.tipologia),
        ("Uso", resumo.uso),
        ("Modo", MODOS.get(resumo.modo, resumo.modo)),
        ("Zona bioclimática", resumo.zb),
        ("Fator de forma (FF)", resumo.ff),
        ("Área da envoltória (m²)", resumo.area_envoltoria_m2),
        ("Volume (m³)", resumo.volume_m3),
        ("Classe da envoltória", resumo.classe),
        ("RedCgTT (%)", resumo.red_cgtt_pct),
        ("CgTT real (kWh/ano)", resumo.cgtt_real_kwh),
        ("CgTT referência (kWh/ano)", resumo.cgtt_ref_kwh),
    ]
    linhas += [(f"Limite da classe {classe}: RedCgTT > (%)", valor)
               for classe, valor in resumo.limites_pct]
    if resumo.phoct_pct is not None:
        linhas.append(("PHOCT do edifício (%)", resumo.phoct_pct))
    linhas += [(f"Execução {PAPEIS.get(papel, papel).lower()}", pasta)
               for papel, pasta in resumo.execucoes]
    linhas += [("Aviso", aviso) for aviso in resumo.avisos]
    if resumo.aviso_estimativa:
        linhas.append(("Estimativa", resumo.aviso_estimativa))
    return Aba("Resumo", ("Item", "Valor"), tuple(linhas))


def _aba_cargas(relatorio: RelatorioEtiquetagem) -> Aba:
    cabecalho = ("Zona", "Área (m²)",
                 "Real resfriamento (kWh/ano)", "Real aquecimento (kWh/ano)",
                 "Real total (kWh/ano)",
                 "Referência resfriamento (kWh/ano)", "Referência aquecimento (kWh/ano)",
                 "Referência total (kWh/ano)", "CgTT real (kWh/ano)")
    linhas = tuple((c.zona, c.area_m2, c.real_resfriamento_kwh, c.real_aquecimento_kwh,
                    c.real_total_kwh, c.referencia_resfriamento_kwh,
                    c.referencia_aquecimento_kwh, c.referencia_total_kwh, c.cgtt_real_kwh)
                   for c in relatorio.cargas)
    total = ("TOTAL", sum(c.area_m2 for c in relatorio.cargas),
             *(sum(linha[i] for linha in linhas) for i in range(2, len(cabecalho))))
    return Aba("Cargas por zona", cabecalho, linhas + (total,) if linhas else linhas)


def _aba_series(series: Tuple[SerieHoraria, ...]) -> Aba:
    """Hora do ano na primeira coluna; uma coluna por papel, zona e grandeza.
    Séries de tamanhos diferentes ficam com células vazias no fim."""
    cabecalho = ("Hora",) + tuple(f"{PAPEIS.get(s.papel, s.papel)} · {s.zona} · {s.grandeza}"
                                  for s in series)
    horas = max(len(s.valores) for s in series)
    linhas = tuple((hora + 1,) + tuple(s.valores[hora] if hora < len(s.valores) else None
                                       for s in series)
                   for hora in range(horas))
    return Aba("Série horária", cabecalho, linhas)
