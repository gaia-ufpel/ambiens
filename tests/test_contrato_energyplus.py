"""Contrato entre os stubs dos testes e a saída real do EnergyPlus 9.4.

A fixture `tests/fixtures/energyplus_real` saiu de uma simulação real e curta
(FAURB, ATELIE1, COMPLETE, 5 a 8/1/2015), gerada por
`scripts/gerar_fixture_energyplus.py`. Os outros testes montam planilhas, ESO e
`eplustbl.csv` à mão; estes conferem que o formato suposto por eles é o que o
EnergyPlus escreve e que o pipeline de verdade lê esses arquivos.

Não precisam do EnergyPlus instalado. Se a saída mudar (outra versão, outro
modelo, outra Output:Variable), regere a fixture e veja o que quebra aqui.
"""

import gzip
import json
import shutil
from pathlib import Path

import pandas
import pytest

from confortimetro.control import motivos
from confortimetro.idf import read_run_period, read_timesteps_per_hour
from confortimetro.results import series, tabular
from confortimetro.results.compare import recompute_run
from confortimetro.results.excel import run_period_offset, summary_rooms_results_from_eso

FIXTURE = Path(__file__).parent / "fixtures" / "energyplus_real"
ROOM = "ATELIE1"
MANIFEST = json.loads((FIXTURE / "MANIFESTO.json").read_text(encoding="utf-8"))
SCHEDULES = ("janela", "ventilador", "ac", "doas", "em_conforto")
# Energias por timestep, em J: os stubs usam 3,6e6 J = 1 kWh por linha.
ENERGIES = ("aquecimento", "resfriamento", "energia_ac", "energia_ventilador",
            "energia_outros", "energia_iluminacao", "energia_total",
            "janelas_ganho", "janelas_perda")


def _copy_run(destination: Path, names=None) -> Path:
    """Cópia da execução em `destination/run`, com os `.gz` descomprimidos.

    A pasta se chama `run` como a original: `Nome do arquivo` nas
    estatísticas é o nome da pasta.
    """
    run = destination / "run"
    run.mkdir()
    for path in FIXTURE.iterdir():
        name = path.name.removesuffix(".gz")
        if names is not None and name not in names:
            continue
        if path.suffix == ".gz":
            with gzip.open(path, "rb") as src, open(run / name, "wb") as dst:
                shutil.copyfileobj(src, dst)
        else:
            shutil.copy(path, run / name)
    return run


@pytest.fixture(scope="module")
def real():
    return pandas.read_excel(FIXTURE / f"{ROOM}.xlsx")


def _eso_environments(path: Path) -> dict:
    """Quantos registros de timestep cada ambiente (design day ou RunPeriod) tem."""
    counts, current, data = {}, None, False
    with open(path, encoding="latin-1") as handle:
        for line in handle:
            if line.startswith("End of Data Dictionary"):
                data = True
            elif data:
                ident, _, rest = line.partition(",")
                if ident == "1":
                    current = rest.split(",")[0]
                    counts[current] = 0
                elif ident == "2":
                    counts[current] += 1
    return counts


def test_fixture_veio_do_energyplus_9_4(tmp_path):
    assert MANIFEST["energyplus"] == "9.4"
    run = _copy_run(tmp_path, {"eplusout.eso", "eplusout.end", "eplusout.err"})
    header = (run / "eplusout.eso").read_text(encoding="latin-1").splitlines()[0]
    assert "Version 9.4.0" in header
    assert "Completed Successfully" in (run / "eplusout.end").read_text()
    assert "**  Fatal  **" not in (run / "eplusout.err").read_text(encoding="latin-1")


def _eso_with_design_days(source: Path, target: Path, design_days: list):
    """Reescreve o ESO com outros ambientes antes do RunPeriod.

    `design_days` lista os índices dos design days originais (0 inverno,
    1 verão), na ordem desejada; repetir um índice duplica o ambiente.
    """
    with open(source, encoding="latin-1") as handle:
        lines = handle.readlines()
    end = lines.index("End of Data Dictionary\n") + 1
    blocks, tail = [], []
    for line in lines[end:]:
        if line.startswith("1,"):
            blocks.append([line])
        elif line.startswith("End of Data") or not line.split(",", 1)[0].isdigit():
            tail.append(line)
        else:
            blocks[-1].append(line)
    *sizing, run = blocks
    body = [line for index in design_days for line in sizing[index]] + run
    with open(target, "w", encoding="latin-1") as handle:
        handle.writelines(lines[:end] + body + tail)


def test_eso_real_traz_design_days_antes_do_runperiod(tmp_path):
    """O que o ESO grava antes do RunPeriod são os SizingPeriod:DesignDay."""
    run = _copy_run(tmp_path, {"eplusout.eso", "modelo.idf"})
    environments = _eso_environments(run / "eplusout.eso")
    assert list(environments) == ["CAMAQUA_INVERNO", "CAMAQUA_VERAO", "RUN"]
    steps = read_timesteps_per_hour(str(run / "modelo.idf"))
    start, end = read_run_period(str(run / "modelo.idf"))
    assert environments["RUN"] == (end - start) / pandas.Timedelta(minutes=60 // steps)
    # id 7 é a Site Outdoor Air Drybulb Temperature (TimeStep): 2 design days de 24 h.
    assert run_period_offset(str(run / "eplusout.eso"), 7) == 2 * 24 * steps


@pytest.mark.parametrize("design_days", [[], [1], [0, 1], [0, 1, 1]],
                         ids=["sem", "um", "dois", "tres"])
def test_extracao_independe_do_numero_de_design_days(tmp_path, real, design_days):
    """A extração fica com o RunPeriod qualquer que seja o número de design days (#32)."""
    run = _copy_run(tmp_path, {"eplusout.eso", "modelo.idf"})
    _eso_with_design_days(run / "eplusout.eso", run / "eplusout.eso", design_days)
    start, end = read_run_period(str(run / "modelo.idf"))

    frames = summary_rooms_results_from_eso(
        str(run), [ROOM], timesteps_per_hour=read_timesteps_per_hour(str(run / "modelo.idf")),
        start_date=start, end_date=end)

    pandas.testing.assert_frame_equal(frames[ROOM].reset_index(drop=True), real,
                                      check_dtype=False)


def _eso_split_run(source: Path, target: Path, day: int, reverse=False):
    """Parte o RunPeriod do ESO em dois ambientes, como um IDF com dois RunPeriod.

    O segundo ambiente (`RP2`) começa no primeiro timestep de `day` de janeiro;
    o registro `1,` dele é cópia do `1,RUN,...` com outro nome. Com `reverse`, o
    segundo trecho vem antes do primeiro, como um IDF que lista julho antes de
    janeiro.
    """
    with open(source, encoding="latin-1") as handle:
        lines = handle.readlines()
    end = lines.index("End of Data Dictionary\n") + 1
    run_at = next(i for i in range(end, len(lines)) if lines[i].startswith("1,RUN,"))
    split_at = next(i for i in range(run_at, len(lines))
                    if lines[i].startswith("2,")
                    and [f.strip() for f in lines[i].split(",")[2:4]] == ["1", str(day)])
    tail_at = next(i for i in range(split_at, len(lines))
                   if not lines[i].split(",", 1)[0].isdigit())
    first = lines[run_at:split_at]
    second = [lines[run_at].replace("1,RUN,", "1,RP2,", 1)] + lines[split_at:tail_at]
    if reverse:
        first, second = [second[0].replace("1,RP2,", "1,RUN,", 1)] + second[1:], \
            [first[0].replace("1,RUN,", "1,RP2,", 1)] + first[1:]
    with open(target, "w", encoding="latin-1") as handle:
        handle.writelines(lines[:run_at] + first + second + lines[tail_at:])


def test_dois_runperiod_saem_com_as_datas_de_cada_um(tmp_path, real):
    """Cada RunPeriod do IDF é um ambiente do ESO e leva as próprias datas (#36)."""
    run = _copy_run(tmp_path, {"eplusout.eso", "modelo.idf"})
    _eso_split_run(run / "eplusout.eso", run / "eplusout.eso", day=7)
    assert list(_eso_environments(run / "eplusout.eso")) == [
        "CAMAQUA_INVERNO", "CAMAQUA_VERAO", "RUN", "RP2"]
    periods = [(pandas.Timestamp("2015-01-05"), pandas.Timestamp("2015-01-07")),
               (pandas.Timestamp("2015-01-07"), pandas.Timestamp("2015-01-09"))]

    frames = summary_rooms_results_from_eso(str(run), [ROOM], timesteps_per_hour=6,
                                            periods=periods)

    pandas.testing.assert_frame_equal(frames[ROOM].reset_index(drop=True), real,
                                      check_dtype=False)


def test_runperiod_fora_de_ordem_cronologica(tmp_path, real):
    """IDF com 7-8/1 antes de 5-6/1: datas e dados seguem a ordem do arquivo."""
    run = _copy_run(tmp_path, {"eplusout.eso", "modelo.idf"})
    _eso_split_run(run / "eplusout.eso", run / "eplusout.eso", day=7, reverse=True)
    periods = [(pandas.Timestamp("2015-01-07"), pandas.Timestamp("2015-01-09")),
               (pandas.Timestamp("2015-01-05"), pandas.Timestamp("2015-01-07"))]

    frame = summary_rooms_results_from_eso(str(run), [ROOM], timesteps_per_hour=6,
                                           periods=periods)[ROOM].reset_index(drop=True)

    half = len(real) // 2
    expected = pandas.concat([real.iloc[half:], real.iloc[:half]], ignore_index=True)
    pandas.testing.assert_frame_equal(frame, expected, check_dtype=False)


def test_runperiod_que_nao_bate_com_o_eso_e_recusado(tmp_path):
    run = _copy_run(tmp_path, {"eplusout.eso", "modelo.idf"})
    _eso_split_run(run / "eplusout.eso", run / "eplusout.eso", day=7)
    periods = [(pandas.Timestamp("2015-01-05"), pandas.Timestamp("2015-01-07")),
               (pandas.Timestamp("2015-01-07"), pandas.Timestamp("2015-01-10"))]

    with pytest.raises(ValueError, match="RP2"):
        summary_rooms_results_from_eso(str(run), [ROOM], timesteps_per_hour=6, periods=periods)
    # RunPeriod a mais do que o ESO traz: o primeiro esperado cai num design day.
    with pytest.raises(ValueError, match="CAMAQUA_VERAO"):
        summary_rooms_results_from_eso(str(run), [ROOM], timesteps_per_hour=6,
                                       periods=[periods[0]] * 3)


def test_recompute_do_eso_real_reproduz_a_execucao(tmp_path, real):
    """O caminho que `test_compare` cobre com `"dummy eso"` e extrator falso."""
    run = _copy_run(tmp_path, {"eplusout.eso", "modelo.idf", "configs.json"})

    assert recompute_run(str(run)) == (str(run), None)

    extracted = pandas.read_excel(run / f"{ROOM}.xlsx")
    pandas.testing.assert_frame_equal(extracted, real, check_dtype=False)
    stats = pandas.read_excel(run / "ESTATISTICAS.xlsx")
    expected = pandas.read_excel(FIXTURE / "ESTATISTICAS.xlsx")
    pandas.testing.assert_frame_equal(stats, expected, check_dtype=False)


def test_datas_e_passo_da_planilha(real):
    start, _ = map(pandas.Timestamp, MANIFEST["run_period"].split(" a "))
    dates = real["Date/Time"]
    # Primeira linha é o fim do primeiro timestep; a última, a meia-noite seguinte.
    assert dates.iloc[0] == start + pandas.Timedelta(minutes=10)
    assert dates.iloc[-1] == pandas.Timestamp("2015-01-09")
    assert (dates.diff().dropna() == pandas.Timedelta(minutes=10)).all()
    # A planilha real não tem linhas NaN: as de `_room_dataframe(nan_rows=...)`
    # imitam planilhas de execuções interrompidas, não a saída normal.
    assert not real.isna().any().any()


def test_colunas_dos_stubs_existem_na_planilha_real(real):
    from tests.test_stats import ROOM as STUB_ROOM, _room_dataframe

    assert STUB_ROOM == ROOM
    stub = _room_dataframe()
    assert [c for c in stub.columns if c not in real.columns] == []
    assert [alias for alias in series.COLUMNS
            if series.column(alias, ROOM) not in real.columns] == []


def test_unidades_e_sinais_que_os_stubs_supoem(real):
    def col(alias):
        return real[series.column(alias, ROOM)]

    for alias in SCHEDULES:
        assert set(col(alias).unique()) <= {0, 1}, alias
    for alias in ENERGIES:
        assert (col(alias) >= 0).all(), alias  # inclusive a perda pelas janelas
    # Energia em J por timestep: a maior linha cabe na potência das serpentinas.
    coil = col("serpentina_resfriamento_w").max()
    assert col("resfriamento").max() == pytest.approx(coil * 600, rel=0.5)
    # Ocupação é o número de pessoas, não 0/1.
    assert col("ocupacao").max() > 1
    # Convenção do EnergyPlus: demanda positiva pede aquecimento, negativa resfriamento.
    assert (col("demanda_aquecimento_w") <= col("demanda_resfriamento_w")).all()
    # Todo valor do MOTIVO_ decodifica em bits conhecidos.
    for value in col("motivo").unique():
        assert int(value) == sum(motivos.Motivo[name] for name in motivos.decode(value))


# (relatório, tabela): colunas que `assistant/tools.py` lê do eplustbl.csv.
TABLES = {
    ("Input Verification and Results Summary", "Zone Summary"):
        ["Area [m2]", "Volume [m3]", "People [m2 per person]"],
    ("Envelope Summary", "Opaque Exterior"): ["Gross Area [m2]", "Tilt [deg]", "Cardinal Direction"],
    ("Envelope Summary", "Exterior Fenestration"):
        ["Glass Area [m2]", "Parent Surface", "Cardinal Direction"],
    ("Envelope Summary", "Exterior Door"): [],
    ("Equipment Summary", "Heating Coils"): ["Type", "Nominal Total Capacity [W]"],
    ("Equipment Summary", "Cooling Coils"): ["Nominal Total Capacity [W]"],
    ("Equipment Summary", "DX Heating Coils"): [],
    ("Equipment Summary", "Fans"): [],
    ("HVAC Sizing Summary", "Zone Sensible Heating"): [],
    ("HVAC Sizing Summary", "Zone Sensible Cooling"): [],
    ("System Summary", "Economizer"): [],
    ("System Summary", "Time Setpoint Not Met"): [],
    ("Sensible Heat Gain Summary", "Annual Building Sensible Heat Gain Components"):
        ["People Sensible Heat Addition [kWh]", "Window Heat Removal [kWh]"],
    ("Sensible Heat Gain Summary", "Peak Heating Sensible Heat Gain Components"): [],
    ("Sensible Heat Gain Summary", "Peak Cooling Sensible Heat Gain Components"): [],
}


@pytest.fixture(scope="module")
def tables(tmp_path_factory):
    return tabular.read_tables(str(_copy_run(tmp_path_factory.mktemp("tbl"), {"eplustbl.csv"})))


@pytest.mark.parametrize("key", list(TABLES), ids=lambda key: key[1])
def test_eplustbl_real_tem_o_que_o_assistente_le(tables, key):
    rows = tabular.table(tables, *key)
    assert rows, key
    assert [c for c in TABLES[key] if c not in rows[0]] == []


def test_stub_do_eplustbl_tem_a_forma_do_real(tables, tmp_path):
    pytest.importorskip("google.genai")  # test_assistant pula sem ele
    from tests.test_assistant import EPLUSTBL

    (tmp_path / tabular.FILE_NAME).write_text(EPLUSTBL, encoding="latin-1")
    stub = tabular.read_tables(str(tmp_path))
    for key, rows in stub.items():
        assert key in tables, key
        assert set(rows[0]) <= set(tables[key][0]), key


def test_ferramentas_do_assistente_sobre_a_execucao_real(tmp_path):
    from confortimetro.assistant.tools import Toolbox

    _copy_run(tmp_path)
    tools = Toolbox(str(tmp_path))

    zone = tools.call("inspecionar_zona", {"execucao": "run", "zona": ROOM})
    assert zone["zona_resumo"]["pe_direito_m"] > 2
    assert zone["superficies_externas"] and zone["wwr_por_direcao"]

    hvac = tools.call("inspecionar_hvac", {"execucao": "run", "zona": ROOM})
    assert hvac["desempenho"]["aquecimento"]["capacidade_nominal_w"] > 0

    balance = tools.call("balanco_termico", {"execucao": "run", "zona": ROOM})
    assert "serie" in balance and "relatorio_anual" in balance
