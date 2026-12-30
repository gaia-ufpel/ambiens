"""Listagem e comparação de execuções já simuladas."""

import json
import time

import pytest

from confortimetro.results.compare import (
    compare_runs,
    list_runs,
    needs_recompute,
    recompute_run,
)
from confortimetro.results import compare
from tests.test_stats import ROOM, _room_dataframe


def _make_run(outputs, name, module_type, heating_kwh=10.0):
    run_path = outputs / name
    run_path.mkdir()
    (run_path / 'configs.json').write_text(json.dumps({
        'rooms': [ROOM], 'module_type': module_type,
        '_idf_path': '/tmp/modelo/FAURB.idf', 'epw_path': '/tmp/clima/Camaqua.epw',
        '_met': 1.2, 'wme': 0.0,
    }), encoding='utf-8')
    df = _room_dataframe()
    for heating in (f"{ROOM} PTHP:Zone Packaged Terminal Heat Pump Electricity Energy",
                    f"{ROOM} PTHP HEATING COIL:Heating Coil Electricity Energy",
                    f"{ROOM} PTHP SUPP HEATING COIL:Heating Coil Electricity Energy"):
        df[heating] = df[heating] * (heating_kwh / 10.0)
    df.to_excel(run_path / f"{ROOM}.xlsx", index=False)
    return run_path


def test_lista_execucoes_com_status(tmp_path):
    _make_run(tmp_path, 'COM_JANELA', 'COMPLETE')
    vazia = tmp_path / 'SEM_CONFIG'
    vazia.mkdir()

    runs = list_runs(str(tmp_path))

    assert [run['run'] for run in runs] == ['COM_JANELA']  # sem configs.json não é execução
    assert runs[0]['status'] == 'sem estatísticas'
    assert runs[0]['module_type'] == 'COMPLETE'
    assert runs[0]['idf'] == 'FAURB.idf' and runs[0]['epw'] == 'Camaqua.epw'
    assert runs[0]['rooms_disponiveis'] == [ROOM]


def test_recompute_marca_execucao_como_pronta(tmp_path):
    run_path = _make_run(tmp_path, 'COM_JANELA', 'COMPLETE')

    assert needs_recompute(str(run_path))
    assert recompute_run(str(run_path)) == (str(run_path), None)
    assert not needs_recompute(str(run_path))
    assert list_runs(str(tmp_path))[0]['status'] == 'pronta'


def test_compara_duas_execucoes(tmp_path):
    janela = _make_run(tmp_path, 'COM_JANELA', 'COMPLETE', heating_kwh=10.0)
    fechada = _make_run(tmp_path, 'JANELA_FECHADA', 'CLOSED_WINDOW', heating_kwh=4.0)
    for run_path in (janela, fechada):
        recompute_run(str(run_path))

    df = compare_runs([str(janela), str(fechada)], room=ROOM)

    assert list(df['Execução']) == ['COM_JANELA', 'JANELA_FECHADA']
    assert list(df['module_type']) == ['COMPLETE', 'CLOSED_WINDOW']
    assert df['Energia total (kWh)'].tolist() == pytest.approx([10.0, 4.0])


def test_marca_execucoes_de_periodos_diferentes(tmp_path):
    from confortimetro.results.compare import mismatched_periods
    from tests.test_stats import _room_dataframe

    anual = _make_run(tmp_path, 'ANUAL', 'COMPLETE')
    curta = _make_run(tmp_path, 'CURTA', 'COMPLETE')
    # A execução curta cobre metade dos timesteps: comparar totais não faz sentido.
    _room_dataframe(rows=5, nan_rows=0).to_excel(curta / f"{ROOM}.xlsx", index=False)
    for run_path in (anual, curta):
        recompute_run(str(run_path))

    df = compare_runs([str(anual), str(curta)], room=ROOM)

    assert df['Timesteps simulados'].tolist() == [10, 5]
    assert mismatched_periods(df) == ['CURTA']


def test_compara_ignora_execucao_sem_estatisticas(tmp_path):
    pronta = _make_run(tmp_path, 'PRONTA', 'COMPLETE')
    crua = _make_run(tmp_path, 'CRUA', 'COMPLETE')
    recompute_run(str(pronta))

    df = compare_runs([str(pronta), str(crua)], room=ROOM)

    assert list(df['Execução']) == ['PRONTA']


def test_execucao_antiga_com_parameters_txt_aparece(tmp_path):
    """Antes do configs.json a execução só tinha parameters.txt."""
    from confortimetro.results.compare import list_runs

    run_path = tmp_path / "FAURB_50_1"
    run_path.mkdir()
    (run_path / "parameters.txt").write_text("pmv_upperbound=0.5\nmet=1.2\n")

    runs = list_runs(str(tmp_path))
    assert [run['run'] for run in runs] == ["FAURB_50_1"]
    assert runs[0]['config']['met'] == "1.2"


def test_recompute_sem_planilhas_e_sem_eso(tmp_path):
    run_path = tmp_path / "SEM_NADA"
    run_path.mkdir()
    (run_path / 'configs.json').write_text(json.dumps({'rooms': [ROOM]}), encoding='utf-8')
    assert recompute_run(str(run_path)) == (
        str(run_path), 'sem planilhas por zona nem arquivo eplusout.eso')


def test_recompute_extrai_de_eplusout_eso(tmp_path, monkeypatch):
    import os
    run_path = tmp_path / "COM_ESO"
    run_path.mkdir()
    idf_path = tmp_path / "modelo.idf"
    idf_path.write_text("RunPeriod,\n  Anual, 1, 1, 2015, 1, 2, 2015;\nTimestep, 6;\n")
    (run_path / 'configs.json').write_text(json.dumps({
        'rooms': [ROOM],
        '_idf_path': str(idf_path),
    }), encoding='utf-8')
    (run_path / 'eplusout.eso').write_text("dummy eso")

    called_with = []

    def mock_extract(output_path, rooms, timesteps_per_hour=6, periods=None):
        called_with.append((output_path, rooms, timesteps_per_hour, periods))
        for room in rooms:
            _room_dataframe().to_excel(os.path.join(output_path, f"{room}.xlsx"), index=False)

    import confortimetro.results.excel
    monkeypatch.setattr(confortimetro.results.excel, 'summary_rooms_results_from_eso', mock_extract)

    assert recompute_run(str(run_path)) == (str(run_path), None)
    assert len(called_with) == 1
    assert called_with[0][0] == str(run_path)
    assert called_with[0][1] == [ROOM]
    assert (run_path / f"{ROOM}.xlsx").exists()
    assert (run_path / 'ESTATISTICAS.xlsx').exists()
    assert not needs_recompute(str(run_path))


def test_ignora_arquivo_de_bloqueio_do_excel(tmp_path):
    """No Windows, uma planilha aberta no Excel deixa um `~$NOME.xlsx` ao lado."""
    run_path = _make_run(tmp_path, 'COM_JANELA', 'COMPLETE')
    (run_path / 'configs.json').unlink()
    (run_path / 'parameters.txt').write_text('module_type=COMPLETE\n', encoding='utf-8')
    (run_path / f'~${ROOM}.xlsx').write_bytes(b'\x00' * 64)

    assert recompute_run(str(run_path)) == (str(run_path), None)


def test_recompute_recupera_planilha_corrompida_se_eso_existe(tmp_path, monkeypatch):
    """Se a planilha da sala existir mas estiver corrompida (BadZipFile/incompleta) e houver .eso, reextrai."""
    import os
    run_path = tmp_path / "CORROMPIDA_COM_ESO"
    run_path.mkdir()
    idf_path = tmp_path / "modelo.idf"
    idf_path.write_text("RunPeriod,\n  Anual, 1, 1, 2015, 1, 2, 2015;\nTimestep, 6;\n")
    (run_path / 'configs.json').write_text(json.dumps({
        'rooms': [ROOM],
        '_idf_path': str(idf_path),
    }), encoding='utf-8')
    (run_path / 'eplusout.eso').write_text("dummy eso")
    # Escreve arquivo truncado/corrompido (não é zip)
    (run_path / f"{ROOM}.xlsx").write_bytes(b"PK\x03\x04corrupted file content truncated")

    called_with = []

    def mock_extract(output_path, rooms, timesteps_per_hour=6, periods=None):
        called_with.append((output_path, rooms, timesteps_per_hour, periods))
        for room in rooms:
            _room_dataframe().to_excel(os.path.join(output_path, f"{room}.xlsx"), index=False)

    import confortimetro.results.excel
    monkeypatch.setattr(confortimetro.results.excel, 'summary_rooms_results_from_eso', mock_extract)

    assert recompute_run(str(run_path)) == (str(run_path), None)
    assert len(called_with) == 1
    assert called_with[0][1] == [ROOM]
    assert (run_path / 'ESTATISTICAS.xlsx').exists()



def test_export_runs_zip_keeps_one_folder_per_run_without_cache(tmp_path):
    import zipfile

    from confortimetro.results.compare import export_runs_zip

    outputs = tmp_path / 'outputs'
    outputs.mkdir()
    run_a = _make_run(outputs, 'run_a', 'complete')
    run_b = _make_run(outputs, 'run_b', 'without_fan')
    (run_a / '.series_cache').mkdir()
    (run_a / '.series_cache' / 'x.pkl').write_bytes(b'cache')
    (run_b / 'eplusout.err').write_text('ok', encoding='utf-8')

    zip_path = tmp_path / 'resultados.zip'
    export_runs_zip([str(run_a), str(run_b)], str(zip_path))

    names = set(zipfile.ZipFile(zip_path).namelist())
    assert f'run_a/{ROOM}.xlsx' in names
    assert 'run_b/configs.json' in names
    assert 'run_b/eplusout.err' in names
    assert not any('.series_cache' in name for name in names)


def _hang(path):
    time.sleep(3600)


def test_recompute_runs_nao_fica_preso_em_worker_travado(monkeypatch):
    # Worker travado deixava a lista em "Regerando…" para sempre.
    monkeypatch.setattr(compare, "recompute_run", _hang)
    seen = []
    start = time.monotonic()
    errors = compare.recompute_runs(["a", "b"], stall_timeout=2,
                                    on_result=lambda path, error: seen.append(path))
    assert time.monotonic() - start < 30
    assert set(errors) == {"a", "b"} and all("sem resposta" in e for e in errors.values())
    assert sorted(seen) == ["a", "b"]
