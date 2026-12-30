"""Planilha do resultado da etiquetagem INI-C (issue #27): domínio, adapters e execução."""

import ast
import json
import os
from queue import Queue

import pytest

from confortimetro.etiquetagem import avaliacao, execucao, norma
from confortimetro.etiquetagem.relatorio import (ErroRelatorio, abas, exportar_planilha,
                                                 montar_relatorio)
from confortimetro.etiquetagem.relatorio import modelo, montagem, portas
from confortimetro.etiquetagem.relatorio.adapters.planilha_xlsx import ARQUIVO, PlanilhaXlsx
from confortimetro.etiquetagem.relatorio.adapters.resultado_json import ResultadoJson


def _zona(nome, area, real, ref, phoct=None, fhdesc=None, cgtt=None):
    return {"zona": nome, "area": area,
            "real": {"resfriamento": real[0], "aquecimento": real[1], "total": sum(real)},
            "referencia": {"resfriamento": ref[0], "aquecimento": ref[1], "total": sum(ref)},
            "phoct": phoct, "fhdesc": fhdesc,
            "cgtt_real": sum(real) if cgtt is None else cgtt}


def _resultado(modo="condicionado"):
    hibrido = modo == "hibrido"
    zonas = [_zona("SALA2", 30.0, (500.0, 50.0), (800.0, 80.0),
                   phoct=60.0 if hibrido else None, fhdesc=0.4 if hibrido else None,
                   cgtt=500 * 0.4 + 50 if hibrido else None),
             _zona("SALA1", 20.0, (300.0, 0.0), (400.0, 0.0),
                   phoct=80.0 if hibrido else None, fhdesc=0.2 if hibrido else None,
                   cgtt=300 * 0.2 if hibrido else None)]
    execucoes = {"real": "g", "referencia": "g_inic_referencia"}
    if hibrido:
        execucoes["real_vn"] = "g_inic_real_vn"
    return {"classe": "B", "red_cgtt": 25.0,
            "cgtt_real": sum(z["cgtt_real"] for z in zonas), "cgtt_ref": 1280.0,
            "limites": {"A": 40.0, "B": 20.0, "C": 0.0, "D": -20.0},
            "modo": modo, "phoct": 68.0 if hibrido else None, "tipologia": "educacional",
            "zb": 2, "ff": 0.43, "area_envoltoria": 210.0, "volume": 150.0,
            "zonas": zonas, "execucoes": execucoes,
            "avisos": ["Zona SALA1: PAF 10.0 % → 40.0 %."],
            "aviso_estimativa": norma.AVISO_ESTIMATIVA}


# ------------------------------------------------------------ caso de uso

def test_condicionado_sem_aba_phoct_e_zonas_em_ordem():
    relatorio = montar_relatorio(_resultado())
    assert [c.zona for c in relatorio.cargas] == ["SALA1", "SALA2"]
    assert relatorio.conforto == () and relatorio.resumo.phoct_pct is None
    nomes = [aba.nome for aba in abas(relatorio)]
    assert nomes == ["Resumo", "Cargas por zona"]

    cargas = abas(relatorio)[1]
    assert cargas.linhas[0][:2] == ("SALA1", 20.0)
    total = cargas.linhas[-1]
    assert total[0] == "TOTAL" and total[-1] == pytest.approx(850.0)
    resumo = dict(abas(relatorio)[0].linhas)
    assert resumo["Classe da envoltória"] == "B"
    assert resumo["Aviso"] == "Zona SALA1: PAF 10.0 % → 40.0 %."
    assert resumo["Estimativa"] == norma.AVISO_ESTIMATIVA
    assert "PHOCT do edifício (%)" not in resumo


def test_hibrido_tem_phoct_por_zona():
    relatorio = montar_relatorio(_resultado("hibrido"))
    assert relatorio.hibrido and relatorio.resumo.phoct_pct == 68.0
    aba = next(a for a in abas(relatorio) if a.nome == "PHOCT por zona")
    assert aba.linhas == (("SALA1", 20.0, 80.0, 0.2), ("SALA2", 30.0, 60.0, 0.4))
    assert dict(abas(relatorio)[0].linhas)["PHOCT do edifício (%)"] == 68.0
    # Execuções na ordem dos papéis, não na do dict.
    assert [p for p, _ in relatorio.resumo.execucoes] == ["real", "real_vn", "referencia"]


def test_mesma_entrada_mesma_saida():
    assert montar_relatorio(_resultado("hibrido")) == montar_relatorio(_resultado("hibrido"))


def test_series_horarias_ordenadas_e_so_das_zonas_avaliadas():
    g = montagem.GRANDEZAS
    series = {("referencia", "SALA1", g[0]): [1.0, 2.0],
              ("real", "SALA1", g[2]): [20.0, 21.0, 22.0],
              ("real", "SALA1", g[0]): [3.0, 4.0, 5.0],
              ("real", "OUTRA", g[0]): [9.0]}
    relatorio = montar_relatorio(_resultado(), series)
    assert [(s.papel, s.zona, s.grandeza) for s in relatorio.series] == [
        ("real", "SALA1", g[0]), ("real", "SALA1", g[2]), ("referencia", "SALA1", g[0])]
    aba = abas(relatorio)[-1]
    assert aba.nome == "Série horária"
    assert aba.cabecalho[1] == "Real · SALA1 · Resfriamento (kWh)"
    assert len(aba.linhas) == 3 and aba.linhas[2] == (3, 5.0, 22.0, None)


def test_resultado_incompleto_vira_erro_do_dominio():
    resultado = _resultado()
    del resultado["classe"]
    with pytest.raises(ErroRelatorio, match="incompleto"):
        montar_relatorio(resultado)


@pytest.mark.parametrize("modulo", [modelo, montagem, portas])
def test_nucleo_sem_imports_de_io(modulo):
    proibidos = {"os", "io", "pandas", "openpyxl", "esoreader", "tkinter", "pathlib",
                 "shutil", "json"}
    with open(modulo.__file__, encoding="utf-8") as arquivo:
        arvore = ast.parse(arquivo.read())
    importados = set()
    for no in ast.walk(arvore):
        if isinstance(no, ast.Import):
            importados |= {alias.name.split(".")[0] for alias in no.names}
        elif isinstance(no, ast.ImportFrom) and no.level == 0:
            importados.add(no.module.split(".")[0])
        elif isinstance(no, ast.Call) and getattr(no.func, "id", None) == "open":
            pytest.fail(f"{modulo.__name__} chama open()")
    assert not importados & proibidos


# ------------------------------------------------------- contrato dos adapters

def test_planilha_xlsx_bate_com_o_json(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    resultado = _resultado("hibrido")
    avaliacao.gravar(resultado, [str(tmp_path)])

    caminho = exportar_planilha(str(tmp_path), uso="Ensino superior")
    assert caminho == os.path.join(str(tmp_path), ARQUIVO)
    livro = openpyxl.load_workbook(caminho, read_only=True)
    assert livro.sheetnames == ["Resumo", "Cargas por zona", "PHOCT por zona"]

    resumo = {linha[0]: linha[1] for linha in livro["Resumo"].iter_rows(values_only=True)}
    assert resumo["Tipologia"] == "Educacional" and resumo["Uso"] == "Ensino superior"
    assert resumo["Classe da envoltória"] == resultado["classe"]
    assert resumo["RedCgTT (%)"] == pytest.approx(resultado["red_cgtt"])
    assert resumo["CgTT real (kWh/ano)"] == pytest.approx(resultado["cgtt_real"])
    assert resumo["CgTT referência (kWh/ano)"] == pytest.approx(resultado["cgtt_ref"])

    linhas = list(livro["Cargas por zona"].iter_rows(values_only=True))
    assert linhas[0][0] == "Zona"
    por_zona = {linha[0]: linha for linha in linhas[1:]}
    for zona in resultado["zonas"]:
        linha = por_zona[zona["zona"]]
        assert linha[2] == pytest.approx(zona["real"]["resfriamento"])
        assert linha[7] == pytest.approx(zona["referencia"]["total"])
        assert linha[8] == pytest.approx(zona["cgtt_real"])
    assert por_zona["TOTAL"][8] == pytest.approx(resultado["cgtt_real"])
    livro.close()


def test_planilha_inclui_serie_quando_pedida(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    avaliacao.gravar(_resultado(), [str(tmp_path)])

    class Fake:
        def series(self, execucoes, zonas):
            assert sorted(zonas) == ["SALA1", "SALA2"] and execucoes == {"real": "x"}
            return {("real", "SALA1", montagem.GRANDEZAS[0]): [0.5] * 8760}

    caminho = exportar_planilha(str(tmp_path), {"real": "x"}, incluir_series=True,
                                fonte_series=Fake())
    livro = openpyxl.load_workbook(caminho, read_only=True)
    folha = livro["Série horária"]
    assert sum(1 for _ in folha.iter_rows(values_only=True)) == 8761
    livro.close()


def test_planilha_xlsx_em_pasta_inexistente_vira_erro(tmp_path):
    with pytest.raises(ErroRelatorio, match="gravar"):
        PlanilhaXlsx().exportar(montar_relatorio(_resultado()), str(tmp_path / "nao_existe"))


def test_resultado_json_valido_ausente_e_corrompido(tmp_path):
    avaliacao.gravar(_resultado(), [str(tmp_path)])
    assert ResultadoJson().carregar(str(tmp_path))["classe"] == "B"

    with pytest.raises(ErroRelatorio, match="não tem ETIQUETAGEM.json"):
        ResultadoJson().carregar(str(tmp_path / "vazia"))

    (tmp_path / avaliacao.ARQUIVO).write_text("{corrompido", encoding="utf-8")
    with pytest.raises(ErroRelatorio, match="Não foi possível ler"):
        ResultadoJson().carregar(str(tmp_path))
    (tmp_path / avaliacao.ARQUIVO).write_text(json.dumps([1]), encoding="utf-8")
    with pytest.raises(ErroRelatorio):
        ResultadoJson().carregar(str(tmp_path))


# ------------------------------------------------------------- integração

def _run_sem_energyplus(monkeypatch, tmp_path, opcoes, exportador):
    """`EtiquetagemRun` com os modelos e as simulações trocados por nada."""
    run = execucao.EtiquetagemRun.__new__(execucao.EtiquetagemRun)
    run.stop_requested, run.simulation, run.avisos = False, None, []
    run.opcoes, run._exportador = dict(opcoes), exportador
    run.primeira = str(tmp_path / "g")
    run.execucoes = {"real": run.primeira, "referencia": str(tmp_path / "g_inic_referencia")}
    for pasta in run.execucoes.values():
        os.makedirs(pasta)

    class Config:
        rooms = ["SALA1"]
        etiquetagem = {"tipologia": "educacional", "zb": 2, "idf_original": "x.idf"}
    run.configs = {"real": Config(), "referencia": Config()}

    class Simulacao:
        def __init__(self, cfg):
            pass

        def run(self, q):
            q.put("EXIT")

    import confortimetro.simulation
    monkeypatch.setattr(confortimetro.simulation, "Simulation", Simulacao)
    monkeypatch.setattr(avaliacao, "avaliar", lambda *a, **k: _resultado())
    q = Queue()
    run.run(q)
    mensagens = []
    while not q.empty():
        mensagens.append(q.get())
    return run, mensagens


def test_exportador_so_com_a_opcao_marcada(monkeypatch, tmp_path):
    chamadas = []

    def fake(pasta, execucoes, incluir_series=False, uso=None):
        chamadas.append((pasta, dict(execucoes), incluir_series, uso))
        return os.path.join(pasta, ARQUIVO)

    _run, mensagens = _run_sem_energyplus(monkeypatch, tmp_path / "desligada",
                                          {"uso": "Ensino superior"}, fake)
    assert chamadas == [] and mensagens[-1] == "EXIT"
    assert not any("planilha" in str(m) for m in mensagens)

    run, mensagens = _run_sem_energyplus(
        monkeypatch, tmp_path / "ligada",
        {"uso": "Ensino superior", "planilha": True, "planilha_series": True}, fake)
    assert chamadas == [(run.primeira, run.execucoes, True, "Ensino superior")]
    assert any(str(m).startswith("INI-C: planilha do resultado em") for m in mensagens)
    assert mensagens[-1] == "EXIT"


def test_falha_do_exportador_vira_warning(monkeypatch, tmp_path):
    def quebra(*a, **k):
        raise ErroRelatorio("disco cheio")

    run, mensagens = _run_sem_energyplus(monkeypatch, tmp_path, {"planilha": True}, quebra)
    assert "WARNING INI-C: planilha do resultado não gerada: disco cheio" in mensagens
    assert mensagens[-1] == "EXIT"
    # A nota continua gravada.
    assert avaliacao.ler(run.primeira)["classe"] == "B"


def test_cli_liga_a_planilha(monkeypatch):
    import cli

    capturado = {}

    class Run:
        def __init__(self, config, opcoes, primeira):
            capturado.update(opcoes)

    monkeypatch.setattr(execucao, "EtiquetagemRun", Run)
    config = type("C", (), {"epw_path": None, "source_idf_path": None, "idf_path": None,
                            "output_path": "x"})()
    cli._etiquetagem(config, cli.parse_args(["--inic", "condicionado", "--zb", "2"]))
    assert capturado["planilha"] is False and capturado["planilha_series"] is False
    cli._etiquetagem(config, cli.parse_args(["--inic", "hibrido", "--zb", "2",
                                             "--inic-planilha-series"]))
    assert capturado["planilha"] is True and capturado["planilha_series"] is True


def test_series_eso_le_cargas_em_kwh_e_operativa(tmp_path):
    from confortimetro.etiquetagem import modelos
    from confortimetro.etiquetagem.relatorio.adapters.series_eso import SeriesEso

    pasta = tmp_path / "real"
    pasta.mkdir()
    (pasta / "eplusout.eso").write_text(
        "Program Version,EnergyPlus, Version 9.6.0, YMD=2026.12.30 10:00\n"
        "2,8,Day of Simulation[],Month[],Day of Month[],DST Indicator[1=yes 0=no],"
        "Hour[],StartMinute[],EndMinute[],DayType ! When Daily Report Variables Requested\n"
        f"7,1,SALA1 IDEAL LOADS AIR SYSTEM,{modelos.VARIAVEIS[0]} [J] !Hourly\n"
        f"8,1,SALA1,{modelos.VARIAVEIS[2]} [C] !Hourly\n"
        "End of Data Dictionary\n"
        "2,1,1,1,0,1,0.00,60.00,Monday\n7,3600000.0\n8,22.5\n"
        "2,1,1,1,0,2,0.00,60.00,Monday\n7,7200000.0\n8,23.0\n"
        "End of Data\n", encoding="latin-1")
    series = SeriesEso().series({"real": str(pasta)}, ["sala1"])
    g = montagem.GRANDEZAS
    assert series[("real", "SALA1", g[0])] == pytest.approx([1.0, 2.0])
    assert series[("real", "SALA1", g[2])] == pytest.approx([22.5, 23.0])
    # Sem aquecimento no ESO, a coluna não aparece.
    assert ("real", "SALA1", g[1]) not in series

    with pytest.raises(ErroRelatorio):
        SeriesEso().series({"referencia": str(tmp_path / "sem_eso")}, ["SALA1"])
