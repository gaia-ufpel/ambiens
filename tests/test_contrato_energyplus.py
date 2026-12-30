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
from confortimetro.results.excel import WARMUP_DAYS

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


def test_descarte_inicial_sao_os_design_days_do_eso(tmp_path):
    """`WARMUP_DAYS` descarta as linhas dos SizingPeriod:DesignDay, não do RunPeriod.

    O FAURB tem dois design days (inverno e verão) de um dia cada; é isso que
    faz o descarte fixo de dois dias acertar. Modelo com outro número de design
    days não alinha: a extração falha pela contagem de linhas.
    """
    run = _copy_run(tmp_path, {"eplusout.eso", "modelo.idf"})
    environments = _eso_environments(run / "eplusout.eso")
    steps = read_timesteps_per_hour(str(run / "modelo.idf"))
    run_period = environments.pop("RUN")

    assert sum(environments.values()) == WARMUP_DAYS * 24 * steps
    start, end = read_run_period(str(run / "modelo.idf"))
    assert run_period == (end - start) / pandas.Timedelta(minutes=60 // steps)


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
