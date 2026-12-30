"""
Processador para arquivos IDF do EnergyPlus.

Este módulo é responsável por todas as modificações e manipulações
de arquivos IDF necessárias para as simulações.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, List
import logging

from confortimetro.config import SimulationConfig
from confortimetro.module_type import ModuleType

if TYPE_CHECKING:
    from eppy.modeleditor import IDF


def read_zone_names(idf_path: str) -> List[str]:
    """Nomes das zonas declaradas no IDF, na ordem em que aparecem.

    Lê o texto direto em vez de usar o eppy: a GUI só quer preencher uma lista
    e carregar pelo eppy exige o IDD do EnergyPlus e alguns segundos.
    """
    try:
        with open(idf_path, "r", encoding="latin-1") as handle:
            text = handle.read()
    except OSError:
        return []

    names, tokens = [], []
    for line in text.splitlines():
        line = line.split("!")[0].strip()
        if not line:
            continue
        for token in line.replace(";", ",").split(","):
            token = token.strip()
            if token:
                tokens.append(token)
        # Um objeto Zone é "Zone" seguido do nome; ZoneHVAC:* e afins não
        # entram porque a comparação é exata.
        while len(tokens) >= 2:
            if tokens[0].lower() == "zone" and tokens[1] not in names:
                names.append(tokens[1])
            tokens.pop(0)
        if line.endswith(";"):
            tokens.clear()
    return names


def _iter_objects(text: str):
    """`(tipo, campos, primeira linha, última linha)` de cada objeto do IDF."""
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        head = lines[index].split("!")[0].strip()
        if not head:
            index += 1
            continue

        # O tipo é o primeiro token do objeto; o resto segue até o ';'.
        object_type = head.split(",")[0].split(";")[0].strip()
        start = index
        chunk = ""
        while index < len(lines):
            piece = lines[index].split("!")[0]
            chunk += piece
            if ";" in piece:
                break
            index += 1
        end = index
        index += 1

        fields = [field.strip() for field in chunk.split(";")[0].split(",")]
        yield object_type, fields[1:], start, end


def _parse_objects(text: str, object_type: str) -> List[tuple]:
    """Objetos de um tipo como `(campos, primeira_linha, última_linha)`.

    Lê o texto do IDF em vez de usar o eppy: carregar pelo eppy exige o IDD do
    EnergyPlus e alguns segundos, e a interface só quer alguns campos. Campos
    vazios são preservados — a posição de cada um é o que dá sentido a eles.
    """
    return [(fields, start, end)
            for name, fields, start, end in _iter_objects(text)
            if name.lower() == object_type.lower()]


def _read_text(idf_path: str) -> str:
    """Texto do IDF, ou string vazia se o arquivo não puder ser lido."""
    try:
        with open(idf_path, "r", encoding="latin-1") as handle:
            return handle.read()
    except OSError:
        return ""


# Equipamento que cada módulo precisa ver ligado no IDF, por zona: o prefixo do
# schedule de controle e o nome que o usuário reconhece. O controlador escreve
# nesses schedules a cada timestep; se nenhum objeto do IDF os consome, a
# simulação roda inteira decidindo no vazio.
MODULE_REQUIRED_EQUIPMENT = {
    ModuleType.COMPLETE: (("JANELA", "janela"), ("VENT", "ventilador"),
                          ("AC", "ar-condicionado")),
    ModuleType.CLOSED_WINDOW: (("VENT", "ventilador"), ("AC", "ar-condicionado")),
    ModuleType.WITHOUT_FAN: (("JANELA", "janela"), ("AC", "ar-condicionado")),
    ModuleType.FIXED_AC_WITHOUT_FAN: (("JANELA", "janela"),
                                      ("AC", "ar-condicionado")),
}


def _referenced_names(text: str) -> dict:
    """Quantas vezes cada nome aparece como campo do IDF, em maiúsculas.

    A declaração `Schedule:Constant` conta como uma ocorrência; quem é usado
    por algum objeto aparece pelo menos duas vezes.
    """
    counts = {}
    for line in text.splitlines():
        line = line.split("!")[0]
        for token in line.replace(";", ",").split(","):
            token = token.strip().upper()
            if token:
                counts[token] = counts.get(token, 0) + 1
    return counts


def missing_equipment(idf_path: str, rooms: List[str],
                      module_type: ModuleType) -> List[tuple]:
    """`(zona, prefixo, nome do equipamento)` para cada falta do módulo.

    Um schedule de controle só está ligado a algo se algum outro objeto do IDF
    o referencia — o processamento cria o schedule que faltar, então a
    existência dele não prova nada.
    """
    text = _read_text(idf_path)
    counts = _referenced_names(text)
    # A declaração do próprio schedule não é uso: só conta quem o consome.
    declared = {fields[0].strip().upper()
                for _, fields, _, _ in _iter_objects(text) if fields}

    def used(name: str) -> bool:
        return counts.get(name, 0) > (1 if name in declared else 0)

    return [(room, prefix, label)
            for prefix, label in MODULE_REQUIRED_EQUIPMENT.get(module_type, ())
            for room in rooms
            if not used(f"{prefix}_{room.upper()}")]


def rooms_without_people(idf_path: str, rooms: List[str]) -> List[str]:
    """Mensagens para cada zona sem o objeto `People` `PEOPLE_<ZONA>`.

    O controlador lê a ocupação e o conforto adaptativo desse objeto; sem ele a
    simulação para no primeiro timestep e o EnergyPlus 9.4 cai (segfault) ao
    encerrar. Ao contrário do equipamento, não dá para copiar de outra zona.
    """
    names = {fields[0].strip().upper()
             for fields, _, _ in _parse_objects(_read_text(idf_path), "People")
             if fields}
    return [f"Zona '{room}' não tem ocupação: falta o objeto People "
            f"PEOPLE_{room.upper()} no IDF. Remova a zona da lista ou "
            "adicione o People no modelo."
            for room in rooms if f"PEOPLE_{room.upper()}" not in names]


def unwired_equipment(idf_path: str, rooms: List[str],
                      module_type: ModuleType) -> List[str]:
    """Mensagens prontas para o usuário sobre o equipamento que falta."""
    return [f"Zona '{room}' não tem {label}: nenhum objeto do IDF usa o "
            f"schedule {prefix}_{room.upper()}, exigido pelo módulo "
            f"{module_type}."
            for room, prefix, label in
            missing_equipment(idf_path, rooms, module_type)]


# Campos do `AirflowNetwork:MultiZone:Zone` que ligam a janela ao controlador
# (IDD 9.4): a zona, o modo de ventilação e o schedule de disponibilidade.
AFN_ZONE, AFN_CONTROL_MODE, AFN_VENTING_SCHEDULE = 0, 1, 8

# Tipos que o clone pode criar por tabela: controle e HVAC. O que ficar de
# fora (Zone, superfícies, People) tem de existir de verdade no modelo — copiar
# geometria a partir de outra zona não faria sentido.
CLONABLE_PREFIXES = ("schedule:", "hvactemplate:", "designspecification:",
                     "zonehvac:", "zonecontrol:", "thermostatsetpoint:",
                     "sizing:zone", "fan:", "coil:", "curve:")

# Vazões que não podem ser copiadas de outra zona — o tamanho é outro.
AUTOSIZE_ON_CLONE = {"hvactemplate:zone:pthp": (2, 3)}

# Objeto criado quando o IDF não tem nenhum ventilador para servir de molde:
# um equipamento elétrico de 27 W acionado pelo schedule do controlador.
DEFAULT_FAN_FIELDS = ["VENTILADOR_{room}", "{room}", "VENT_{room}",
                      "EquipmentLevel", "27", "", "", "", "", "",
                      "Ventilador"]


def _find_named_object(text: str, name: str):
    """`(tipo, campos)` do objeto cujo primeiro campo é `name`, ou `None`."""
    key = name.strip().upper()
    if not key:
        return None
    for object_type, fields, _, _ in _iter_objects(text):
        if fields and fields[0].strip().upper() == key:
            return object_type, fields
    return None


def _clone_for_room(text: str, object_type: str, fields: List[str],
                    template_room: str, room: str) -> List[tuple]:
    """Copia um objeto de uma zona para outra, junto com o que ele referencia.

    Todo campo que cita a zona-molde passa a citar a nova (`AC_RECEPCAO` vira
    `AC_SALA`, e com ele o thermostat e o DOAS da zona). Quando o nome que sai
    dessa troca não existe no IDF, o objeto original também é clonado — é o
    que traz o ar-condicionado inteiro, e não só o template da zona.
    """
    template_room, room = template_room.upper(), room.upper()
    # Fronteira à direita: a zona 'SALA' não pode virar 'ZONA' dentro de
    # 'SALA_AULA', que é o nome de outra zona.
    pattern = re.compile(rf"(?<![A-Z0-9]){re.escape(template_room)}"
                         r"(?![A-Z0-9_])")
    existing = {fields[0].strip().upper()
                for _, fields, _, _ in _iter_objects(text) if fields}
    created, pending = [], [(object_type, fields)]
    while pending:
        current_type, current_fields = pending.pop(0)
        new_fields = [pattern.sub(room, field.upper()) if field else field
                      for field in current_fields]
        for position in AUTOSIZE_ON_CLONE.get(current_type.lower(), ()):
            if position < len(new_fields):
                new_fields[position] = "autosize"
        created.append((current_type, new_fields))

        # Referência que a troca acabou de inventar precisa de um objeto.
        for old_field, new_field in zip(current_fields, new_fields):
            key = new_field.strip().upper()
            if old_field == new_field or key in existing:
                continue
            existing.add(key)
            source = _find_named_object(text, old_field)
            if source and source[0].lower().startswith(CLONABLE_PREFIXES):
                pending.append(source)
    return created


def _templates_for_prefix(text: str, prefix: str) -> List[tuple]:
    """Objetos de outras zonas que já usam esse equipamento.

    Cada item é `(tipo, campos, zona)` e serve de molde. Procura quem
    *referencia* um schedule `PREFIXO_<ZONA>` — a declaração
    `Schedule:Constant` do próprio schedule não conta.
    """
    templates = []
    for object_type, fields, _, _ in _iter_objects(text):
        if object_type.lower().startswith("schedule"):
            continue
        for position, field in enumerate(fields):
            value = field.strip().upper()
            if position and value.startswith(f"{prefix}_"):
                templates.append((object_type, fields, value[len(prefix) + 1:]))
                break
    return templates


def _clone_details(objects: List[tuple]) -> List[str]:
    """`Tipo: NOME` de cada objeto que a correção vai criar."""
    return [f"{object_type}: {fields[0]}" if fields else object_type
            for object_type, fields in objects]


def _template_choice_note(templates: List[tuple], chosen_room: str,
                          label: str) -> str:
    """Aviso quando o IDF tem mais de um sistema para servir de molde."""
    kinds = {object_type for object_type, _, _ in templates}
    rooms = [room for _, _, room in templates]
    if len(templates) < 2:
        return ""
    return (f"O IDF tem {len(templates)} {label}(s) ({', '.join(sorted(kinds))}) "
            f"nas zonas {', '.join(sorted(set(rooms)))}; a cópia usa o da zona "
            f"'{chosen_room}'.")


def plan_equipment_fixes(idf_path: str, rooms: List[str],
                         module_type: ModuleType, template_rooms: dict = None):
    """`(correções, pendências)` para o equipamento que falta em cada zona.

    Cada correção é um dicionário com a descrição para o usuário e o que
    `apply_equipment_fixes` precisa gravar. As pendências são as faltas que
    dependem de decisão de modelagem — janela sem abertura no
    `AirflowNetwork`, ar-condicionado num IDF que não tem nenhum para copiar.

    `template_rooms` escolhe de qual zona copiar cada equipamento
    (`{"AC": "RECEPCAO"}`); sem isso vale o primeiro molde encontrado. Cada
    correção leva em `templates` os moldes disponíveis — é o que a interface
    oferece no seletor.
    """
    template_rooms = {key.upper(): str(value).upper()
                      for key, value in (template_rooms or {}).items()}
    text = _read_text(idf_path)
    fixes, pending = [], []
    for room, prefix, label in missing_equipment(idf_path, rooms, module_type):
        schedule = f"{prefix}_{room.upper()}"

        if prefix == "JANELA":
            index = next((position for position, (fields, _, _) in enumerate(
                _parse_objects(text, "AirflowNetwork:MultiZone:Zone"))
                if fields[AFN_ZONE].strip().upper() == room.upper()), None)
            if index is None:
                pending.append(
                    f"Zona '{room}': sem janela no AirflowNetwork. Abrir uma "
                    "exige geometria (a abertura e a superfície), então precisa "
                    "ser feita no modelo.")
                continue
            changes = {AFN_VENTING_SCHEDULE: schedule,
                       AFN_CONTROL_MODE: "Constant"}
            fixes.append({
                "room": room, "label": label,
                "description": (f"Zona '{room}': liga a janela do "
                                f"AirflowNetwork ao schedule {schedule}."),
                "details": [f"AirflowNetwork:MultiZone:Zone: {room} "
                            f"(Venting Availability Schedule = {schedule})"],
                "note": "", "templates": [], "prefix": prefix,
                "updates": {("AirflowNetwork:MultiZone:Zone", index): changes},
                "objects": [],
            })
            continue

        templates = _templates_for_prefix(text, prefix)
        if not templates:
            if prefix == "VENT":
                fields = [part.format(room=room.upper())
                          for part in DEFAULT_FAN_FIELDS]
                fixes.append({
                    "room": room, "label": label,
                    "description": (f"Zona '{room}': cria o ventilador "
                                    f"VENTILADOR_{room.upper()} (27 W) "
                                    f"acionado por {schedule}."),
                    "details": [f"ElectricEquipment: VENTILADOR_{room.upper()}"],
                    "note": "", "templates": [], "prefix": prefix,
                    "updates": {},
                    "objects": [("ElectricEquipment", fields)],
                })
                continue
            pending.append(
                f"Zona '{room}': o IDF não tem nenhum {label} para servir de "
                "molde, então ele precisa ser modelado antes.")
            continue

        wanted = template_rooms.get(prefix)
        object_type, fields, template_room = next(
            (candidate for candidate in templates if candidate[2] == wanted),
            templates[0])
        objects = _clone_for_room(text, object_type, fields, template_room, room)
        fixes.append({
            "room": room, "label": label,
            "description": (f"Zona '{room}': copia o {label} "
                            f"{object_type} da zona '{template_room}' "
                            f"({len(objects)} objeto(s), vazões em autosize)."),
            # O IDF pode ter mais de um sistema; o usuário precisa ver qual foi
            # copiado e o que exatamente entra no modelo por causa disso.
            "details": _clone_details(objects),
            "note": _template_choice_note(templates, template_room, label),
            "templates": [(kind, source) for kind, _, source in templates],
            "prefix": prefix,
            "updates": {},
            "objects": objects,
        })
    return fixes, pending


def apply_equipment_fixes(src_path: str, dst_path: str, fixes: List[dict]) -> None:
    """Grava um IDF novo com o equipamento das correções escolhidas.

    O arquivo de origem não é tocado: os objetos novos vão para o fim da cópia,
    marcados com a data, e as ligações que já existiam são reescritas no lugar.
    """
    updates = {}
    for fix in fixes:
        updates.update(fix["updates"])
    write_idf_fields(src_path, dst_path, updates)

    lines = []
    for fix in fixes:
        for object_type, fields in fix["objects"]:
            lines.append("")
            lines.append(f"! {fix['description']}")
            if fix.get("note"):
                lines.append(f"! {fix['note']}")
            lines.extend(_serialize_object(object_type, fields))
    if not lines:
        return

    stamp = datetime.now().strftime("%d/%m/%Y %H:%M")
    with open(dst_path, "a", encoding="latin-1") as handle:
        handle.write(f"\n! Equipamento adicionado pelo Ambiens em "
                     f"{stamp}\n")
        handle.write("\n".join(lines) + "\n")


def _idf_objects(idf_path: str, object_type: str) -> List[List[str]]:
    """Campos de cada objeto de um tipo, lendo o texto do IDF."""
    return [fields for fields, _, _ in
            _parse_objects(_read_text(idf_path), object_type)]


# Posição de cada campo do objeto `People` que a interface edita (IDD 9.4).
PEOPLE_FIELDS = {
    "name": 0,
    "zone": 1,
    "schedule": 2,
    "method": 3,
    "people": 4,
    "people_per_area": 5,
    "area_per_person": 6,
}
PEOPLE_METHODS = ("People", "People/Area", "Area/Person")
# Qual campo cada método de cálculo usa.
PEOPLE_METHOD_FIELD = {
    "people": "people",
    "people/area": "people_per_area",
    "area/person": "area_per_person",
}


def read_people(idf_path: str) -> List[dict]:
    """Objetos `People` do IDF, na ordem em que aparecem.

    Cada item traz os campos de `PEOPLE_FIELDS` mais o `index` do objeto, que
    é o que `write_idf_fields` usa para endereçá-lo.
    """
    people = []
    for index, fields in enumerate(_idf_objects(idf_path, "People")):
        entry = {"index": index}
        for key, position in PEOPLE_FIELDS.items():
            entry[key] = fields[position] if position < len(fields) else ""
        people.append(entry)
    return people


def _serialize_object(object_type: str, fields: List[str]) -> List[str]:
    """Objeto IDF em linhas, uma por campo.

    Os comentários de campo do objeto reescrito se perdem — o resto do arquivo
    sai intacto, porque só as linhas dele são trocadas.
    """
    lines = [f"{object_type},"]
    for position, value in enumerate(fields):
        end = ";" if position == len(fields) - 1 else ","
        lines.append(f"    {value}{end}")
    return lines


def write_idf_fields(src_path: str, dst_path: str, updates: dict) -> None:
    """Copia o IDF trocando alguns campos.

    `updates` mapeia `(tipo, índice do objeto)` para `{posição: valor}`, como
    em `{("Timestep", 0): {0: "6"}}`. O arquivo de origem não é tocado.
    """
    text = _read_text(src_path)
    if not text:
        raise OSError(f"IDF ilegível: {src_path}")

    lines = text.splitlines()
    replacements = {}
    for (object_type, index), changes in updates.items():
        objects = _parse_objects(text, object_type)
        if index >= len(objects):
            raise IndexError(f"{object_type}[{index}] não existe em {src_path}")
        fields, start, end = objects[index]
        for position, value in changes.items():
            while len(fields) <= position:
                fields.append("")
            fields[position] = value
        replacements[start] = (end, _serialize_object(object_type, fields))

    output, index = [], 0
    while index < len(lines):
        if index in replacements:
            end, new_lines = replacements[index]
            output.extend(new_lines)
            index = end + 1
        else:
            output.append(lines[index])
            index += 1

    with open(dst_path, "w", encoding="latin-1") as handle:
        handle.write("\n".join(output) + "\n")


def read_timesteps_per_hour(idf_path: str, default: int = 6) -> int:
    """Valor do objeto `Timestep` do IDF."""
    objects = _idf_objects(idf_path, "Timestep")
    if not objects or not objects[0]:
        return default
    try:
        return int(float(objects[0][0]))
    except ValueError:
        return default


def _run_period_dates(fields, default_year):
    # Campos: nome, mês e dia iniciais, ano inicial, mês e dia finais, ano final.
    _, begin_month, begin_day, begin_year, end_month, end_day, end_year = fields[:7]
    begin_year = int(begin_year) if begin_year else default_year
    end_year = int(end_year) if end_year else begin_year
    start = datetime(begin_year, int(begin_month), int(begin_day))
    end = datetime(end_year, int(end_month), int(end_day)) + timedelta(days=1)
    return start, end


def read_run_periods(idf_path: str, default_year: int = 2015) -> list:
    """Cada `RunPeriod` do IDF, na ordem do arquivo, como `(início, fim)`.

    É a ordem em que o EnergyPlus os simula e grava no ESO. O fim é exclusivo
    — a meia-noite do dia seguinte —, que é como o pós-processamento numera os
    carimbos de tempo. Sem RunPeriod legível, o ano inteiro de `default_year`.
    """
    periods = []
    for fields in _idf_objects(idf_path, "RunPeriod"):
        if len(fields) < 7:
            continue
        try:
            periods.append(_run_period_dates(fields, default_year))
        except ValueError:
            continue
    return periods or [(datetime(default_year, 1, 1), datetime(default_year + 1, 1, 1))]


def read_run_period(idf_path: str, default_year: int = 2015):
    """Menor início e maior fim entre os `RunPeriod`, como `(datetime, datetime)`.

    Com um RunPeriod é ele mesmo. Com mais de um, o intervalo que os contém,
    só para mostrar: pode ter buracos, e quem precisa dos trechos (extração,
    contagem de dias) usa `read_run_periods`.
    """
    periods = read_run_periods(idf_path, default_year)
    return min(start for start, _ in periods), max(end for _, end in periods)


def run_period_days(idf_path: str) -> int:
    """Dias simulados somando todos os RunPeriod."""
    return sum((end - start).days for start, end in read_run_periods(idf_path))


#: Variáveis de saída que o Ambiens acrescenta ao IDF (as planilhas dependem delas).
OUTPUT_VARIABLES = [
    "People Occupant Count",
    "Site Outdoor Air Drybulb Temperature",
    "Zone Mean Radiante Temperature",
    "Zone Operative Temperature",
    "Zone Air Temperature",
    "Zone Air Relative Humidity",
    "Zone Thermal Comfort ASHRAE 55 Adaptative Model Temperature",
    "Zone Thermal Comfort Fanger Model PMV",
    "Zone Thermal Comfort Clothing Value",
    "Zone Air CO2 Concentration",
    "Schedule Value",
    "Zone Packaged Terminal Heat Pump Total Heating Energy",
    "Zone Packaged Terminal Heat Pump Total Cooling Energy",
    # Consumo elétrico: PTHP inteira, serpentinas separadas por
    # modo e o ventilador de teto (ElectricEquipment VENTILADOR_*).
    "Zone Packaged Terminal Heat Pump Electricity Energy",
    "Cooling Coil Electricity Energy",
    "Heating Coil Electricity Energy",
    "Electric Equipment Electricity Energy",
    # Totais por zona: incluem objetos aplicados por ZoneList e
    # permitem atribuir iluminação e cargas de tomada à sala certa.
    "Zone Electric Equipment Electricity Energy",
    "Zone Lights Electricity Energy",
    "Zone Infiltration Air Change Rate",
    # Diagnóstico do assistente: demanda × entrega do HVAC, setpoint
    # efetivo e balanço de calor do ar por timestep.
    "Zone Predicted Sensible Load to Heating Setpoint Heat Transfer Rate",
    "Zone Predicted Sensible Load to Cooling Setpoint Heat Transfer Rate",
    "Heating Coil Heating Rate",
    "Cooling Coil Total Cooling Rate",
    "Zone Thermostat Heating Setpoint Temperature",
    "Zone Thermostat Cooling Setpoint Temperature",
    "Zone Air Heat Balance Internal Convective Heat Gain Rate",
    "Zone Air Heat Balance Surface Convection Rate",
    "Zone Air Heat Balance Interzone Air Transfer Rate",
    "Zone Air Heat Balance Outdoor Air Transfer Rate",
    "Zone Air Heat Balance System Air Transfer Rate",
    "Zone Air Heat Balance System Convective Heat Gain Rate",
    "Zone Air Heat Balance Air Energy Storage Rate",
    "Zone Windows Total Heat Gain Energy",
    "Zone Windows Total Heat Loss Energy",
]


# Passos por hora que o EnergyPlus aceita: divisores de 60. Com outro valor
# ele arredonda em silêncio (7 vira 6) e o pós-processamento falha depois.
VALID_TIMESTEPS = (1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30, 60)


def parse_iso_date(text):
    """`aaaa-mm-dd` como `datetime`; vazio ou inválido devolve `None`."""
    try:
        return datetime.strptime(str(text), "%Y-%m-%d")
    except ValueError:
        return None


def check_input_file(path: str, kind: str):
    """Motivo pelo qual `path` não serve como IDF/EPW, ou `None` se serve.

    Só olha a extensão e, no IDF, se há um objeto reconhecível: um `.txt` ou
    um `.epw` no campo do IDF antes passava como "arquivo encontrado".
    """
    ext = ".idf" if kind == "idf" else ".epw"
    if not str(path).lower().endswith(ext):
        return f"Não é um arquivo {ext} (extensão {os.path.splitext(path)[1] or 'ausente'})"
    if kind == "idf" and os.path.isfile(path) and not re.search(
            r"^\s*(Version|Zone|Building)\s*,", _read_text(path),
            re.IGNORECASE | re.MULTILINE):
        return "O conteúdo não parece um IDF (sem objeto Version, Building ou Zone)"
    return None


def describe_changes(configs) -> List[str]:
    """O que o Ambiens grava no IDF da execução, em português para a tela.

    O arquivo original nunca é alterado: tudo vale só para a cópia simulada.
    """
    clo = IDFProcessor.CLO_SCHEDULE_NAME.format("<sala>")
    lines = [
        "Nome do RunPeriod: passa a ser o da pasta da execução.",
        f"Schedule {clo} começa em clo {configs.clo_min:g}; "
        "o controlador o ajusta a cada passo.",
        f"Metabolismo {configs.met:g} met ({configs.met_as_watts:.0f} W) e "
        f"Wme {configs.wme:g} W/m² nos schedules METABOLISMO e WORK_EF.",
        "Cada objeto People passa a usar esses schedules, o de velocidade do "
        "ar e o de vestimenta da zona.",
        f"Setpoints do ar-condicionado: resfriamento {configs.temp_ac_max:g} °C, "
        f"aquecimento {configs.temp_ac_min:g} °C (por sala"
        + (", fixos nos schedules existentes)." if configs.module_type
           == ModuleType.FIXED_AC_WITHOUT_FAN else ")."),
        "Novos schedules de controle por sala (janela, ventilador, AC, PMV...) "
        f"e +{len(OUTPUT_VARIABLES)} Output:Variable "
        "(mais 1 por sala, do DOAS) para as planilhas.",
    ]
    start = parse_iso_date(getattr(configs, "run_period_start", None))
    end = parse_iso_date(getattr(configs, "run_period_end", None))
    if start or end:
        lines.append("Período da simulação: "
                     f"{start.strftime('%d/%m/%Y') if start else 'do IDF'} a "
                     f"{end.strftime('%d/%m/%Y') if end else 'do IDF'} "
                     "(os outros RunPeriod do IDF, se houver, saem).")
    if getattr(configs, "timesteps_per_hour", None):
        lines.append(f"Passos por hora: {configs.timesteps_per_hour}.")
    return lines


class IDFProcessor:
    """Processador para modificar arquivos IDF do EnergyPlus."""
    
    # Constantes para nomes de schedules
    OUTDOOR_CO2_SCHEDULE_NAME = "Outdoor CO2 Schedule"
    PEOPLE_OBJECT_NAME = "PEOPLE_{}"
    JANELA_SCHEDULE_NAME = "JANELA_{}"
    VENT_SCHEDULE_NAME = "VENT_{}"
    VEL_SCHEDULE_NAME = "VEL_{}"
    AC_SCHEDULE_NAME = "AC_{}"
    DOAS_SCHEDULE_NAME = "DOAS_STATUS_{}"
    TEMP_COOL_AC_SCHEDULE_NAME = "TEMP_COOL_AC_{}"
    TEMP_HEAT_AC_SCHEDULE_NAME = "TEMP_HEAT_AC_{}"
    PMV_SCHEDULE_NAME = "PMV_{}"
    TEMP_OP_SCHEDULE_NAME = "TEMP_OP_{}"
    ADAP_MIN_SCHEDULE_NAME = "ADAP_MIN_{}"
    ADAP_MAX_SCHEDULE_NAME = "ADAP_MAX_{}"
    EM_CONFORTO_SCHEDULE_NAME = "EM_CONFORTO_{}"
    # Soma de bits de control.motivos.Motivo, escrita pelo controlador.
    MOTIVO_SCHEDULE_NAME = "MOTIVO_{}"
    CLO_SCHEDULE_NAME = "CLO_{}"
    MET_SCHEDULE_NAME = "METABOLISMO"
    WME_SCHEDULE_NAME = "WORK_EF"
    
    def __init__(self, configs: SimulationConfig):
        """
        Inicializar o processador de IDF.
        
        Args:
            configs: Configurações da simulação
        """
        self.configs = configs
        self.logger = logging.getLogger("idf_processor")
        
        # Configurar eppy com o caminho do IDD
        self._setup_eppy()
    
    def _setup_eppy(self):
        """Configurar o eppy com o arquivo IDD do EnergyPlus."""
        try:
            idd_path = os.path.join(self.configs.energy_path, "Energy+.idd")
            if not os.path.exists(idd_path):
                raise FileNotFoundError(f"IDD file not found: {idd_path}")
            
            from eppy.modeleditor import IDF

            IDF.setiddname(idd_path)
            self.logger.info(f"Eppy configured with IDD: {idd_path}")
            
        except Exception as e:
            self.logger.error(f"Failed to setup eppy: {e}")
            raise
    
    def process_idf(self) -> bool:
        """
        Processar arquivo IDF completo aplicando todas as modificações necessárias.
        
        Returns:
            bool: True se processamento foi bem-sucedido
        """
        try:
            self.logger.info(f"Starting IDF processing: {self.configs.idf_path}")
            
            # Carregar arquivo IDF
            # eppy importado só aqui: custa ~0,4 s e a GUI abre sem ele.
            from eppy.modeleditor import IDF

            idf = IDF(self.configs.idf_path)
            
            # Aplicar modificações em sequência
            idf = self._modify_simulation_name(idf)
            idf = self._apply_run_period(idf)
            idf = self._modify_existing_schedules(idf)
            idf = self._add_new_schedules(idf)
            idf = self._configure_people_objects(idf)
            idf = self._add_output_variables(idf)
            
            # Salvar arquivo modificado
            idf.save(self.configs.idf_path)
            
            self.logger.info("IDF processing completed successfully")
            return True
            
        except Exception as e:
            self.logger.error(f"IDF processing failed: {e}")
            raise
    
    def _modify_simulation_name(self, idf: IDF) -> IDF:
        """
        Modificar nome da simulação baseado no diretório de saída.
        
        Args:
            idf: Objeto IDF do eppy
            
        Returns:
            IDF: Objeto IDF modificado
        """
        try:
            if idf.idfobjects.get("RunPeriod"):
                run_period = idf.idfobjects["RunPeriod"][0]
                simulation_name = os.path.basename(os.path.normpath(self.configs.output_path))
                run_period.Name = simulation_name
                self.logger.debug(f"Simulation name set to: {simulation_name}")
            
            return idf
            
        except Exception as e:
            self.logger.error(f"Failed to modify simulation name: {e}")
            raise
    
    def _apply_run_period(self, idf: IDF) -> IDF:
        """Aplica ao IDF da execução o período e o passo escolhidos na tela.

        Sem isso o período editado só valia depois de "Salvar como novo IDF" e
        a simulação rodava o ano inteiro em silêncio.
        """
        start = parse_iso_date(getattr(self.configs, "run_period_start", None))
        end = parse_iso_date(getattr(self.configs, "run_period_end", None))
        steps = getattr(self.configs, "timesteps_per_hour", None)
        if (start or end) and idf.idfobjects.get("RunPeriod"):
            run_period = idf.idfobjects["RunPeriod"][0]
            # O período da tela é o que se quer simular: os outros RunPeriod
            # do IDF rodariam junto e iriam para a planilha.
            for extra in list(idf.idfobjects["RunPeriod"][1:]):
                idf.removeidfobject(extra)
            if start:
                run_period.Begin_Month = start.month
                run_period.Begin_Day_of_Month = start.day
                run_period.Begin_Year = start.year
            if end:
                run_period.End_Month = end.month
                run_period.End_Day_of_Month = end.day
                run_period.End_Year = end.year
        if steps and idf.idfobjects.get("Timestep"):
            idf.idfobjects["Timestep"][0].Number_of_Timesteps_per_Hour = int(steps)
        return idf

    def _modify_existing_schedules(self, idf: IDF) -> IDF:
        """
        Modificar schedules existentes no arquivo IDF.
        
        Args:
            idf: Objeto IDF do eppy
            
        Returns:
            IDF: Objeto IDF modificado
        """
        try:
            schedules_modified = 0
            
            for schedule in idf.idfobjects.get("Schedule:Constant", []):
                schedule_name = schedule.Name
                
                # Modificar schedule de metabolismo
                if schedule_name == self.MET_SCHEDULE_NAME:
                    schedule.Schedule_Type_Limits_Name = "Any Number"
                    schedule.Hourly_Value = self.configs.met_as_watts
                    schedules_modified += 1
                    self.logger.debug(f"Modified MET schedule: {self.configs.met_as_watts}")
                
                # Modificar schedule de work efficiency
                elif schedule_name == self.WME_SCHEDULE_NAME:
                    schedule.Schedule_Type_Limits_Name = "Any Number"
                    schedule.Hourly_Value = self.configs.wme
                    schedules_modified += 1
                    self.logger.debug(f"Modified WME schedule: {self.configs.wme}")
                
                # Modificações específicas para módulo FIXED_AC_WITHOUT_FAN
                elif self.configs.module_type == ModuleType.FIXED_AC_WITHOUT_FAN:
                    if self.TEMP_COOL_AC_SCHEDULE_NAME.format("") in schedule_name:
                        schedule.Hourly_Value = self.configs.temp_ac_max
                        schedules_modified += 1
                        self.logger.debug(f"Modified cooling schedule {schedule_name}: {self.configs.temp_ac_max}")
                    
                    elif self.TEMP_HEAT_AC_SCHEDULE_NAME.format("") in schedule_name:
                        schedule.Hourly_Value = self.configs.temp_ac_min
                        schedules_modified += 1
                        self.logger.debug(f"Modified heating schedule {schedule_name}: {self.configs.temp_ac_min}")
            
            self.logger.info(f"Modified {schedules_modified} existing schedules")
            return idf
            
        except Exception as e:
            self.logger.error(f"Failed to modify existing schedules: {e}")
            raise
    
    def _add_new_schedules(self, idf: IDF) -> IDF:
        """
        Adicionar novos schedules ao arquivo IDF.
        
        Args:
            idf: Objeto IDF do eppy
            
        Returns:
            IDF: Objeto IDF modificado
        """
        try:
            # Adicionar tipos de limite de schedule se não existirem
            self._ensure_schedule_type_limits(idf)
            
            existing_schedules = {
                schedule.Name: schedule
                for schedule in idf.idfobjects.get("Schedule:Constant", [])
            }

            def add_or_update(name, schedule_type, value):
                schedule = existing_schedules.get(name)
                if schedule is None:
                    idf.newidfobject(
                        "Schedule:Constant",
                        Name=name,
                        Schedule_Type_Limits_Name=schedule_type,
                        Hourly_Value=value,
                    )
                    return True
                schedule.Schedule_Type_Limits_Name = schedule_type
                schedule.Hourly_Value = value
                return False

            schedules_added = add_or_update(self.OUTDOOR_CO2_SCHEDULE_NAME, "Any Number", 400)
            
            # Schedules específicos por sala
            for room in self.configs.rooms:
                room_schedules = [
                    (self.JANELA_SCHEDULE_NAME.format(room), "On/Off", 0),
                    (self.VENT_SCHEDULE_NAME.format(room), "On/Off", 0),
                    (self.VEL_SCHEDULE_NAME.format(room), "On/Off", 0),
                    (self.AC_SCHEDULE_NAME.format(room), "On/Off", 0),
                    (self.DOAS_SCHEDULE_NAME.format(room), "On/Off", 0),
                    (self.CLO_SCHEDULE_NAME.format(room), "Any Number", self.configs.clo_min),
                    (self.TEMP_COOL_AC_SCHEDULE_NAME.format(room), "Any Number", self.configs.temp_ac_max),
                    (self.TEMP_HEAT_AC_SCHEDULE_NAME.format(room), "Any Number", self.configs.temp_ac_min),
                    (self.PMV_SCHEDULE_NAME.format(room), "Any Number", 0),
                    (self.TEMP_OP_SCHEDULE_NAME.format(room), "Any Number", 0),
                    (self.ADAP_MIN_SCHEDULE_NAME.format(room), "Any Number", 0),
                    (self.ADAP_MAX_SCHEDULE_NAME.format(room), "Any Number", 0),
                    (self.EM_CONFORTO_SCHEDULE_NAME.format(room), "On/Off", 0),
                    (self.MOTIVO_SCHEDULE_NAME.format(room), "Any Number", 0),
                ]
                
                for schedule_name, schedule_type, value in room_schedules:
                    schedules_added += add_or_update(schedule_name, schedule_type, value)
            
            # Schedules globais
            global_schedules = [
                (self.MET_SCHEDULE_NAME, "Any Number", self.configs.met_as_watts),
                (self.WME_SCHEDULE_NAME, "Any Number", self.configs.wme)
            ]
            
            for schedule_name, schedule_type, value in global_schedules:
                schedules_added += add_or_update(schedule_name, schedule_type, value)
            
            self.logger.info(f"Added {schedules_added} new schedules")
            return idf
            
        except Exception as e:
            self.logger.error(f"Failed to add new schedules: {e}")
            raise
    
    def _ensure_schedule_type_limits(self, idf: IDF):
        """
        Garantir que os tipos de limite de schedule necessários existam.
        
        Args:
            idf: Objeto IDF do eppy
        """
        try:
            # Verificar tipos existentes
            existing_types = {obj.Name for obj in idf.idfobjects.get("ScheduleTypeLimits", [])}
            
            # Tipos necessários
            required_types = [
                ("On/Off", {
                    "Lower_Limit_Value": 0,
                    "Upper_Limit_Value": 1,
                    "Numeric_Type": "DISCRETE",
                    "Unit_Type": "Dimensionless"
                }),
                ("Any Number", {})
            ]
            
            # Adicionar tipos que não existem
            for type_name, params in required_types:
                if type_name not in existing_types:
                    idf.newidfobject("ScheduleTypeLimits", Name=type_name, **params)
                    self.logger.debug(f"Added schedule type limit: {type_name}")
            
        except Exception as e:
            self.logger.error(f"Failed to ensure schedule type limits: {e}")
            raise
    
    def _configure_people_objects(self, idf: IDF) -> IDF:
        """
        Configurar objetos de pessoas no arquivo IDF.
        
        Args:
            idf: Objeto IDF do eppy
            
        Returns:
            IDF: Objeto IDF modificado
        """
        try:
            people_configured = 0
            
            for people in idf.idfobjects.get("People", []):
                people.Activity_Level_Schedule_Name = self.MET_SCHEDULE_NAME
                people.Work_Efficiency_Schedule_Name = self.WME_SCHEDULE_NAME
                people.Air_Velocity_Schedule_Name = self.VEL_SCHEDULE_NAME.format(people.Zone_or_ZoneList_Name)
                people.Clothing_Insulation_Calculation_Method = "ClothingInsulationSchedule"
                people.Clothing_Insulation_Schedule_Name = self.CLO_SCHEDULE_NAME.format(people.Zone_or_ZoneList_Name)
                people_configured += 1
                
                self.logger.debug(f"Configured people object: {people.Name}")
            
            self.logger.info(f"Configured {people_configured} people objects")
            return idf
            
        except Exception as e:
            self.logger.error(f"Failed to configure people objects: {e}")
            raise
    
    def _add_output_variables(self, idf: IDF) -> IDF:
        """
        Adicionar variáveis de saída ao arquivo IDF.
        
        Args:
            idf: Objeto IDF do eppy
            
        Returns:
            IDF: Objeto IDF modificado
        """
        try:
            desired_output_variables = OUTPUT_VARIABLES
            
            # Verificar variáveis já existentes
            existing_variables = {
                output_var.Variable_Name 
                for output_var in idf.idfobjects.get("Output:Variable", [])
            }
            
            # Adicionar variáveis que não existem
            variables_added = 0
            for variable_name in desired_output_variables:
                if variable_name not in existing_variables:
                    idf.newidfobject(
                        "Output:Variable",
                        Key_Value="*",
                        Variable_Name=variable_name,
                        Reporting_Frequency="Timestep"
                    )
                    variables_added += 1
                    self.logger.debug(f"Added output variable: {variable_name}")
            
            # Adicionar variáveis específicas por sala
            for room in self.configs.rooms:
                idf.newidfobject(
                    "Output:Variable",
                    Key_Value=f"DOAS_{room.upper()} OUTDOOR AIR INLET",
                    Variable_Name="System Node Mass Flow Rate",
                    Reporting_Frequency="Timestep"
                )
                variables_added += 1
                self.logger.debug(f"Added room-specific output variable for: {room}")
            
            self.logger.info(f"Added {variables_added} output variables")
            return idf
            
        except Exception as e:
            self.logger.error(f"Failed to add output variables: {e}")
            raise
    
    def validate_idf(self) -> List[str]:
        """
        Validar arquivo IDF antes do processamento.
        
        Returns:
            List[str]: Lista de erros encontrados
        """
        errors = []
        
        try:
            # Verificar se arquivo existe
            if not os.path.exists(self.configs.idf_path):
                errors.append(f"IDF file not found: {self.configs.idf_path}")
                return errors
            
            # Verificar se arquivo IDD existe
            idd_path = os.path.join(self.configs.energy_path, "Energy+.idd")
            if not os.path.exists(idd_path):
                errors.append(f"IDD file not found: {idd_path}")
                return errors
            
            # Tentar carregar o arquivo IDF
            try:
                from eppy.modeleditor import IDF

                idf = IDF(self.configs.idf_path)
                
                # Verificar se tem objetos essenciais
                if not idf.idfobjects.get("Building"):
                    errors.append("No Building object found in IDF")
                
                if not idf.idfobjects.get("Zone"):
                    errors.append("No Zone objects found in IDF")
                
            except Exception as e:
                errors.append(f"Failed to parse IDF file: {e}")

            # Sem People não há como simular: não entra no ignore_missing_equipment.
            errors.extend(rooms_without_people(self.configs.idf_path,
                                               self.configs.rooms or []))

            problems = unwired_equipment(self.configs.idf_path,
                                         self.configs.rooms or [],
                                         self.configs.module_type)
            if getattr(self.configs, "ignore_missing_equipment", False):
                for problem in problems:
                    self.logger.warning(problem)
            else:
                errors.extend(problems)
            
        except Exception as e:
            errors.append(f"Validation error: {e}")
        
        return errors
    


def _self_check() -> None:
    """Ida e volta da edição textual, sem EnergyPlus nem eppy."""
    import tempfile

    source = os.path.join("examples", "idf", "SALA", "SALA_PTHP.idf")
    zones = read_zone_names(source)
    with tempfile.TemporaryDirectory() as directory:
        target = os.path.join(directory, "editado.idf")
        write_idf_fields(source, target, {
            ("Timestep", 0): {0: "4"},
            ("RunPeriod", 0): {1: "3", 2: "10", 4: "3", 5: "17"},
            ("People", 0): {PEOPLE_FIELDS["people"]: "12"},
        })
        assert read_timesteps_per_hour(target) == 4
        start, end = read_run_period(target)
        assert (start.month, start.day) == (3, 10), start
        assert (end.month, end.day) == (3, 18), end  # fim exclusivo
        assert read_people(target)[0]["people"] == "12"
        assert read_zone_names(target) == zones

        # Equipamento exigido pelo módulo: o SALA_PTHP tem AC e ventilador
        # ligados; um IDF sem eles precisa reclamar antes de simular.
        assert unwired_equipment(source, zones, ModuleType.CLOSED_WINDOW) == []
        sem_ac = os.path.join(directory, "sem_ac.idf")
        texto = _read_text(source)
        with open(sem_ac, "w", encoding="latin-1") as handle:
            handle.write(texto.replace(f"AC_{zones[0].upper()}", "ALWAYS ON"))
        problemas = unwired_equipment(sem_ac, zones, ModuleType.CLOSED_WINDOW)
        assert len(problemas) == 1 and "ar-condicionado" in problemas[0], problemas

        # Sem molde de ventilador no IDF, a correção cria o equipamento padrão
        # e o arquivo gravado deixa de acusar a falta.
        sem_vent = os.path.join(directory, "sem_vent.idf")
        with open(sem_vent, "w", encoding="latin-1") as handle:
            handle.write(texto.replace("VENT_SALA,", "OCUPACAO,"))
        assert unwired_equipment(sem_vent, zones, ModuleType.CLOSED_WINDOW)
        fixes, _ = plan_equipment_fixes(sem_vent, zones, ModuleType.CLOSED_WINDOW)
        assert len(fixes) == 1, fixes
        corrigido = os.path.join(directory, "corrigido.idf")
        apply_equipment_fixes(sem_vent, corrigido, fixes)
        assert unwired_equipment(corrigido, zones, ModuleType.CLOSED_WINDOW) == []
        assert read_zone_names(corrigido) == zones
        # O original continua intacto.
        assert read_timesteps_per_hour(source) == 6
    print("ok")


if __name__ == "__main__":
    _self_check()
