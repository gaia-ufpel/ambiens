"""Exportação dos resultados do EnergyPlus (.eso/.csv) para planilhas."""

import os
from time import perf_counter
from concurrent.futures import ThreadPoolExecutor

import esoreader
import pandas
from confortimetro.results.writer import write_frames



def environment_counts(eso_path: str, variable_id: int) -> list:
    """`[(ambiente, valores de variable_id)]` na ordem em que o ESO os grava.

    Cada ambiente simulado abre com um registro `1,<nome>,...`: primeiro os
    de dimensionamento (`SizingPeriod:DesignDay`, com `Run Simulation for
    Sizing Periods`), depois cada `RunPeriod`, na ordem do IDF. O aquecimento
    não é gravado. Contar valores da própria variável, e não carimbos de tempo,
    vale para qualquer frequência de relatório.
    """
    prefix = f"{variable_id},"
    counts = []
    with open(eso_path, encoding="latin-1") as handle:
        for line in handle:
            if line.startswith("End of Data Dictionary"):
                break
        for line in handle:
            if line.startswith("1,"):
                counts.append([line.split(",")[1].strip(), 0])
            elif line.startswith(prefix) and counts:
                counts[-1][1] += 1
            elif line.startswith("End of Data"):
                break
    return [tuple(item) for item in counts]


def run_period_offset(eso_path: str, variable_id: int, run_periods: int = 1) -> int:
    """Quantos valores de `variable_id` o ESO grava antes dos `run_periods`
    últimos ambientes — os RunPeriod."""
    counts = environment_counts(eso_path, variable_id)
    return sum(count for _, count in counts[:max(len(counts) - run_periods, 0)])


ELECTRICITY_TOTAL = "Energia elétrica total"
ELECTRICITY_AC = "Energia elétrica AC"
ELECTRICITY_FAN = "Energia elétrica ventilador"
ELECTRICITY_OTHER = "Energia elétrica outros equipamentos"
ELECTRICITY_LIGHTS = "Energia elétrica iluminação"


def _period_dates(periods, minutes):
    """Carimbos de cada RunPeriod: do fim do primeiro timestep à meia-noite final."""
    step = pandas.Timedelta(minutes=minutes)
    return [pandas.date_range(pandas.to_datetime(start) + step, end, freq=f"{minutes}min")
            for start, end in periods]


def _match_room(var, rooms):
    # Ordenar por tamanho decrescente para que 'SEC_LINSE' case antes de 'LINSE'
    sorted_rooms = sorted(rooms, key=len, reverse=True)
    key, name = var[1], var[2]
    for r in sorted_rooms:
        if key:
            if (key == r or 
                key.startswith(f"{r} ") or 
                key.endswith(f"_{r}") or 
                f"_{r}_" in key or 
                f"_{r} " in key):
                return r
        elif name:
            if (name.endswith(f":{r}") or 
                name.endswith(f"_{r}") or 
                name.endswith(f" {r}") or 
                f":{r}:" in name or 
                f"_{r}_" in name or 
                f" {r} " in name):
                return r
    return None


def _add_electricity_columns(df, room):
    """Acrescenta o consumo elétrico por timestep, em J, de uma zona.

    Os totais ``Zone`` são calculados pelo EnergyPlus depois de expandir
    ZoneLists, portanto não dependem do nome de cada equipamento. A energia da
    PTHP é somada uma única vez; as serpentinas individuais não entram para não
    duplicar o consumo do ar-condicionado.
    """
    ac = f"{room} PTHP:Zone Packaged Terminal Heat Pump Electricity Energy"
    fan = f"VENTILADOR_{room}:Electric Equipment Electricity Energy"
    equipment = f"{room}:Zone Electric Equipment Electricity Energy"
    lights = f"{room}:Zone Lights Electricity Energy"
    required = (ac, equipment, lights)
    if not all(name in df for name in required):
        return

    fan_values = df[fan] if fan in df else 0.0
    df[ELECTRICITY_AC] = df[ac]
    df[ELECTRICITY_FAN] = fan_values
    df[ELECTRICITY_OTHER] = (df[equipment] - fan_values).clip(lower=0)
    df[ELECTRICITY_LIGHTS] = df[lights]
    df[ELECTRICITY_TOTAL] = df[ac] + df[equipment] + df[lights]


def summary_rooms_results_from_eso(output_path:str, rooms:list[str], timesteps_per_hour:int=6, start_date='2015-01-01', end_date='2016-1-1 T00:00', on_timing=None, periods=None) -> dict[str, pandas.DataFrame]:
    """
    Resumo dos resultados de cada sala em um arquivo .xlsx a partir de um arquivo .eso

    `periods` lista os RunPeriod do IDF simulado, `[(início, fim exclusivo)]`
    na ordem do arquivo (`read_run_periods`); a `Simulation` e o recompute os
    leem do próprio IDF. Sem ele, um RunPeriod só, de `start_date` a
    `end_date` — os padrões existem para quem chama a função à mão sobre uma
    execução antiga. Cada RunPeriod é um ambiente do ESO e sai com as próprias
    datas; os trechos ficam em sequência na planilha.
    """
    extraction_started = perf_counter()
    minutes = 60 // timesteps_per_hour
    if not periods:
        periods = [(start_date, end_date)]
    period_dates = _period_dates(periods, minutes)
    dates = pandas.Series(period_dates[0].append(period_dates[1:]) if len(period_dates) > 1
                          else period_dates[0])
    eso_path = os.path.join(output_path, "eplusout.eso")
    eso = esoreader.read_from_path(eso_path)
    variables = eso.find_variable("")

    outdoor_vars = eso.find_variable("Site Outdoor Air Drybulb Temperature")
    if not outdoor_vars:
        raise ValueError(
            "Variável 'Site Outdoor Air Drybulb Temperature' não encontrada no eplusout.eso; "
            "confira as Output:Variable do IDF"
        )
    outdoor_id = eso.dd.index[outdoor_vars[0]]
    # Todas as variáveis lidas aqui são de TimeStep: a contagem da temperatura
    # externa por ambiente vale para as da zona.
    counts = environment_counts(eso_path, outdoor_id)
    if len(counts) < len(periods):
        raise ValueError(
            f"O IDF tem {len(periods)} RunPeriod, mas o eplusout.eso só traz "
            f"{len(counts)} ambiente(s) simulado(s). Simulação truncada?")
    run_counts = counts[len(counts) - len(periods):]
    for (name, count), (start, end), stamps in zip(run_counts, periods, period_dates):
        if count != len(stamps):
            raise ValueError(
                f"O ambiente {name} do eplusout.eso tem {count} timesteps, mas o "
                f"RunPeriod de {pandas.to_datetime(start):%d/%m/%Y} a "
                f"{pandas.to_datetime(end) - pandas.Timedelta(days=1):%d/%m/%Y} tem "
                f"{len(stamps)} (timesteps_per_hour={timesteps_per_hour}). Simulação "
                "truncada ou IDF com outro RunPeriod/timestep.")
    skipped_rows = sum(count for _, count in counts[:len(counts) - len(periods)])
    outdoor_data = eso.data[outdoor_id][skipped_rows:]

    room_vars = {room: [] for room in rooms}
    for variable in variables:
        matched_room = _match_room(variable, rooms)
        if matched_room:
            room_vars[matched_room].append(variable)

    frames = {}
    for room in rooms:
        room_cols = {
            "Date/Time": dates,
            "Site Outdoor Air Drybulb Temperature": outdoor_data,
        }
        for variable in room_vars[room]:
            col_name = f"{variable[1]}:{variable[2]}" if variable[1] else variable[2]
            room_cols[col_name] = eso.data[eso.dd.index[variable]][skipped_rows:]

        if len(room_cols) <= 2:
            raise ValueError(
                f"Nenhuma variável da sala {room} encontrada no eplusout.eso; "
                "confira o nome da zona em rooms e as Output:Variable do IDF"
            )

        if len(outdoor_data) != len(dates):
            raise ValueError(
                f"Resultados da sala {room} têm {len(outdoor_data)} linhas, mas o período "
                f"esperado tem {len(dates)} (timesteps_per_hour={timesteps_per_hour}, "
                f"{len(periods)} RunPeriod). Simulação truncada ou IDF com outro "
                "RunPeriod/timestep."
            )

        df = pandas.DataFrame(room_cols)

        _add_electricity_columns(df, room)

        if len(df.columns) <= 2:
            raise ValueError(
                f"Nenhuma variável da sala {room} encontrada no eplusout.eso; "
                "confira o nome da zona em rooms e as Output:Variable do IDF"
            )

        if len(df) != len(dates):
            raise ValueError(
                f"Resultados da sala {room} têm {len(df)} linhas, mas o período "
                f"esperado tem {len(dates)} (timesteps_per_hour={timesteps_per_hour}, "
                f"{len(periods)} RunPeriod). Simulação truncada ou IDF com outro "
                "RunPeriod/timestep."
            )

        frames[room] = df

    if on_timing:
        on_timing("Leitura ESO e montagem das séries", perf_counter() - extraction_started)

    writing_started = perf_counter()
    # ThreadPoolExecutor em vez de Thread crua: com Thread, uma exceção no
    # to_excel só era impressa e o join passava, deixando o xlsx faltando.
    futures = []
    with ThreadPoolExecutor(max_workers=len(frames) or 1) as pool:
        futures = [
            pool.submit(write_frames, os.path.join(output_path, f"{room}.xlsx"), [("Série temporal", df)])
            for room, df in frames.items()
        ]
    for future in futures:
        future.result()

    if on_timing:
        on_timing("Excel por sala", perf_counter() - writing_started)

    return frames
